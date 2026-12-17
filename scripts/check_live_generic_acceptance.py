"""Audit saved 8773 evidence offline without executing agents or artifacts.

Exit 0 requires complete, consistent deliveries with recorded HTTPS calls. Failed
and blocked runs supply diagnostics only. Local records are not signed provider
attestations or a substitute for manual review.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import fields
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from macp.workspace.live_generic import RUN_ID, _consent
from macp.workspace.live_generic_hkgai import _GenericReceipt
from macp.workspace.live_plan import (
    OutputRequirements,
    Plan,
    Skill,
    parse_plan,
    parse_skill,
)
from macp.workspace.live_quality import (
    check_claims,
    check_review_claims,
    check_saved_writes,
    inspect_artifact,
    parse_review,
    public_evidence_gaps,
    retrieved_sources,
    stage_evidence,
    text_measurements,
)
from macp.workspace.live_records import (
    _digest,
    _json,
    recorded_reply,
    resolve_artifact,
    verify_products,
)
from macp.workspace.live_session import (
    SessionStore,
    _metadata,
    _owned_bytes,
    _team,
    selected_input,
)
from macp.workspace.live_tool_adapters import ApprovedPages
from macp.workspace.live_tools import TOOL_NAMES, ToolAudit, ToolExecution

_STOPPED = {"failed", "blocked"}


def _require(condition: object) -> None:
    if not condition:
        raise ValueError("Inconsistent record.")


def _interactions(folder: Path, state: dict, events: list[dict]) -> dict:
    """Corroborate observed tool outputs and user pauses without disclosing either."""
    check_saved_writes(state)
    stages = {s["id"]: s["role"] for s in state["stages"]}
    grants = state.get("tool_grants", {})
    if grants:
        _require(_owned_bytes(folder / "consent.json") == _consent(state))
    tools = Counter()
    failures = 0
    operations = set()
    evidence = state.get("evidence", [])
    results = [e for e in events if e["event"] == "tool_result"]
    for event, item in zip(results, evidence, strict=True):
        receipt = ToolExecution(**{f.name: item[f.name] for f in fields(ToolExecution)})
        _require(
            receipt.operation_id not in operations and receipt.run_id == folder.name
        )
        operations.add(receipt.operation_id)
        _require(stages[receipt.stage_id] == receipt.role)
        _require(_digest(receipt.output.encode()) == receipt.output_sha256)
        _require(receipt.as_evidence() == item)
        for field in fields(ToolAudit):
            if field.name == "output_chars":
                _require(event["output_chars"] == len(receipt.output))
            else:
                _require(event[field.name] == item[field.name])
        _require(type(receipt.ok) is bool)
        if receipt.ok:
            _require(receipt.tool_name in TOOL_NAMES and receipt.error_code is None)
            _require(receipt.tool_name in grants[receipt.role])
            if item["verification"] in {"observed", "passed"}:
                tools[receipt.tool_name] += 1
        else:
            failures += 1

    questions = state.get("questions", [])
    asked = [e for e in events if e["event"] == "ask_user"]
    pauses = 0
    waiting = False
    pending = 0
    for event in events:
        if event["event"] == "ask_user":
            _require(not waiting)
            pending += 1
        elif event["event"] == "waiting_for_user":
            _require(not waiting and pending)
            pauses += 1
            waiting = True
        elif event["event"] == "legacy_pause_closed" or (
            event["event"] == "user_action" and event["action"] == "answer"
        ):
            _require(waiting)
            waiting = False
            pending = 0
    _require(not pending and len({q["id"] for q in questions}) == len(questions))
    answered = 0
    for event, q in zip(asked, questions, strict=True):
        _require(event["question_id"] == q["id"] and event["step_id"] == q["step_id"])
        _require(stages[event["step_id"]] == q["role"])
        if q["status"] == "answered":
            _require(isinstance(q["answer"], str) and q["answer"].strip())
            answered += 1
        else:
            _require(q["status"] in {"skipped", "default"} and q["answer"] is None)
    return {
        "observed_tools": dict(tools),
        "tool_attempts": len(results),
        "tool_failures": failures,
        "human_pauses": pauses,
        "explicit_answers": answered,
        "skipped": sum(q["status"] == "skipped" for q in questions),
        "defaults": sum(q["status"] == "default" for q in questions),
    }


def _receipts(folder: Path, state: dict) -> dict:
    """Check the journal against the snapshot, including repairs and retries."""
    provider = state["provider"]
    offline = state["mode"] == "offline"
    _require(
        state["mode"] == provider["mode"]
        and provider["base_url"].startswith("https://")
    )
    journal = defaultdict(list)
    events = []
    requests = set()
    totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    unknown = set()
    length_stops = empty_length_stops = 0
    for number, line in enumerate(_owned_bytes(folder / "events.jsonl").splitlines()):
        event = json.loads(line)
        _require(event["run_id"] == folder.name)
        if number == 0:
            _require(event["event"] == "run_created" and event["mode"] == state["mode"])
            _require(event["source"] == state["source"])
            _require(event["question_sha256"] == state["question_sha256"])
            _require(
                event["skill_sha256"]
                == (_digest(_json(state["skill"])) if state["skill"] else None)
            )
        if event["event"] != "provider_receipt":
            events.append(event)
            continue
        receipt = _GenericReceipt.model_validate(event["receipt"])
        _require(receipt.request_id not in requests)
        requests.add(receipt.request_id)
        journal[event["step_id"]].append(event["receipt"])
        _require(receipt.transport == ("httpx_mock" if offline else "https"))
        _require(offline or receipt.provider == state["mode"])
        _require(receipt.model == provider["model"])
        if receipt.request_attempts:
            _require(receipt.question_sha256 == state["question_sha256"])
        if receipt.finish_reason == "length":
            length_stops += 1
            empty_length_stops += receipt.error_type == "empty_reply"
        usage = receipt.usage
        if receipt.outcome == "publishable_text":
            _require(usage.prompt_tokens and usage.completion_tokens)
            _require(
                usage.total_tokens == usage.prompt_tokens + usage.completion_tokens
            )
        for key, value in usage.model_dump().items():
            if value is None:
                unknown.add(key)
            else:
                totals[key] += value
    reserved = {
        event["step_id"]
        for event in events
        if event["event"] == "diagnostic" and event["code"] == "synthesis_reserved"
    }
    assigned = {e["step_id"] for e in events if e["event"] == "step_assigned"}
    skipped = 0
    stopped = state["status"] in _STOPPED
    if stopped:
        _require(len({s["id"] for s in state["stages"]}) == len(state["stages"]))
        _require(
            any(
                e["event"] == "run_stopped"
                and e["status"] == state["status"]
                and e["step_id"] == state["issue"]["step_id"]
                and e["code"] == state["issue"]["code"]
                for e in events
            )
        )
    for item in state["stages"]:
        records = journal.pop(item["id"], [])
        if stopped and item["status"] == "skipped":
            # Only untouched successors can lack receipts after an aborted run.
            _require(
                item["id"] not in assigned
                and not records
                and item["receipt"] is None
                and item.get("receipts", []) == []
                and not item.get("attempts")
                and not item["read_reply_ids"]
                and item["reply"] is None
            )
            skipped += 1
            continue
        if item.get("error") == "synthesis_reserved":
            # The host can decline this attempt before dispatch. Earlier calls
            # (e.g. an invalid review) must still reconcile with the journal.
            _require(
                item["id"] in reserved
                and state["status"] == "partial_success"
                and item["status"] == "failed"
                and item["kind"] in {"work", "revision", "review"}
                and item["reply"] is None
                and len(requests) == state["limits"]["max_calls"]
            )
            if not records:
                _require(
                    item["receipt"] is None
                    and item.get("receipts", []) == []
                    and not item.get("attempts")
                )
                continue
        _require(records and records == item.get("receipts", [item["receipt"]]))
        _require(records[-1] == item["receipt"])
        _require(all(r["target_role"] == item["role"] for r in records))
        if item["status"] == "succeeded":
            _require(records[-1]["outcome"] == "publishable_text")
            _require(records[-1]["history_count"] == len(item["read_reply_ids"]))
    _require(
        requests and not journal and len(requests) == state.get("calls", len(requests))
    )
    return {
        "transport": "httpx_mock" if offline else "https",
        "model_sha256": _digest(provider["model"].encode()),
        "calls": len(requests),
        "usage": {k: None if k in unknown else n for k, n in totals.items()},
        "length_stops": length_stops,
        "empty_length_stops": empty_length_stops,
        "skipped_stages": skipped,
        **_interactions(folder, state, events),
    }


def _published_file(root: Path, state: dict) -> tuple[dict, dict]:
    """Check the exact publication, independently of the quality of its contents."""
    metadata = _metadata(state)
    _require(metadata)
    folder = root / state["run_id"]
    data = _owned_bytes(folder / "artifact" / metadata["filename"])
    _require(data == state["answer"].encode() and len(data) == metadata["bytes"])
    _require(_digest(data) == metadata["sha256"])
    (synthesis,) = (s for s in state["stages"] if s["kind"] == "synthesis")
    _require(synthesis["status"] == "succeeded")
    reply = synthesis["reply"]
    _require(reply["id"] == state["artifact"]["source_reply_id"])
    raw = recorded_reply(folder, synthesis)
    _require(raw == reply["text"])
    if "sha256" in reply:
        _require(reply["sha256"] == _digest(raw.encode()))
    original, body = resolve_artifact(raw, state, synthesis)
    copied = raw.startswith("@@COPY")
    if (
        copied
        or "attempts" in synthesis
        or any("edit_base" in s for s in state["stages"])
    ):
        _require(synthesis.get("attempts"))
    verify_products(folder, state, copied=copied)
    published = metadata["filename"]
    # The host may avoid a collision by changing the stem, never the format.
    _require(body == data and Path(original).suffix == Path(published).suffix)
    _require(
        original == published
        or re.fullmatch(r"result_[a-f0-9]{32}", Path(published).stem)
    )
    return {**metadata, "text": state["answer"]}, synthesis


def _delivery(root: Path, state: dict, plan: Plan) -> tuple[dict, list[dict]]:
    artifact, synthesis = _published_file(root, state)
    evidence = stage_evidence(state, synthesis)
    check_claims(artifact["text"], evidence)
    result = inspect_artifact(
        artifact["filename"], artifact["text"], evidence, plan.output
    )
    _require(result["valid"])
    return {**artifact, "checks": result["checks"]}, evidence


def _retrieved_count(state: dict, evidence: list[dict]) -> int:
    """Count distinct page reads within the destinations bound to user consent."""
    approved = ApprovedPages(state.get("web_sources", [])).pages
    pages = [e for e in evidence if e["tool_name"] in {"web.read", "web.search"}]
    urls = set(approved).intersection(retrieved_sources(pages))
    # Provider search is a separate grant; its results need no local page list.
    if state["provider"]["base_url"] in {
        "https://api.deepseek.com",
        "https://api.deepseek.com/v1",
    }:
        search = [e for e in evidence if e["tool_name"] == "deepseek.search"]
        urls.update(retrieved_sources(search))
    return len(urls)


def _continuity(store: SessionStore, state: dict, plan: Plan) -> int | None:
    """Follow only the named head chain; a selected artifact may predate the head."""
    session = state["session_id"]
    current = state
    selected = None
    wanted = state.get("artifact_version")
    _require(type(state["version"]) is int and state["version"] >= 1)
    if state["version"] == 1:
        _require(
            session == state["run_id"] and not state.get("context") and wanted is None
        )
        # An aborted first task may never have instantiated its whole team.
        if state["status"] not in _STOPPED:
            _team(state, plan)
        return None
    team = _team(state, plan)
    # The virtual volume always follows the latest delivery, even if the
    # requester selects an older artifact. Legacy runs predate tool evidence.
    newer_files = state.get("files", {}) if "evidence" in state else None
    while current["version"] > 1:
        context = current["context"]
        _require(context["team"] == team[0] and context["session_id"] == session)
        _require(
            context["version"] == current["version"]
            and RUN_ID.fullmatch(context["head_id"])
        )
        previous = store._read(context["head_id"])
        _require(
            type(previous["version"]) is int
            and previous["version"] == current["version"] - 1
            and previous["session_id"] == session
        )
        current = previous
        if previous["status"] in {"failed", "blocked", "cancelled"}:
            continue
        _require(_team(previous, Plan.model_validate(previous["plan"])) == team)
        _require(
            previous["provider"]["base_url"]
            == state["provider"]["base_url"]
            == context["base_url"]
        )
        _require((previous["mode"] == "offline") == (state["mode"] == "offline"))
        check_saved_writes(previous)
        if "evidence" in previous:
            files = previous.get("files", {})
            if newer_files is not None:
                _require(files.items() <= newer_files.items())
            newer_files = files
        if selected is None and wanted in (None, previous["version"]):
            # A correction may intentionally inherit a deficient first draft.
            selected, _ = _published_file(store.root, previous)
            # This projection follows the selected file, not the head or a
            # recent summary. Older snapshots have no projection at all.
            if "selected_input" in state["context"]:
                linked = state["context"]["selected_input"]
                _require(
                    linked == selected_input(previous)
                    and type(linked["version"]) is int
                )
    _require(
        current["run_id"] == session
        and selected
        and selected == state["context"]["artifact"]
    )
    return selected["version"]


def _review(folder: Path, state: dict, plan: Plan) -> dict:
    quality = state.get("quality", {})
    stages = {s["id"]: s for s in state["stages"]}
    _require(len(stages) == len(state["stages"]))
    work = {s["id"]: s["role"] for s in stages.values() if s["kind"] == "work"}
    _require(work == {s.id: s.role for s in plan.steps})
    optional = {s.id for s in plan.steps if s.optional}
    latest = {}
    omissions = []
    for stage in stages.values():
        if stage["status"] != "succeeded":
            _require(
                state["status"] == "partial_success"
                and stage["status"] in {"failed", "blocked"}
            )
            fallback = None
            if stage["kind"] == "work":
                _require(stage["id"] in optional)
            elif stage["kind"] == "revision":
                fallback = latest[stage["replaces"]]
            else:
                _require(
                    stage["kind"] == "review"
                    and not stage.get("replanned")
                    and stage["error"] == "synthesis_reserved"
                )
            omissions.append(
                {"step_id": stage["id"], "error": stage["error"], "fallback": fallback}
            )
            continue
        _require(
            stage["read_reply_ids"]
            == [stages[k]["reply"]["id"] for k in stage["depends_on"]]
        )
        if stage["kind"] in {"work", "revision"}:
            check_claims(stage["reply"]["text"], stage_evidence(state, stage))
            latest[stage.get("replaces", stage["id"])] = stage["id"]
    sources = [latest[s.id] for s in plan.steps if s.id in latest]
    (final,) = (s for s in stages.values() if s["kind"] == "synthesis")
    _require(final["depends_on"] == sources)
    reviews = [
        s for s in stages.values() if s["kind"] == "review" and not s.get("replanned")
    ]
    _require(quality.get("omissions", []) == omissions)
    report = {"review": "not_requested", "omissions": len(omissions)}
    gaps = public_evidence_gaps(state, {s.id: s for s in plan.steps}, latest)
    if gaps:
        report["evidence_gaps"] = len(gaps)
    if state.get("limits", {}).get("quality_review"):
        (review,) = reviews
        _require(review["depends_on"] == sources)
        if review["status"] != "succeeded":
            _require("review" not in quality)
            return {**report, "review": "omitted"}
        result = parse_review(recorded_reply(folder, review), plan, len(plan.steps))
        check_review_claims(result, stage_evidence(state, review))
        _require(result == quality["review"] == json.loads(review["reply"]["text"]))
        gaps = sum(c["status"] != "met" for c in result["criteria"])
        conflicts = len(result["conflicts"])
        report.update(
            review="unresolved" if gaps or conflicts else "met",
            gaps=gaps,
            conflicts=conflicts,
        )
    else:
        _require(not reviews and not quality.get("review"))
    return report


def audit_run(
    root: Path,
    run_id: str,
    *,
    model: str | None = None,
    question: Path | None = None,
    document: Path | None = None,
    require_review: bool = False,
    expected_output: OutputRequirements | None = None,
    required_tools: set[str] | frozenset[str] = frozenset(),
    require_retrieved: bool = False,
) -> dict:
    """Return only allowlisted metadata and diagnostic codes, never saved content."""
    report = {"ok": False}
    section = "snapshot"
    try:
        _require(RUN_ID.fullmatch(run_id))
        report["run_id"] = run_id
        store = SessionStore(root.resolve(strict=True))
        state = store._read(run_id)
        folder = store.root / run_id
        section = "inputs"
        raw = _owned_bytes(folder / "question.txt")
        _require(
            raw == state["question"].encode()
            and _digest(raw) == state["question_sha256"]
        )
        if question:
            _require(raw == question.read_bytes())
            report["question_matched"] = True
        if document:
            _require(state["skill"]["content"].encode() == document.read_bytes())
            report["document_matched"] = True
        section = "delivery"
        _require(state["status"] in {"succeeded", "partial_success"} | _STOPPED)
        report["status"] = state["status"]
        section = "model"
        _require(model is None or state["provider"]["model"] == model)
        section = "receipts"
        report.update(_receipts(folder, state))
        section = "plan"
        (planning,) = (s for s in state["stages"] if s["kind"] == "planning")
        _require(planning["status"] == "succeeded")
        skill = (
            Skill.model_validate(state["context"]["team"])
            if state.get("context")
            else parse_skill(state["skill"])
        )
        options = state.get("planning_options", {})
        raw_plan = recorded_reply(folder, planning)
        plan = parse_plan(raw_plan, skill, **options)
        if "initial_plan" in state:
            _require(plan == Plan.model_validate(state["initial_plan"]))
            (initial,) = (s for s in state["stages"] if s.get("replanned"))
            proposal = parse_review(
                recorded_reply(folder, initial), plan, options["max_steps"]
            )
            _require(proposal == state["quality"]["initial_review"])
            plan = Plan.model_validate(
                {
                    **state["initial_plan"],
                    "steps": [*plan.steps, *proposal["additional_steps"]],
                }
            )
        _require(plan == Plan.model_validate(state["plan"]))
        if state["status"] in _STOPPED:
            work = {s["id"]: s for s in state["stages"] if s["kind"] == "work"}
            _require(work.keys() == {s.id for s in plan.steps})
            for step in plan.steps:
                item = work[step.id]
                _require(item["role"] == step.role and item["task"] == step.task)
                _require(item["depends_on"] == step.depends_on)
        report.update(roles=len(plan.roles), steps=len(plan.steps))
        section = "session"
        previous = _continuity(store, state, plan)
        source = state["source"]
        if previous is not None:
            _require(source == "session" and state["skill"] is None)
        elif skill is None:
            _require(source == "auto" and state["skill"] is None)
        elif isinstance(skill, Skill):
            _require(source == ("hybrid" if options.get("hybrid") else "document"))
        else:
            _require(source == "extracted")
        report.update(
            source=source,
            previous_run_id=state.get("context", {}).get("head_id"),
            session_id=state["session_id"],
            version=state["version"],
            prior_version=previous,
        )
        if state["status"] in _STOPPED:
            # A valid plan and reconciled calls are evidence, never a delivery.
            report["issues"] = (
                ["httpx_mock", "delivery"]
                if report["transport"] == "httpx_mock"
                else ["delivery"]
            )
            return report
        section = "artifact"
        artifact, evidence = _delivery(store.root, state, plan)
        if conflicts := artifact["checks"].get("sum_conflict_lines"):
            report["sum_conflict_lines"] = conflicts
        report["artifact_sha256"] = _digest(artifact["text"].encode())
        section = "review"
        report.update(_review(folder, state, plan))
        issues = []
        if report["transport"] == "httpx_mock":
            issues.append("httpx_mock")
        if report["status"] != "succeeded" or report["omissions"]:
            issues.append("incomplete")
        if report["review"] in {"unresolved", "omitted"} or (
            require_review and report["review"] != "met"
        ):
            issues.append("review")
        section = "evidence_gaps"
        gaps = state.get("quality", {}).get("evidence_gaps", [])
        _require(isinstance(gaps, list) and all(isinstance(g, dict) for g in gaps))
        if gaps or report.get("evidence_gaps"):
            report["evidence_gaps"] = max(len(gaps), report.get("evidence_gaps", 0))
            issues.append("evidence_gaps")
        # Independently supplied requirements must not be silently skipped
        # just because the planner omitted them or this is an older run.
        section = "output"
        if expected_output:
            report["extension"] = artifact["filename"].rsplit(".", 1)[-1]
            if expected_output.min_words or expected_output.max_words:
                report["words"] = len(artifact["text"].split())
                if "text.analyze" in required_tools:
                    matched = text_measurements(artifact["text"], evidence)[
                        "text_analysis_ids"
                    ]
                    report["measured_final_text"] = bool(matched)
                    if not matched:
                        issues.append("unmeasured_text")
            try:
                inspect_artifact(
                    artifact["filename"], artifact["text"], [], expected_output
                )
            except ValueError:
                issues.append("output")
        if missing := required_tools.difference(report["observed_tools"]):
            report["missing_tools"] = sorted(missing)
            issues.append("tools")
        if require_retrieved:
            section = "retrieval"
            report["retrieved_sources"] = _retrieved_count(state, evidence)
            if not report["retrieved_sources"]:
                issues.append("retrieval")
        report.update(ok=not issues, issues=issues)
    except Exception:  # noqa: BLE001 - never echo input, provider errors or paths
        report["issues"] = [section]
    return report


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        super().error("Invalid arguments. Use --help for usage.")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(prog="check_live_generic_acceptance.py", description=__doc__)
    parser.add_argument(
        "--root",
        required=True,
        type=Path,
        help="Local run store, e.g. .macp/live-generic",
    )
    parser.add_argument("--model", help="Require this exact model on every receipt.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--consecutive",
        action="store_true",
        help="Require one session from v1, each task selecting its immediate predecessor.",
    )
    modes.add_argument(
        "--require-auto",
        action="store_true",
        help="Require independent first tasks with no role document or session context.",
    )
    parser.add_argument(
        "--require-review",
        action="store_true",
        help="Reject runs without a completed quality review.",
    )
    parser.add_argument(
        "--extension",
        action="append",
        nargs=2,
        default=[],
        metavar=("RUN_ID", "EXT"),
        help="Require a specific output extension without a dot, independently of the plan.",
    )
    parser.add_argument(
        "--words",
        action="append",
        nargs=3,
        default=[],
        metavar=("RUN_ID", "MIN", "MAX"),
        help="Require a whole-file prose word count within these inclusive bounds.",
    )
    parser.add_argument(
        "--require-tool",
        action="append",
        nargs=2,
        default=[],
        metavar=("RUN_ID", "NAME"),
        help="Require an observed successful tool operation for this run. Repeatable.",
    )
    parser.add_argument(
        "--require-retrieved",
        action="append",
        default=[],
        metavar="RUN_ID",
        help="Require retrieved public page text, not search snippets. Repeat per run.",
    )
    for option in ("--document", "--question"):
        parser.add_argument(
            option,
            action="append",
            nargs=2,
            metavar=("RUN_ID", "FILE"),
            default=[],
            help="Compare exact input bytes; repeat for other runs.",
        )
    parser.add_argument("ids", nargs="+", metavar="RUN_ID")
    args = parser.parse_args(argv)
    if len(set(args.ids)) != len(args.ids):
        parser.error("Duplicate run.")
    if args.consecutive and len(args.ids) < 2:
        parser.error("Supply at least two runs in order.")
    inputs = {key: {} for key in args.ids}
    for kind in ("document", "question"):
        for key, path in getattr(args, kind):
            if key not in inputs or kind in inputs[key]:
                parser.error("Unknown or duplicate input.")
            inputs[key][kind] = Path(path)
    constraints = {key: {} for key in args.ids}
    for key, ext in args.extension:
        if key not in inputs or "extension" in constraints[key]:
            parser.error("Unknown run or duplicate extension.")
        constraints[key]["extension"] = ext
    for key, low, high in args.words:
        if key not in inputs or "min_words" in constraints[key]:
            parser.error("Unknown run or duplicate word range.")
        if not all(re.fullmatch(r"[0-9]{1,6}", value) for value in (low, high)):
            parser.error("Invalid word range.")
        constraints[key].update(min_words=int(low), max_words=int(high))
    for key, requested in constraints.items():
        if requested:
            try:
                inputs[key]["expected_output"] = OutputRequirements.model_validate(
                    requested
                )
            except ValueError:
                parser.error("Invalid output requirement.")
    for key, name in args.require_tool:
        if key not in inputs or name not in TOOL_NAMES:
            parser.error("Unknown run or tool.")
        inputs[key].setdefault("required_tools", set()).add(name)
    for key in args.require_retrieved:
        if key not in inputs or "require_retrieved" in inputs[key]:
            parser.error("Unknown run or duplicate retrieval requirement.")
        inputs[key]["require_retrieved"] = True
    results = [
        audit_run(
            args.root,
            key,
            model=args.model,
            require_review=args.require_review,
            **options,
        )
        for key, options in inputs.items()
    ]
    for number, row in enumerate(results, start=1):
        if args.consecutive and (
            row.get("session_id") != args.ids[0]
            or row.get("version") != number
            or (number > 1 and row.get("previous_run_id") != args.ids[number - 2])
            or row.get("prior_version") != (number - 1 if number > 1 else None)
        ):
            row["issues"].append("sequence")
            row["ok"] = False
        if args.require_auto and row.get("source") != "auto":
            row["issues"].append("not_auto")
            row["ok"] = False
    print(
        json.dumps(
            {
                "scope": "Local structural evidence only; provider authenticity and semantic quality are not verified.",
                "runs": results,
            },
            indent=2,
        )
    )
    return 0 if all(row["ok"] for row in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
