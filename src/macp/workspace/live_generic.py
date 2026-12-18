"""Persistent, idempotent local runs for the document-driven workbench."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from uuid import uuid4

import httpx

from macp.workspace.live_execution import Execution
from macp.workspace.live_generic_hkgai import (
    HKCHAT_BASE_URL,
    MAX_QUESTION_BYTES,
    GenericConfig,
    GenericProvider,
)
from macp.workspace.live_plan import (
    MAX_ROLES,
    MAX_STEPS,
    OutputExtension,
    Skill,
    parse_skill,
    planning_prompt,
    validate_planning_options,
)
from macp.workspace.live_quality import check_claims, check_saved_writes, stage_evidence
from macp.workspace.live_records import (
    _BLOCKED,
    _DEVICE,
    _FILENAME,
    _ISSUES,
    _UNCERTAIN,
    _digest,
    _event,
    _json,
    _now,
    _owned,
    _TurnError,
    _write_new,
    reserved_calls,
    verify_products,
)
from macp.workspace.live_session import SessionStore
from macp.workspace.live_team import stage
from macp.workspace.live_tools import validate_tool_grants, workbench_tools
from macp.workspace.midtest_provider import ProviderOriginDenied

RUN_ID = re.compile(r"[a-f0-9]{32}")
_ACTIVE = {"queued", "planning", "running"}
_RECOVERABLE = {"blocked", "failed", "partial_success"}


class RunProblem(Exception):
    """A safe, public error at the local workbench boundary."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message


def _question_bytes(question: object) -> bytes:
    if (
        isinstance(question, str)
        and question.strip()
        and len(question) <= MAX_QUESTION_BYTES
    ):
        try:
            data = question.encode("utf-8")
        except UnicodeError:
            pass
        else:
            if len(data) <= MAX_QUESTION_BYTES:
                return data
    raise RunProblem(
        400, "invalid_question", "Paste a nonempty UTF-8 question (up to 16 KiB)."
    )


def _consent(state: dict) -> bytes:
    """Bind a confirmed tool grant to the approved run, team and destinations."""
    return _json(
        {
            "run_id": state["run_id"],
            "question_sha256": state["question_sha256"],
            "base_url": state["provider"]["base_url"],
            "roles": state["plan"]["roles"],
            "tool_grants": state.get("tool_grants"),
            "web_sources": state.get("web_sources"),
        }
    )


def _check_checkpoint(folder: Path, state: dict) -> list[tuple[dict, str]]:
    """Validate the saved products before resuming a checkpoint."""
    try:
        check_saved_writes(state)
    except (KeyError, TypeError, ValueError, RecursionError):
        raise RunProblem(
            409, "invalid_checkpoint", "A saved run file does not match its receipt."
        ) from None
    stages = state["stages"]
    try:
        verify_products(folder, state)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        RuntimeError,
    ):
        raise RunProblem(
            409, "invalid_checkpoint", "A saved product does not match its raw reply."
        ) from None
    succeeded = {s["id"]: s for s in stages if s["status"] == "succeeded"}
    repairs = []
    for item in succeeded.values():
        reply = item.get("reply")
        if (
            not reply
            or _digest(reply["text"].encode())
            != reply.get("sha256", _digest(reply["text"].encode()))
            or any(dep not in succeeded for dep in item["depends_on"])
            or item["read_reply_ids"]
            != [succeeded[k]["reply"]["id"] for k in item["depends_on"]]
        ):
            raise RunProblem(
                409,
                "invalid_checkpoint",
                "A saved output or dependency failed its integrity check.",
            )
        if item["kind"] not in {"work", "revision"}:
            continue
        try:
            check_claims(reply["text"], stage_evidence(state, item))
        except ValueError as exc:
            # Older hosts admitted claims that current evidence rules reject.
            # Only reopen an isolated, observed response before revision rounds.
            affected = [item, *(s for s in stages if item["id"] in s["depends_on"])]
            if (
                item.get("repairs", 0) >= 2
                or any(s["kind"] not in {"work", "planning"} for s in stages)
                or any(s["status"] == "succeeded" for s in affected[1:])
                or any(
                    s.get("checkpoint")
                    or s.get("generation_id")
                    or s.get("tool_rounds")
                    or s.get("error") in _UNCERTAIN
                    or (s.get("receipt") or {}).get("outcome") == "send_unknown"
                    or stage_evidence(state, s)
                    for s in affected
                )
            ):
                raise RunProblem(
                    409,
                    "invalid_checkpoint",
                    "A saved claim lacks evidence and cannot be safely replayed. "
                    "Inspect the prior outputs and start a new task.",
                ) from None
            repairs.append((item, str(exc)))
    return repairs


