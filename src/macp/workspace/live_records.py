"""Run records, safe file blocks and shared failure codes for the generic workbench."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from macp.workspace.live_plan import Plan
from macp.workspace.live_team import Team

_UNCERTAIN = {
    "provider_outcome_unknown",
    "provider_timeout",
    "provider_transport_error",
    "run_interrupted",
}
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
    "request_too_large": "The full request exceeds the configured byte limit. No context was dropped.",
    "context_too_large": "The full prompt would exceed the configured context limit. No context was dropped.",
    "invalid_continuation": "The next segment did not match the saved position. The incomplete result was not published.",
    "provider_rate_limited": "Provider rate limit reached. The request was not repeated.",
    "provider_timeout": "Completion is unknown after a timeout. No resend was attempted.",
    "provider_transport_error": "Provider response interrupted. No resend was attempted.",
    "truncated_reply": "The response was truncated. Earlier work remains available.",
    "output_limit_no_text": "The model reached its output limit without returning usable text. No new fragment could be continued.",
    "credential_in_input": "A possible credential was detected. The request was not sent.",
    "reply_contains_credential": "A possible credential was detected. The reply was discarded.",
    "invalid_plan": "The proposed team or dependency plan is invalid.",
    "invalid_work": "Expected a nonempty work product and valid messages to other team members.",
    "invalid_artifact": "The final response did not contain one valid file block.",
    "run_interrupted": "Execution was interrupted. Check outstanding requests before explicitly retrying.",
    "request_budget_exhausted": "The run reached its call budget. No additional request was made.",
    "synthesis_reserved": "The final call is reserved for synthesis. This step was not completed.",
    "tool_limit": "This step exhausted its tool rounds. Inspect the evidence before retrying.",
    "invalid_review": "The review did not match the plan or acceptance criteria.",
    "unsupported_claim": "A claim of tool use lacks corresponding successful evidence.",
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


def _owned(path: Path) -> Path:
    if path.resolve() != path or (
        path.exists() and (not path.is_file() or path.stat().st_nlink != 1)
    ):
        raise OSError("Expected an unlinked workbench file.")
    return path


def reserved_calls(folder: Path, state: dict) -> int:
    """Use the durable high-water mark, even after a crash before the next save."""
    total = state.get("calls", sum(bool(s.get("receipt")) for s in state["stages"]))
    ledger = _owned(folder / "reservations.jsonl")
    if not ledger.exists():
        return total
    entries = ledger.read_bytes().splitlines()
    # A legacy run may have used calls before the ledger was introduced.
    if not entries or not re.fullmatch(rb"[1-9][0-9]{0,2}", entries[0]):
        raise OSError("Invalid workbench reservation ledger.")
    first = int(entries[0])
    if any(line != str(i).encode() for i, line in enumerate(entries, first)):
        raise OSError("Invalid workbench reservation ledger.")
    return max(total, first + len(entries) - 1)


def _event(folder: Path, event: str, **fields) -> None:
    entry = {"time": _now(), "event": event, "run_id": folder.name, **fields}
    with _owned(folder / "events.jsonl").open("ab") as log:
        log.write((json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8"))


def recorded_reply(folder: Path, step: dict) -> str:
    """Read only a run-owned reply and bind it to the accepted raw attempt."""
    reply_id = step["reply"]["id"]
    if not re.fullmatch(r"reply_[a-f0-9]{32}", reply_id):
        raise ValueError("Invalid reply ID.")
    data = _owned(folder / (reply_id + ".txt")).read_bytes()
    if "attempts" in step:
        last = step["attempts"][-1]
        if last["reply_id"] != reply_id or last["sha256"] != _digest(data):
            raise ValueError("Inconsistent reply attempt.")
    return data.decode()


def verify_products(folder: Path, state: dict, *, copied: bool = False) -> None:
    """Replay product parsing, never tools or model calls, before reuse."""
    stages = state["stages"]
    products = [
        s
        for s in stages
        if s["kind"] in {"work", "revision"} and s["status"] == "succeeded"
    ]
    # Runs predating raw attempt records cannot contain edits or copy directives.
    if not products or not (
        copied or any("attempts" in s or "edit_base" in s for s in stages)
    ):
        return
    team = Team(
        Plan.model_validate(state["plan"]), state["question"], state["identities"]
    )
    base = state.get("context", {}).get("artifact")
    latest = {}
    for step in products:
        key = step.get("replaces", step["id"])
        original = ""
        if step["kind"] == "revision":
            previous = latest[key]
            if (
                step["depends_on"][0] != previous["id"]
                or step["read_reply_ids"][0] != previous["reply"]["id"]
            ):
                raise ValueError("Inconsistent revision input.")
            original = previous["reply"]["text"]
        reply = step["reply"]
        if not step.get("attempts"):
            raise ValueError("Missing product attempt.")
        raw = recorded_reply(folder, step)
        decision = team.receive(step, reply["id"], raw, original, prior_file=base)
        if (
            decision.kind != "product"
            or decision.text != reply["text"]
            or _digest(decision.text.encode()) != reply["sha256"]
        ):
            raise ValueError("Inconsistent saved product.")
        if decision.prior_edits:
            if step.get("edit_base") != {
                "version": base["version"],
                "sha256": base["sha256"],
            }:
                raise ValueError("Inconsistent edit base.")
        elif "edit_base" in step:
            raise ValueError("Unexpected edit base.")
        latest[key] = step


def can_copy_product(state: dict) -> bool:
    """A missing or disputed component needs explicit synthesis and disclosure."""
    plan, quality = state["plan"], state["quality"]
    review = quality.get("review", {})
    return bool(
        plan.get("long_form")
        and (plan.get("output") or {}).get("extension")
        and not quality.get("omissions")
        and not quality.get("evidence_gaps")
        and not review.get("conflicts")
        and all(c["status"] == "met" for c in review.get("criteria", []))
    )


def resolve_artifact(raw: str, state: dict, synthesis: dict) -> tuple[str, bytes]:
    """Materialize only a full file block or an exact current synthesis input."""
    if not raw.startswith("@@COPY"):
        return _artifact(raw)
    match = re.fullmatch(r"@@COPY ([a-zA-Z][a-zA-Z0-9_-]{0,63})(?:\r?\n)?", raw)
    if not match or not can_copy_product(state):
        raise ValueError(
            "Return one full @@FILE block, or an eligible @@COPY step_id alone."
        )
    key = match[1]
    latest = next(
        (
            s
            for s in reversed(state["stages"])
            if s["kind"] in {"work", "revision"}
            and s["status"] == "succeeded"
            and s.get("replaces", s["id"]) == key
        ),
        None,
    )
    if (
        not latest
        or key not in {s["id"] for s in state["plan"]["steps"]}
        or synthesis.get("sources", {}).get(key) != latest["id"]
        or latest["id"] not in synthesis["depends_on"]
    ):
        raise ValueError("Copy only a complete product using its original step ID.")
    reply = latest["reply"]
    index = synthesis["depends_on"].index(latest["id"])
    if synthesis["read_reply_ids"][index : index + 1] != [reply["id"]] or _digest(
        reply["text"].encode()
    ) != reply.get("sha256"):
        raise ValueError("The selected step does not match the synthesis input.")
    extension = state["plan"]["output"]["extension"]
    return _artifact(f"@@FILE answer.{extension}\n{reply['text']}\r\n@@END")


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
        or re.search(r"(?m)^[ \t]*@@(?:(?:FILE|WORK|COPY)(?:\s|$)|END\s*$)", content)
    ):
        raise ValueError("Invalid candidate file block.")
    return match[1], content.removesuffix("\r").encode("utf-8")
