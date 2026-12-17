"""Persistent, idempotent local runs for the document-driven workbench."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx

from macp.workspace.live_generic_hkgai import MAX_QUESTION_BYTES, GenericProvider
from macp.workspace.live_plan import (
    Plan,
    Skill,
    parse_plan,
    parse_skill,
    planning_prompt,
)
from macp.workspace.live_team import MAX_PARALLEL, Team, stage
from macp.workspace.midtest_provider import ProviderConfig, ProviderOriginDenied

RUN_ID = re.compile(r"[a-f0-9]{32}")
_ACTIVE = {"queued", "planning", "running"}
_FILENAME = r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\.(?:md|txt|html|json|csv|tsv|svg)"
_FILE_HEADER = re.compile(r"@@FILE (" + _FILENAME + r")")
_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])", re.IGNORECASE)
_ISSUES = {
    "missing_hkgai_api_key": "No model credential found. Open Model settings to configure a provider.",
    "invalid_hkgai_api_key": "Invalid HKGAI credential format. Check the server settings.",
    "provider_auth_error": "The provider rejected the credential. Check Model settings.",
    "provider_connect_error": "Could not connect to the provider. This request was not sent.",
    "provider_connect_timeout": "Connection timed out. This request was not sent.",
    "provider_outcome_unknown": "Delivery is unknown. No automatic retry was attempted.",
    "request_too_large": "The complete request exceeds 64 KiB. No context was dropped.",
    "provider_rate_limited": "Provider rate limit reached. The request was not repeated.",
    "provider_timeout": "Completion is unknown after a timeout. No resend was attempted.",
    "provider_transport_error": "Provider response interrupted. No resend was attempted.",
    "truncated_reply": "The response was truncated. Earlier work remains available.",
    "credential_in_input": "A possible credential was detected. The request was not sent.",
    "reply_contains_credential": "A possible credential was detected. The reply was discarded.",
    "invalid_plan": "The proposed team or dependency plan is invalid.",
    "invalid_work": "Expected a nonempty work product and valid messages to other team members.",
    "invalid_artifact": "The final response did not contain one valid file block.",
    "run_interrupted": "This run or preview expired after interruption. It will not be replayed.",
    "local_storage_error": "Could not save this run. No file will be made available.",
    "harness_error": "The workbench stopped after an internal error. No automatic retry.",
}
_BLOCKED = {
    "missing_hkgai_api_key",
    "invalid_hkgai_api_key",
    "provider_auth_error",
    "provider_connect_error",
    "provider_connect_timeout",
    "provider_timeout",
    "provider_transport_error",
    "provider_outcome_unknown",
}


class RunProblem(Exception):
    """A safe, public error at the local workbench boundary."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message