def _reopen_product(folder: Path, state: dict, item: dict, detail: str) -> None:
    """Preserve history while excluding superseded work from future handoffs."""
    prior = item["reply"]
    item.setdefault("prior_replies", []).append(prior)
    item["reply"] = None
    item.pop("private_note", None)
    for message in state["messages"].copy():
        if message["reply_id"] == prior["id"]:
            state.setdefault("prior_messages", []).append(message)
            state["messages"].remove(message)
    note = {"code": "unsupported_claim", "message": detail}
    item.setdefault("diagnostics", []).append(note)
    _event(folder, "diagnostic", step_id=item["id"], **note)
    Execution.prepare_repair(item, _json({"text": prior["text"]}).decode(), detail)


def _recover(state: dict, action: str, step_id: str | None, acknowledge: bool) -> None:
    failed = {
        s["id"]: s for s in state["stages"] if s["status"] in {"failed", "blocked"}
    }
    if action == "retry" and (not isinstance(step_id, str) or step_id not in failed):
        raise RunProblem(409, "not_failed", "Retry a failed step only.")
    selected = [failed[step_id]] if action == "retry" else list(failed.values())
    if (action != "retry" or not acknowledge) and any(
        s.get("error", (state["issue"] or {}).get("code")) in _UNCERTAIN
        or (s.get("receipt") or {}).get("outcome") == "send_unknown"
        for s in selected
    ):
        raise RunProblem(
            409,
            "unknown_delivery",
            "Check possible duplicate charges and acknowledge this specific step before retrying.",
        )
    if any(item["kind"] in {"work", "revision"} for item in selected):
        # The review and final answer consume the latest *available* version
        # of every step, including any previously missing optional work.
        for item in state["stages"]:
            if item["kind"] in {"review", "synthesis"} and not item.get("replanned"):
                if item["id"] in failed and item not in selected:
                    raise RunProblem(
                        409,
                        "downstream_blocked",
                        "Resolve the failed review or synthesis before changing its inputs.",
                    )
                if item["status"] == "succeeded":
                    selected.append(item)
                item.pop("checkpoint", None)
                item.pop("generation_id", None)
        state.get("quality", {}).pop("review", None)
        state.get("quality", {}).pop("artifact", None)
    for item in selected:
        # A user retry of a known empty length stop is not a schema retry.
        # Never carry this one-shot budget into a later Resume or downstream work.
        if item.get("purpose") == "length_retry":
            item.pop("purpose")
        last = item.get("receipt") or {}
        if (
            action == "retry"
            and state["provider"]["base_url"] != HKCHAT_BASE_URL
            and "thinking" in state["provider"]
            and item["id"] == step_id
            and item.get("error") in {"output_limit_no_text", "empty_reply"}
            and last.get("outcome") == "http_response"
            and last.get("http_status") == 200
            and last.get("error_type") == "empty_reply"
            and last.get("finish_reason") == "length"
            and not item.get("checkpoint")
        ):
            item["purpose"] = "length_retry"
        item["status"] = "pending"
        error = item.pop("error", None)
        item.pop("correction", None)
        if (
            action == "retry"
            and item["kind"] == "planning"
            and error == "invalid_continuation"
            and item.get("checkpoint")
        ):
            # No plan was admitted. An explicit step retry can use the current
            # planning budget without forcing another join in a broken JSON key.
            item.setdefault("prior_checkpoints", []).append(item.pop("checkpoint"))
            item["purpose"] = "retry"
            item["correction"] = (
                "Return one compact, complete plan from the original inputs. "
                "Do not continue a fragment or include a position marker."
            )
        elif error == "invalid_continuation" and item.get("checkpoint"):
            # Give an explicit retry new guidance, never the rejected suffix.
            item["correction"] = (
                "The previous fragment failed position validation. Copy the required "
                "first line exactly. The saved prefix already includes its final "
                "punctuation. Start the suffix AFTER that character; do not repeat "
                "a separator, quote or partial word already present."
            )
        item["repairs"] = 0
        if item["reply"]:
            item.setdefault("prior_replies", []).append(item.pop("reply"))
            item["reply"] = None
    for item in state["stages"]:
        if item["status"] == "skipped":
            item["status"] = "pending"
    if state["artifact"]:
        # A degraded delivery is immutable; a new synthesis must consume the
        # recovered version, not reuse the earlier fallback.
        state.setdefault("prior_deliveries", []).append(state["artifact"])
    if not selected and not any(s["status"] == "pending" for s in state["stages"]):
        raise RunProblem(
            409, "not_failed", "There is no failed or unfinished step to resume."
        )