class _TurnError(Exception):
    """An admitted step failed. Only sanitized codes and parser hints cross the API."""

    def __init__(self, item: dict, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.item = item
        self.code = code
        self.detail = detail


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json(data: dict) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _write_new(path: Path, data: bytes) -> None:
    with path.open("xb") as stream:
        stream.write(data)


def _event(folder: Path, event: str, **fields) -> None:
    entry = {"time": _now(), "event": event, "run_id": folder.name, **fields}
    with (folder / "events.jsonl").open("ab") as log:
        log.write((json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8"))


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


def _artifact(text: str) -> tuple[str, bytes]:
    header, first_break, rest = text.partition("\n")
    match = _FILE_HEADER.fullmatch(header.removesuffix("\r"))
    content, last_break, marker = rest.rstrip("\r\n").rpartition("\n")
    if (
        not first_break
        or not match
        or not last_break
        or marker != "@@END"
        or not content.strip()
        or _DEVICE.fullmatch(match[1].split(".")[0])
        or re.search(r"(?m)^@@(?:FILE(?:\s|$)|END\s*$)", content)
    ):
        raise ValueError("Invalid candidate file block.")
    return match[1], content.removesuffix("\r").encode("utf-8")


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
        # Paused plans keep their original client in memory, never credentials on disk.
        self._pending: dict[str, tuple[GenericProvider, str]] = {}
        self._unsaved_failures: dict[str, dict] = {}

    def configuration(self) -> dict:
        with self._lock:
            return {**self._client.public_config(), "revision": self._revision}

    def configure(self, body: dict) -> dict:
        try:
            client = GenericProvider(
                self._transport, config=ProviderConfig.model_validate(body)
            )
        except ProviderOriginDenied:
            raise RunProblem(
                403,
                "provider_origin_denied",
                "Use an approved HKGAI or DeepSeek endpoint.",
            ) from None
        except ValueError:
            raise RunProblem(
                400,
                "invalid_configuration",
                "Check the endpoint, model, key and token limit.",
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
            transient = folder / "run.pending"
            transient.write_bytes(_json(state))
            transient.replace(folder / "run.json")
            if state["status"] not in _ACTIVE and self._active_id == folder.name:
                self._active_id = None

    def _read(self, folder: Path) -> dict:
        try:
            return json.loads((folder / "run.json").read_bytes())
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

    def submit(
        self,
        run_id: str,
        question: str,
        *,
        skill: dict | None = None,
        preview: bool = False,
        provider_revision: str | None = None,
    ) -> tuple[bool, dict]:
        original = _question_bytes(question)
        folder = self._folder(run_id)
        if type(preview) is not bool:
            raise RunProblem(400, "invalid_preview", "Preview must be a boolean.")
        try:
            parsed = parse_skill(skill)
        except ValueError as exc:
            raise RunProblem(400, "invalid_skill", str(exc)) from None
        with self._lock:
            if folder.exists():
                saved = self._status(folder)
                if (
                    saved.get("question_sha256") != _digest(original)
                    or saved.get("skill") != skill
                    or saved.get("preview", False) != preview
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
            if client.contains_credential(question):
                raise RunProblem(
                    400,
                    "question_contains_credential",
                    "The task may contain a credential. It was not saved or sent.",
                )
            if skill and (
                client.contains_credential(skill["content"])
                or client.contains_credential(planning_prompt(parsed))
            ):
                raise RunProblem(
                    400,
                    "skill_contains_credential",
                    "The document may contain a credential. It was not saved or sent.",
                )
            folder.mkdir(parents=True, exist_ok=False)
            _write_new(folder / "question.txt", original)
            provider = client.public_config()
            source = (
                "auto"
                if parsed is None
                else "extracted"
                if isinstance(parsed, str)
                else "document"
            )
            state = {
                "run_id": run_id,
                "mode": provider["mode"],
                "provider": provider,
                "status": "queued",
                "created_at": _now(),
                "finished_at": None,
                "question_sha256": _digest(original),
                "question": question,
                "skill": skill,
                "source": source,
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

    def confirm(self, run_id: str) -> tuple[bool, dict]:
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
            client, fingerprint = self._pending.pop(run_id)
            if fingerprint != _digest(_json(state)):
                self._stop(folder, state, "run_interrupted")
                raise RunProblem(
                    409, "plan_changed", "Preview changed. Create a new plan."
                )
            _event(folder, "plan_confirmed")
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

    def download(self, run_id: str) -> tuple[str, bytes] | None:
        folder = self._folder(run_id)
        with self._lock:
            if not folder.is_dir():
                return None
            state = self._status(folder)
            metadata = state["artifact"] if state["status"] == "succeeded" else None
            if not metadata:
                return None
            filename = metadata["filename"]
            if not re.fullmatch(_FILENAME, filename):
                return None
            path = folder / "artifact" / filename
            if path.resolve() != path or not path.is_file():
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
            if entry["status"] == "running" or entry is item:
                entry["status"] = state["status"]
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
        run = _Execution(self, folder, state, client)
        try:
            if state["plan"] is None:
                run.plan(skill)
                if state["preview"] or state["source"] == "extracted":
                    with self._lock:
                        state["status"] = "awaiting_confirmation"
                        # Bound the number of paused clients retained by this process.
                        if len(self._pending) >= 8:
                            self._pending.pop(next(iter(self._pending)))
                        self._pending[folder.name] = (client, _digest(_json(state)))
                        _event(folder, "awaiting_confirmation")
                        self._save(folder, state)
                    return
            run.perform()
        except _TurnError as exc:
            self._stop(folder, state, exc.code, exc.item, exc.detail)
        except OSError:
            self._stop(folder, state, "local_storage_error")
        except Exception:  # noqa: BLE001 - keep provider and OS details out of public state.
            self._stop(folder, state, "harness_error")


class _Execution:
    """Only this coordinator writes state. Pool workers make isolated requests."""

    def __init__(
        self, owner: LiveGenericRuns, folder: Path, state: dict, client: GenericProvider
    ):
        self.owner = owner
        self.folder = folder
        self.state = state
        self.client = client

    def _save(self) -> None:
        self.owner._save(self.folder, self.state)

    def _assign(self, item: dict, inputs: list[dict]) -> list[dict[str, str]]:
        history = []
        for prior in inputs:
            reply = prior["reply"]
            history.append(
                {
                    "role": prior["role"],
                    "step_id": prior["id"],
                    "reply_id": reply["id"],
                    "text": reply["text"],
                }
            )
            if item["kind"] == "work":
                self.state["messages"].append(
                    {
                        "kind": "handoff",
                        "from": prior["role"],
                        "to": item["role"],
                        "step_id": prior["id"],
                        "target_step": item["id"],
                        "reply_id": reply["id"],
                        "text": reply["text"],
                    }
                )
        item.update(status="running", read_reply_ids=[x["reply_id"] for x in history])
        _event(
            self.folder,
            "step_assigned",
            step_id=item["id"],
            role=item["role"],
            kind=item["kind"],
            read_reply_ids=item["read_reply_ids"],
        )
        self._save()
        return history

    def _send(
        self, item: dict, system: str, history: list[dict[str, str]]
    ) -> tuple[str | None, dict]:
        try:
            return self.client.send(
                role=item["role"],
                system=system,
                question=self.state["question"],
                previous=history,
            )
        except Exception:  # noqa: BLE001 - a transport exception cannot establish delivery.
            raise _TurnError(item, "provider_outcome_unknown") from None

    def _receive(self, item: dict, result: tuple[str | None, dict]) -> str:
        raw, receipt = result
        item["receipt"] = receipt
        _event(self.folder, "provider_receipt", step_id=item["id"], receipt=receipt)
        if raw is None:
            code = receipt["error_type"] or "invalid_provider_response"
            if receipt["http_status"] in (401, 403):
                code = "provider_auth_error"
            elif receipt["outcome"] == "send_unknown":
                code = "provider_outcome_unknown"
            raise _TurnError(item, code)
        return raw

    def _record(self, item: dict, reply_id: str, raw: str, text: str) -> None:
        filename = f"{reply_id}.txt"
        _write_new(self.folder / filename, raw.encode("utf-8"))
        item["reply"] = {"id": reply_id, "text": text}
        _event(
            self.folder,
            "reply_saved",
            step_id=item["id"],
            role=item["role"],
            reply_id=reply_id,
            file=filename,
        )

    def plan(self, skill: Skill | str | None) -> None:
        item = self.state["stages"][0]
        self.state["status"] = "planning"
        history = self._assign(item, [])
        raw = self._receive(item, self._send(item, planning_prompt(skill), history))
        try:
            plan = parse_plan(raw, skill)
        except ValueError as exc:
            raise _TurnError(item, "invalid_plan", str(exc)) from None
        if self.client.contains_credential(plan.model_dump_json()):
            raise _TurnError(item, "reply_contains_credential")
        self._record(item, f"reply_{uuid4().hex}", raw, plan.intent)
        item["status"] = "succeeded"
        self.state["plan"] = plan.model_dump(mode="json")
        self.state["stages"].extend(Team.work(plan))
        _event(
            self.folder,
            "plan_admitted",
            roles=[r.id for r in plan.roles],
            steps=[s.id for s in plan.steps],
        )

    def _finish_work(self, team: Team, item: dict, raw: str) -> None:
        reply_id = f"reply_{uuid4().hex}"
        messages = []
        if item["kind"] == "work":
            try:
                text, messages = team.receive(item, reply_id, raw)
            except ValueError:
                raise _TurnError(item, "invalid_work") from None
            if self.client.contains_credential(text) or any(
                self.client.contains_credential(m["text"]) for m in messages
            ):
                raise _TurnError(item, "reply_contains_credential")
        else:
            text = raw
            # A single product can ask two questions about the same step. Route
            # one full response per requesting product, not per message.
            requests = {
                m["reply_id"]: m
                for m in self.state["messages"]
                if m["kind"] in ("feedback", "question", "revision")
            }
            for source_id in item["responds_to"]:
                request = requests[source_id]
                messages.append(
                    {
                        "kind": "response",
                        "from": item["role"],
                        "to": request["from"],
                        "step_id": item["id"],
                        "target_step": request["step_id"],
                        "reply_id": reply_id,
                        "in_reply_to": source_id,
                        "text": text,
                    }
                )
        self._record(item, reply_id, raw, text)
        self.state["messages"].extend(messages)
        for message in messages:
            _event(
                self.folder,
                "peer_message",
                **{k: v for k, v in message.items() if k != "text"},
            )
        item["status"] = "succeeded"

    def _batch(self, team: Team, pending: list[dict]) -> None:
        index = {entry["id"]: entry for entry in self.state["stages"]}
        active = {}
        failure = None
        with ThreadPoolExecutor(max_workers=MAX_PARALLEL) as pool:
            while pending or active:
                for item in pending.copy():
                    if failure or len(active) == MAX_PARALLEL:
                        break
                    inputs = [index[key] for key in item["depends_on"]]
                    if not all(source["status"] == "succeeded" for source in inputs):
                        continue
                    pending.remove(item)
                    prompt = team.prompt(item, self.state["messages"])
                    history = self._assign(item, inputs)
                    active[pool.submit(self._send, item, prompt, history)] = item
                if not active:
                    if failure:
                        raise failure
                    raise RuntimeError("No ready step in an admitted plan.")
                done, _ = wait(active, return_when=FIRST_COMPLETED)
                for future in done:
                    item = active.pop(future)
                    try:
                        raw = self._receive(item, future.result())
                        self._finish_work(team, item, raw)
                    except _TurnError as exc:
                        # Stop admitting new work, but retain receipts for in-flight calls.
                        item["status"] = "blocked" if exc.code in _BLOCKED else "failed"
                        item["error"] = exc.code
                        # An uncertain send must stay visible even if another worker
                        # already returned an invalid product in the same batch.
                        if failure is None or exc.code == "provider_outcome_unknown":
                            failure = exc
                    self._save()
                if failure and not active:
                    raise failure

    def perform(self) -> None:
        state = self.state
        state["status"] = "running"
        team = Team(Plan.model_validate(state["plan"]), state["question"])
        self._batch(team, [s for s in state["stages"] if s["kind"] == "work"])
        revisions = team.revisions(state["messages"])
        if revisions:
            state["stages"].extend(revisions)
            self._batch(team, revisions.copy())
        item = team.synthesis(revisions)
        index = {s["id"]: s for s in state["stages"]}
        state["stages"].append(item)
        history = self._assign(item, [index[key] for key in item["depends_on"]])
        raw = self._receive(
            item, self._send(item, team.prompt(item, state["messages"]), history)
        )
        reply_id = f"reply_{uuid4().hex}"
        self._record(item, reply_id, raw, raw)
        try:
            name, data = _artifact(raw)
        except ValueError:
            raise _TurnError(item, "invalid_artifact") from None
        artifact_dir = self.folder / "artifact"
        artifact_dir.mkdir()
        _write_new(artifact_dir / name, data)
        delivery = {
            "filename": name,
            "bytes": len(data),
            "sha256": _digest(data),
            "source_reply_id": reply_id,
            "download_url": f"/api/runs/{self.folder.name}/download",
        }
        _event(self.folder, "candidate_exported", step_id=item["id"], **delivery)
        item["status"] = "succeeded"
        state.update(
            status="succeeded",
            answer=data.decode("utf-8"),
            artifact=delivery,
            finished_at=_now(),
        )
        _event(self.folder, "run_completed", source_reply_id=reply_id)
        self._save()