class LiveGenericRuns:
    """One active run; repeated submission IDs only read evidence, never replay."""

    def __init__(
        self, root: Path, *, transport: httpx.MockTransport | None = None
    ) -> None:
        if transport is not None and type(transport) is not httpx.MockTransport:
            raise ValueError("An offline run requires an in-process HTTPX mock.")
        self.root = root.absolute()
        self._transport = transport
        self._client = GenericProvider(transport)
        self._revision = uuid4().hex
        self._lock = threading.RLock()
        self._active_id: str | None = None
        self._cancel = threading.Event()
        # Paused plans keep their original client in memory, never credentials on disk.
        self._pending: dict[str, tuple[GenericProvider, str]] = {}
        self._unsaved_failures: dict[str, dict] = {}

    def configuration(self) -> dict:
        with self._lock:
            return {**self._client.public_config(), "revision": self._revision}

    def configure(self, body: dict) -> dict:
        try:
            client = GenericProvider(
                self._transport, config=GenericConfig.model_validate(body)
            )
        except ProviderOriginDenied:
            raise RunProblem(
                403,
                "provider_origin_denied",
                "Use the HKChat or DeepSeek endpoint.",
            ) from None
        except ValueError:
            raise RunProblem(
                400,
                "invalid_configuration",
                "Check the gateway, model, key, thinking settings and limits.",
            ) from None
        with self._lock:
            self._client = client
            self._revision = uuid4().hex
            return self.configuration()

    def _folder(self, run_id: str) -> Path:
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            raise RunProblem(400, "invalid_run_id", "Invalid run ID.")
        folder = self.root / run_id
        if folder.resolve() != folder:
            raise RunProblem(
                409,
                "unsafe_run_path",
                "The path is not a workbench-owned run directory.",
            )
        return folder

    def _save(self, folder: Path, state: dict) -> None:
        with self._lock:
            transient = _owned(folder / "run.pending")
            transient.write_bytes(_json(state))
            transient.replace(folder / "run.json")
            if state["status"] not in _ACTIVE and self._active_id == folder.name:
                self._active_id = None

    def _read(self, folder: Path) -> dict:
        try:
            path = _owned(folder / "run.json")
            if path.resolve() == path:
                state = json.loads(path.read_bytes())
                if isinstance(state, dict) and state.get("run_id") == folder.name:
                    return state
            raise ValueError("Unsafe run record.")
        except (OSError, ValueError):
            raise RunProblem(
                409,
                "run_state_unavailable",
                "The run directory exists but its status could not be read. It will not be replayed.",
            ) from None

    def _check_idle(self) -> None:
        if self._active_id is not None:
            raise RunProblem(
                409, "workbench_busy", "Wait for the active run to finish."
            )

    @staticmethod
    def _check_budget(folder: Path, state: dict) -> None:
        try:
            used = reserved_calls(folder, state)
        except OSError:
            raise RunProblem(
                409, "invalid_checkpoint", "Cannot verify the saved call budget."
            ) from None
        if used >= state.get("limits", {}).get("max_calls", 72):
            raise RunProblem(
                409,
                "request_budget_exhausted",
                "No calls remain. Inspect the existing work or start a new task with a larger budget.",
            )

    def submit(
        self,
        run_id: str,
        question: str,
        *,
        skill: dict | None = None,
        preview: bool = False,
        provider_revision: str | None = None,
        hybrid: bool = False,
        max_roles: int = MAX_ROLES,
        max_steps: int = MAX_STEPS,
        output_extension: OutputExtension | None = None,
        session_id: str | None = None,
        artifact_version: int | None = None,
        max_calls: int = 72,
        max_rounds: int = 2,
        quality_review: bool = False,
    ) -> tuple[bool, dict]:
        original = _question_bytes(question)
        folder = self._folder(run_id)
        if type(preview) is not bool:
            raise RunProblem(400, "invalid_preview", "Preview must be a boolean.")
        if (
            type(max_calls) is not int
            or not 1 <= max_calls <= 128
            or type(max_rounds) is not int
            or not 0 <= max_rounds <= 3
            or type(quality_review) is not bool
        ):
            raise RunProblem(
                400,
                "invalid_limits",
                "Use 1-128 calls, 0-3 rounds and a boolean review flag.",
            )
        limits = {
            "max_calls": max_calls,
            "max_rounds": max_rounds,
            "quality_review": quality_review,
        }
        if (
            session_id is not None
            and (
                not isinstance(session_id, str)
                or not RUN_ID.fullmatch(session_id)
                or skill is not None
                or hybrid
                or session_id == run_id
            )
        ) or (
            artifact_version is not None
            and (
                not session_id
                or type(artifact_version) is not int
                or artifact_version < 1
            )
        ):
            raise RunProblem(
                400,
                "invalid_session",
                "Continue an existing session without redefining its team.",
            )
        try:
            parsed = parse_skill(skill)
        except ValueError as exc:
            raise RunProblem(400, "invalid_skill", str(exc)) from None
        options = {"hybrid": hybrid, "max_roles": max_roles, "max_steps": max_steps}
        if output_extension is not None:
            options["output_extension"] = output_extension
        try:
            validate_planning_options(parsed, **options)
        except ValueError as exc:
            raise RunProblem(400, "invalid_planning_options", str(exc)) from None
        with self._lock:
            if folder.exists():
                saved = self._status(folder)
                if (
                    saved.get("question_sha256") != _digest(original)
                    or saved.get("skill") != skill
                    or saved.get("preview", False) != preview
                    or saved.get("session_id", run_id) != (session_id or run_id)
                    or saved.get("artifact_version") != artifact_version
                    or saved.get(
                        "limits",
                        {"max_calls": 72, "max_rounds": 2, "quality_review": False},
                    )
                    != limits
                    or saved.get(
                        "planning_options",
                        {
                            "hybrid": False,
                            "max_roles": MAX_ROLES,
                            "max_steps": MAX_STEPS,
                        },
                    )
                    != options
                ):
                    raise RunProblem(
                        409, "run_id_conflict", "This ID already has different inputs."
                    )
                return False, saved
            self._check_idle()
            if provider_revision is not None and provider_revision != self._revision:
                raise RunProblem(
                    409,
                    "provider_changed",
                    "Model settings changed. Review the current provider before submitting again.",
                )
            client = self._client
            context = {}
            if session_id:
                try:
                    context = SessionStore(
                        self.root, contains_credential=client.contains_credential
                    ).continue_from(session_id, artifact_version)
                    parsed = Skill.model_validate(context["team"])
                    validate_planning_options(parsed, **options)
                except ValueError:
                    raise RunProblem(
                        409,
                        "invalid_session",
                        "Check the saved team, session status, limits and selected version.",
                    ) from None
                if context["base_url"] != client.public_config()["base_url"]:
                    raise RunProblem(
                        409,
                        "provider_changed",
                        "Use the original session gateway to protect its context.",
                    )
            if client.contains_credential(question):
                raise RunProblem(
                    400,
                    "question_contains_credential",
                    "The task may contain a credential. It was not saved or sent.",
                )
            if skill and (
                client.contains_credential(skill["content"])
                or client.contains_credential(planning_prompt(parsed, **options))
            ):
                raise RunProblem(
                    400,
                    "skill_contains_credential",
                    "The document may contain a credential. It was not saved or sent.",
                )
            folder.mkdir(parents=True, exist_ok=False)
            _write_new(folder / "question.txt", original)
            provider = client.public_config()
            source = "auto"
            if isinstance(parsed, Skill):
                source = "hybrid" if hybrid else "document"
            elif isinstance(parsed, str):
                source = "extracted"
            if session_id:
                source = "session"
            state = {
                "run_id": run_id,
                "session_id": session_id or run_id,
                "version": context.get("version", 1),
                "artifact_version": artifact_version,
                "identities": context.pop("identities", {}),
                "files": context.pop("files", {}),
                "context": context,
                "confirmed": False,
                "limits": limits,
                "calls": 0,
                "evidence": [],
                "quality": {},
                "mode": provider["mode"],
                "provider": provider,
                "status": "queued",
                "created_at": _now(),
                "finished_at": None,
                "question_sha256": _digest(original),
                "question": question,
                "skill": skill,
                "source": source,
                "supplied_role_ids": [r.id for r in parsed.roles]
                if isinstance(parsed, Skill)
                else [],
                "planning_options": options,
                "preview": preview,
                "issue": None,
                "artifact": None,
                "answer": None,
                "plan": None,
                "messages": [],
                "stages": [
                    stage("planning", "Identify the goal, team and step dependencies.")
                ],
            }
            _event(
                folder,
                "run_created",
                mode=state["mode"],
                source=source,
                question_sha256=state["question_sha256"],
                skill_sha256=_digest(_json(skill)) if skill else None,
            )
            return self._launch(folder, state, client, parsed)

    def _launch(
        self,
        folder: Path,
        state: dict,
        client: GenericProvider,
        skill: Skill | str | None,
    ) -> tuple[bool, dict]:
        state["status"] = "queued"
        self._cancel = threading.Event()
        self._save(folder, state)
        self._active_id = folder.name
        try:
            threading.Thread(
                target=self._execute,
                args=(folder, state, client, skill),
                daemon=True,
            ).start()
        except RuntimeError:
            self._stop(folder, state, "harness_error")
        return True, self._read(folder)

    def confirm(
        self,
        run_id: str,
        *,
        tool_grants: dict | None = None,
        web_sources: list[str] | None = None,
    ) -> tuple[bool, dict]:
        folder = self._folder(run_id)
        with self._lock:
            if not folder.is_dir():
                raise RunProblem(404, "not_found", "No matching run.")
            state = self._status(folder)
            if state["status"] != "awaiting_confirmation":
                if state["status"] in {"planning", "queued"} and not state["plan"]:
                    raise RunProblem(
                        409, "plan_not_ready", "Review the plan before confirming."
                    )
                return False, state
            self._check_idle()
            client, fingerprint = self._pending[run_id]
            if fingerprint != _digest(_json(state)):
                self._stop(folder, state, "run_interrupted")
                raise RunProblem(
                    409, "plan_changed", "Preview changed. Create a new plan."
                )
            self._check_budget(folder, state)
            try:
                if web_sources is not None and not isinstance(web_sources, list):
                    raise ValueError("Expected an approved source list.")
                grants = validate_tool_grants(
                    tool_grants, [r["id"] for r in state["plan"]["roles"]]
                )
                workbench_tools(
                    run_id,
                    grants,
                    web_sources=web_sources,
                    deepseek_search=client.deepseek_search,
                    contains_credential=client.contains_credential,
                )
            except (TypeError, ValueError):
                raise RunProblem(
                    400,
                    "invalid_grants",
                    "Check role permissions and approved public HTTPS pages.",
                ) from None
            self._pending.pop(run_id)
            state.update(
                confirmed=True, tool_grants=grants, web_sources=web_sources or []
            )
            if grants:
                _write_new(folder / "consent.json", _consent(state))
            _event(folder, "plan_confirmed", tool_grants=grants)
            return self._launch(folder, state, client, None)

    def _status(self, folder: Path) -> dict:
        if folder.name in self._unsaved_failures:
            return self._unsaved_failures[folder.name]
        state = self._read(folder)
        interrupted = state["status"] in _ACTIVE and self._active_id != folder.name
        expired = (
            state["status"] == "awaiting_confirmation"
            and folder.name not in self._pending
        )
        if interrupted or expired:
            self._stop(folder, state, "run_interrupted")
        return state

    def status(self, run_id: str) -> dict | None:
        folder = self._folder(run_id)
        with self._lock:
            return self._status(folder) if folder.is_dir() else None

    def history(self) -> list[dict]:
        with self._lock:
            return SessionStore(
                self.root, contains_credential=self._client.contains_credential
            ).history()

    def attachment(
        self, run_id: str, kind: str, key: str = ""
    ) -> tuple[str, bytes] | None:
        """Export only known entries, never a path supplied by an agent or browser."""
        with self._lock:
            state = self.status(run_id)
            if not state:
                return None
            if kind == "steps" and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}", key):
                step = next((s for s in state["stages"] if s["id"] == key), None)
                if step and step["status"] == "succeeded" and step["reply"]:
                    reply = step["reply"]
                    data = reply["text"].encode()
                    if reply.get("sha256", _digest(data)) == _digest(data):
                        return f"step-{key}.txt", data
            if (
                kind == "files"
                and re.fullmatch(
                    r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.[A-Za-z0-9]{1,12}", key
                )
                and key in state.get("files", {})
                and not _DEVICE.fullmatch(key.partition(".")[0])
            ):
                return key, state["files"][key].encode()
            if kind == "export" and not key:
                path = _owned(self._folder(run_id) / "events.jsonl")
                if not path.is_file():
                    return None
                events = [json.loads(line) for line in path.read_bytes().splitlines()]
                return f"collaboration-{run_id}.json", _json(
                    {"run": state, "events": events}
                )
        return None

    def _cancelled(self, folder: Path, state: dict) -> None:
        with self._lock:
            for step in state["stages"]:
                if step["status"] in {
                    "running",
                    "retrying",
                    "pending",
                    "waiting_for_user",
                }:
                    step["status"] = "cancelled"
            self._pending.pop(folder.name, None)
            state.update(
                status="cancelled", finished_at=_now(), answer=None, artifact=None
            )
            _event(folder, "run_cancelled")
            self._save(folder, state)

    def control(
        self,
        run_id: str,
        action: str,
        *,
        step_id: str | None = None,
        acknowledge_unknown: bool = False,
        provider_revision: str | None = None,
    ) -> tuple[bool, dict]:
        """Only explicit control operations can wake a durable checkpoint."""
        folder = self._folder(run_id)
        with self._lock:
            state = self.status(run_id)
            if not state:
                raise RunProblem(404, "not_found", "No matching run.")
            status = state["status"]
            if action == "cancel":
                if status in _ACTIVE:
                    self._cancel.set()
                    state["cancel_requested"] = True
                    _event(folder, "cancel_requested")
                    self._save(folder, state)
                elif status in {"awaiting_confirmation", "waiting_for_user"}:
                    self._cancelled(folder, state)
                return False, state
            if (
                action not in {"retry", "resume"}
                or type(acknowledge_unknown) is not bool
            ):
                raise RunProblem(
                    400, "invalid_action", "Choose an available run action."
                )
            if status in _ACTIVE or status in {"cancelled", "succeeded"}:
                return False, state
            self._check_idle()
            if status == "awaiting_confirmation" or (
                state["plan"]
                and not state.get("confirmed")
                and (state["preview"] or state["source"] in {"extracted", "hybrid"})
            ):
                raise RunProblem(
                    409,
                    "review_required",
                    "Confirm the original plan or create a fresh preview.",
                )
            if provider_revision is not None and provider_revision != self._revision:
                raise RunProblem(
                    409,
                    "provider_changed",
                    "Refresh the current model settings before resuming.",
                )
            client = self._client
            cfg = client.public_config()
            if any(state["provider"][k] != cfg[k] for k in ("base_url", "model")) or (
                (cfg["mode"] == "offline") != (state["mode"] == "offline")
            ):
                raise RunProblem(
                    409,
                    "provider_changed",
                    "Restore the original gateway and model before continuing.",
                )
            if not any(s["head_id"] == run_id for s in self.history()):
                raise RunProblem(
                    409,
                    "stale_version",
                    "Only the latest task in a session may resume.",
                )
            if _digest(state["question"].encode()) != state["question_sha256"]:
                raise RunProblem(
                    409, "input_changed", "Task input integrity check failed."
                )
            if state.get("tool_grants"):
                try:
                    consent = _owned(folder / "consent.json").read_bytes()
                    if not state.get("confirmed") or consent != _consent(state):
                        raise ValueError
                except (OSError, ValueError, TypeError, KeyError):
                    raise RunProblem(
                        409,
                        "invalid_checkpoint",
                        "Tool consent no longer matches this checkpoint.",
                    ) from None
            self._check_budget(folder, state)
            repairs = _check_checkpoint(folder, state)
            legacy_pause = status == "waiting_for_user" and action == "resume"
            if status not in _RECOVERABLE and not legacy_pause:
                raise RunProblem(409, "not_recoverable", "This run cannot resume.")
            # Retire old pauses only on an explicit resume. Never simulate a user reply.
            if legacy_pause:
                for item in state["stages"]:
                    if item["status"] == "waiting_for_user":
                        item["status"] = "pending"
                for question in state.get("questions", []):
                    if question["status"] == "pending":
                        question.update(
                            status="skipped", answer=None, resolved_at=_now()
                        )
            # Older DeepSeek checkpoints predate thinking controls. The gateway
            # and model were verified above; use the active limits for this retry.
            state["provider"] = cfg
            _recover(state, action, step_id, acknowledge_unknown)
            if legacy_pause:
                _event(folder, "legacy_pause_closed")
            for item, detail in repairs:
                _reopen_product(folder, state, item, detail)
            state.update(issue=None, finished_at=None, answer=None, artifact=None)
            state.pop("cancel_requested", None)
            _event(
                folder,
                "user_action",
                action=action,
                step_id=step_id,
                acknowledge_unknown=acknowledge_unknown,
            )
            skill = None
            if state["plan"] is None:
                context = state.get("context", {})
                skill = (
                    Skill.model_validate(context["team"])
                    if context
                    else parse_skill(state["skill"])
                )
            return self._launch(folder, state, client, skill)

    def download(self, run_id: str) -> tuple[str, bytes] | None:
        folder = self._folder(run_id)
        with self._lock:
            if not folder.is_dir():
                return None
            state = self._status(folder)
            metadata = (
                state["artifact"]
                if state["status"] in {"succeeded", "partial_success"}
                else None
            )
            if not metadata:
                return None
            filename = metadata["filename"]
            if not re.fullmatch(_FILENAME, filename) or _DEVICE.fullmatch(
                filename.partition(".")[0]
            ):
                return None
            path = folder / "artifact" / filename
            if (
                path.resolve() != path
                or not path.is_file()
                or path.stat().st_nlink != 1
            ):
                return None
            data = path.read_bytes()
            return (filename, data) if _digest(data) == metadata["sha256"] else None

    def _stop(
        self,
        folder: Path,
        state: dict,
        code: str,
        item: dict | None = None,
        detail: str = "",
    ) -> None:
        blocked = code in _BLOCKED or code == "run_interrupted"
        state.update(
            status="blocked" if blocked else "failed",
            finished_at=_now(),
            artifact=None,
            answer=None,
            issue={
                "role": item["role"] if item else None,
                "step_id": item["id"] if item else None,
                "code": code,
                "message": detail
                or _ISSUES.get(code, "No usable provider response. The run stopped."),
            },
        )
        for entry in state["stages"]:
            if entry["status"] in {"running", "retrying"} or entry is item:
                # A coordinator failure can interrupt receipt collection for
                # parallel sends. Keep their journals and require a specific
                # acknowledgement even when the run-level error is local.
                receipt = entry.get("receipt") or {}
                if code in {"local_storage_error", "harness_error"} and (
                    entry.get("generation_id")
                    or receipt.get("outcome") == "send_unknown"
                    or receipt.get("error_type") in _UNCERTAIN
                ):
                    entry.update(status="blocked", error="provider_outcome_unknown")
                else:
                    entry["status"] = state["status"]
                    entry["error"] = code
            elif entry["status"] == "pending":
                entry["status"] = "skipped"
        with self._lock:
            self._pending.pop(folder.name, None)
            try:
                _event(folder, "run_stopped", status=state["status"], **state["issue"])
                self._save(folder, state)
            except OSError:
                self._unsaved_failures[folder.name] = state
                if self._active_id == folder.name:
                    self._active_id = None

    def _execute(
        self,
        folder: Path,
        state: dict,
        client: GenericProvider,
        skill: Skill | str | None,
    ) -> None:
        try:
            run = Execution(self, folder, state, client, self._cancel)
            if state["plan"] is None:
                run.plan(skill)
                if state["preview"] or state["source"] in {"extracted", "hybrid"}:
                    with self._lock:
                        if self._cancel.is_set():
                            self._cancelled(folder, state)
                            return
                        state["status"] = "awaiting_confirmation"
                        # Bound the number of paused clients retained by this process.
                        if len(self._pending) >= 8:
                            self._pending.pop(next(iter(self._pending)))
                        self._pending[folder.name] = (client, _digest(_json(state)))
                        _event(folder, "awaiting_confirmation")
                        self._save(folder, state)
                    return
                state["confirmed"] = True
            run.perform()
        except _TurnError as exc:
            if self._cancel.is_set():
                self._cancelled(folder, state)
            else:
                self._stop(folder, state, exc.code, exc.item, exc.detail)
        except OSError:
            self._stop(folder, state, "local_storage_error")
        except Exception:  # noqa: BLE001 - keep provider and OS details out of public state.
            self._stop(folder, state, "harness_error")
