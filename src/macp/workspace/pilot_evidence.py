"""Export an actual fixture trial; assemble existing trial directories for D's reporter."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from macp.agents.turn_action import PROMPT_VERSION, SCHEMA_VERSION
from macp.contracts.domain import ArtifactRef, ContractModel, Sha256
from macp.contracts.handoff import CheckEvidence, HandoffResult
from macp.evaluation.pilot import PilotConfig, PilotReport, PilotTrial
from macp.evaluation.pipeline import (
    EMPTY_NOTES_HASH,
    AttributedOperation,
    FixedPipelineConfig,
    PipelineEvidence,
    PipelineStage,
    WorkItemTrace,
)
from macp.runtime.engine import stable_id
from macp.runtime.evidence import CheckOrigin
from macp.runtime.fixture_catalog import FIXTURE_IDS, fixture_spec
from macp.telemetry.summary import (
    AttemptSummary,
    RunSummary,
    export_run,
    load_run_export,
)
from macp.workspace.models import Member
from macp.workspace.pilot_capture import HostCapture, capture
from macp.workspace.teammates import DEFAULT_TEAMMATES

if TYPE_CHECKING:
    from macp.workspace.fixture_host import _FixtureWorkspaceService


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _digest(data: object) -> str:
    return _sha(json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii"))


def _source_hash(*names: str) -> str:
    # Hash the actual host implementations, normalizing checkout line endings only.
    package = Path(__file__).resolve().parents[1]
    return _digest(
        {
            n: _sha((package / n).read_text(encoding="utf-8").encode("utf-8"))
            for n in names
        }
    )


class FrozenConditions(ContractModel):
    provider: Literal["fake"] = "fake"
    model: Literal["fixed-responses-v1"] = "fixed-responses-v1"
    tools_hash: Sha256
    fixtures_hash: Sha256
    evaluator_hash: Sha256
    sandbox_hash: Sha256
    profiles_hash: Sha256
    required_checks_hash: Sha256


def freeze_conditions(origin: CheckOrigin) -> FrozenConditions:
    """Freeze the whole two-fixture experiment, not the selected arm of one run."""
    from macp.runtime.pilot_fixture_port import fixture_argument_models

    all_specs = tuple(fixture_spec(i) for i in sorted(FIXTURE_IDS))
    return FrozenConditions(
        tools_hash=_digest(
            [
                _source_hash(
                    "runtime/fixture_port.py",
                    "runtime/pilot_fixture_port.py",
                    "runtime/pilot_fixture_vault.py",
                    "runtime/pilot_fixture_patch.py",
                    "runtime/fixture_catalog.py",
                    "runtime/dispatch.py",
                    "tools/broker.py",
                ),
                {
                    s.fixture_id: {
                        k: v.model_json_schema()
                        for k, v in fixture_argument_models(s.fixture_id).items()
                    }
                    for s in all_specs
                },
            ]
        ),
        fixtures_hash=_digest(
            {
                s.fixture_id: [
                    s.objective,
                    s.source_path,
                    s.initial_sha256,
                    s.public_test,
                    s.test_sha256,
                ]
                for s in all_specs
            }
        ),
        evaluator_hash=_source_hash(
            "runtime/evidence.py",
            "runtime/fixture_final.py",
            "runtime/single_final.py",
            "evaluation/scoring.py",
            "evaluation/pipeline.py",
            "evaluation/pilot.py",
        ),
        sandbox_hash=_digest(
            [
                origin.model_dump(mode="json"),
                _source_hash(
                    "runtime/local_fixture_docker.py",
                    "runtime/pilot_fixture_docker.py",
                    "sandbox/policy.py",
                    "sandbox/docker.py",
                ),
            ]
        ),
        profiles_hash=_digest(
            [
                tuple(t.model_dump(mode="json") for t in DEFAULT_TEAMMATES),
                "coordinator_v1",
                SCHEMA_VERSION,
                PROMPT_VERSION,
                {s.fixture_id: s.transcript_sha256 for s in all_specs},
                _source_hash(
                    "agents/turn_action.py",
                    "agents/runner.py",
                    "runtime/engine.py",
                    "runtime/review_stages.py",
                    "workspace/turn_context.py",
                    "workspace/service.py",
                    "workspace/store.py",
                    "workspace/host_notes.py",
                    "workspace/single_root.py",
                    "workspace/bridge.py",
                    "workspace/review_pipeline.py",
                    "workspace/__main__.py",
                    "workspace/fixture_options.py",
                    "workspace/fixture_host.py",
                    "adapters/fake.py",
                ),
            ]
        ),
        required_checks_hash=_digest(
            {s.fixture_id: [s.check_argv, s.test_sha256] for s in all_specs}
        ),
    )


def _config(raw: HostCapture, common: FrozenConditions) -> PilotConfig:
    run = raw.run
    if (
        raw.command.budget != run.budget
        or raw.command.deadline_at != run.wall_deadline_at
        or (raw.command.deadline_at - raw.command.created_at).total_seconds()
        != run.active_deadline_seconds
    ):
        raise ValueError("The run did not retain its original root limits.")
    return PilotConfig(
        **common.model_dump(exclude={"profiles_hash", "required_checks_hash"}),
        root_request_budget=run.budget.max_model_calls,
        root_token_budget=run.budget.max_tokens,
        pipeline=FixedPipelineConfig(
            notes_mode="empty",
            notes_hash=EMPTY_NOTES_HASH,
            profiles_hash=common.profiles_hash,
            required_checks_hash=common.required_checks_hash,
            root_wall_seconds=run.active_deadline_seconds,
        ),
    )


class Incomplete(ValueError):
    """Facts were observed, but representing a D trial would require inventing a field."""


def _usage_complete(raw: HostCapture, config: PilotConfig) -> bool:
    holds = {r.request_id: r for r in raw.reservations if r.kind == "model_request"}
    receipts = {r.identity.request_id: r for r in raw.turns}
    if len(holds) != sum(r.kind == "model_request" for r in raw.reservations) or len(
        receipts
    ) != len(raw.turns):
        raise ValueError("Duplicate request evidence.")
    observed = {(u.request_id, u.request_attempt_index): u for u in raw.usage}
    expected = set()
    for key, turn in receipts.items():
        r, identity = turn.model_request, turn.identity
        if r is None or not r.request_attempts:
            continue
        if turn.included_notes != () or turn.notes_sha256 not in {
            None,
            EMPTY_NOTES_HASH,
        }:
            raise Incomplete("empty_note_projection_unverified")
        if (r.provider, r.model) != (config.provider, config.model):
            raise Incomplete("provider_model_mismatch")
        for i in range(r.request_attempts):
            expected.add((key, i))
            u, hold = observed.get((key, i)), holds.get(key)
            if (
                u is None
                or hold is None
                or hold.run_id != raw.run.run_id
                or hold.root_ledger_id != raw.run.root_ledger_id
                or (
                    u.task_id,
                    u.attempt_id,
                    u.agent_id,
                    u.session_id,
                    u.generation,
                    u.reservation_id,
                )
                != (
                    identity.task_id,
                    identity.attempt_id,
                    identity.agent_id,
                    identity.session_id,
                    identity.generation,
                    identity.budget_reservation_id,
                )
                or u.reservation_id != hold.reservation_id
                or (u.provider, u.model) != (r.provider, r.model)
            ):
                return False
    return (
        set(holds) == set(receipts)
        and set(observed) == expected
        and len(observed) == len(raw.usage)
    )


def _operations(raw: HostCapture) -> tuple[tuple[AttributedOperation, ...], bool]:
    result = []
    complete = True
    for fact in raw.tools:
        req, receipt = fact.request, fact.receipt
        if (
            receipt is None
            or receipt.fence != req.fence
            or receipt.identity != req.identity
            or req.run_id != raw.run.run_id
            or receipt.state not in {"completed", "failed"}
            or fact.dispatch_state != "delivered"
            or receipt.result is None
        ):
            complete = False
            continue
        result.append(
            AttributedOperation(
                task_id=req.fence.task_id,
                attempt_id=req.fence.attempt_id,
                generation=req.fence.generation,
                observation=receipt.result,
            )
        )
    return tuple(result), complete


def _trial(
    raw: HostCapture, config: PilotConfig, ref: ArtifactRef, repetition: int
) -> PilotTrial:
    run, item = raw.run, raw.item
    # The coordinator may admit a Reviewer identity before releasing any work
    # to it. Keep that reservation/pending task in raw.json, never pretend the
    # Reviewer executed, exited, or took zero seconds on an aborted prefix.
    touched = {r.identity.attempt_id for r in raw.turns} | {u.attempt_id for u in raw.usage} | {
        r.attempt_id for r in raw.reservations if r.kind == "model_request"
    } | {t.request.fence.attempt_id for t in raw.tools} | {e.attempt_id for e in raw.events}
    attempts = tuple(a for a in raw.attempts if (a.task_id == run.root_task_id or
                     a.attempt_id in touched or a.lease_owner or a.last_durable_turn is not None
                     or a.active_job_ids or (a.state == "ended" and a.exit_reason == "completed")))
    if run.state not in {"succeeded", "failed", "cancelled"} or any(a.exit_reason is None for a in attempts):
        raise Incomplete("run_or_attempt_not_terminal")
    if config.pipeline is None:
        raise ValueError("Missing fixed-pipeline configuration.")
    usage_complete = _usage_complete(raw, config)
    operations, tool_complete = _operations(raw)
    coding = {s.task_id: s for s in raw.coding}
    reviews = {r.report.request.task_id: r for r in raw.reviews}
    hands = {h.handoff_id: h for h in raw.handoffs}
    sessions = {s.session_id: s for s in raw.sessions}
    positions = {
        t.task_id: (
            t.stage.removeprefix("rework_"),
            int(t.stage.startswith("rework_")),
            t.input_revision,
        )
        for t in raw.stage_bindings
    }
    if raw.mode == "coder_reviewer":
        positions.setdefault(
            raw.binding.task_id, ("coder", 0, raw.binding.input_revision)
        )
    final = raw.finals[0] if len(raw.finals) == 1 else None
    positions[run.root_task_id] = (
        "single" if raw.mode == "single" else "coordinator",
        0,
        final.source_input_revision if final else raw.binding.input_revision,
    )
    task_ids = {a.task_id for a in attempts}
    if not task_ids.issubset(positions):
        raise Incomplete("stage_admission_mapping_incomplete")
    positions = {key: position for key, position in positions.items() if key in task_ids}
    by_task = {t.task_id: t for t in raw.tasks}
    previous = None
    stages = []
    for task_id, (role, cycle, revision) in sorted(
        positions.items(),
        key=lambda x: (
            x[1][1],
            {"coordinator": 0, "single": 0, "coder": 1, "reviewer": 2}[x[1][0]],
        ),
    ):
        stage, review = coding.get(task_id), reviews.get(task_id)
        input_candidate = None
        if stage:
            if stage.fixture_id != raw.fixture_id or stage.check_origin != raw.origin:
                raise Incomplete("coding_stage_provenance_mismatch")
            revision = stage.source_input_revision
        if cycle and role == "coder":
            base_read = next(
                (
                    t.request
                    for t in raw.tools
                    if t.request.fence.task_id == task_id
                    and t.request.tool_name == "fs.read"
                    and t.dispatch_state == "delivered"
                ),
                None,
            )
            if (
                previous is None
                or base_read is None
                or base_read.snapshot.content_hash != previous.content_hash
                or base_read.snapshot.revision != previous.revision
            ):
                raise Incomplete("rework_base_not_observed")
            input_candidate = previous
        if review:
            input_candidate, revision = (
                review.report.evidence.snapshot,
                review.report.evidence.input_revision,
            )
        output = stage.candidate_snapshot if stage else None
        stages.append(
            PipelineStage(
                task_id=task_id,
                role=role,
                cycle=cycle,
                notes_hash=EMPTY_NOTES_HASH,
                input_revision=revision,
                input_candidate=input_candidate,
                output_candidate=output,
            )
        )
        if role in {"single", "coder"}:
            previous = output

    latest_root = max(
        (a for a in raw.attempts if a.task_id == run.root_task_id),
        key=lambda a: a.generation,
    )
    root_end = raw.terminal_time(latest_root)
    if root_end is None:
        raise Incomplete("root_terminal_timestamp_unknown")
    elapsed = (root_end - raw.command.created_at).total_seconds()
    summaries = []
    for a in attempts:
        task, session = by_task[a.task_id], sessions[a.session_id]
        root = a.attempt_id == latest_root.attempt_id
        stage, review = coding.get(a.task_id), reviews.get(a.task_id)
        stage = stage if stage and stage.attempt_id == a.attempt_id else None
        review = (
            review
            if review and review.report.request.attempt_id == a.attempt_id
            else None
        )
        hand = hands.get(stage.handoff_id) if stage else None
        verdict = stage.verdict if hand else "inconclusive"
        if review and a.exit_reason == "completed":
            # This is a projection of the *reviewer's* private envelope, not a new
            # candidate/check or the coder's verdict assigned to another attempt.
            e, decision = review.report.evidence, review.report.decision.args
            hand = HandoffResult(
                handoff_id=stable_id("handoff", a.attempt_id + ":review-export"),
                run_id=run.run_id,
                task_id=a.task_id,
                attempt_id=a.attempt_id,
                generation=a.generation,
                summary=decision.summary,
                artifact_refs=(e.candidate,),
                base_snapshot=e.snapshot,
                changed_files=(),
                checks=e.handoff.checks,
                unresolved_issues=decision.remaining_issues,
                worker_exit_reason=a.exit_reason,
                proposed_next_action="Coordinator evaluates the reviewed candidate.",
            )
        if root and final and final.attempt_id == a.attempt_id:
            verdict = {"not_accepted": "inconclusive"}.get(
                final.root_final_validation, final.root_final_validation
            )
            if raw.mode != "single":
                checked = CheckEvidence(
                    **final.observation.model_dump(),
                    checked_snapshot=final.candidate_snapshot,
                )
                hand = HandoffResult(
                    handoff_id=stable_id("handoff", a.attempt_id + ":final-export"),
                    run_id=run.run_id,
                    task_id=a.task_id,
                    attempt_id=a.attempt_id,
                    generation=a.generation,
                    summary=final.reason_code,
                    artifact_refs=final.artifact_refs,
                    base_snapshot=final.candidate_snapshot,
                    changed_files=(),
                    checks=(checked,),
                    unresolved_issues=(),
                    worker_exit_reason=a.exit_reason,
                    proposed_next_action="Record the independent host verdict; delivery is separate.",
                )
        if not root and a.error_code and (hand is None or verdict != "accepted") and not review:
            verdict = "rejected" if stage and stage.verdict == "rejected" else "inconclusive"
        finish = raw.terminal_time(a)
        # Child work starts at the first attempt-owned model hold. Never derive
        # stage durations by dividing root elapsed time or summing request times.
        begins = [
            r.created_at
            for r in raw.reservations
            if r.attempt_id == a.attempt_id and r.kind == "model_request"
        ]
        first = raw.command.created_at if root else min(begins, default=None)
        if finish is None or first is None or finish < first or elapsed < 0:
            raise Incomplete("attempt_elapsed_unavailable")
        summaries.append(
            AttemptSummary(
                task_id=a.task_id,
                parent_task_id=task.parent_task_id,
                attempt_id=a.attempt_id,
                agent_id=session.agent_id,
                generation=a.generation,
                worker_exit_reason=a.exit_reason,
                schema_valid=hand is not None,
                acceptance=verdict,
                elapsed_seconds=(finish - first).total_seconds(),
                failures=(a.error_code,) if a.error_code else (),
                handoff=hand,
            )
        )
    summary = RunSummary(
        run_id=run.run_id,
        fixture_id=raw.fixture_id,
        fixture_hash=_fixture_hash(raw.fixture_id),
        evidence_mode="sandbox" if raw.origin.backend == "docker" else "deterministic",
        elapsed_seconds=elapsed,
        attempts=tuple(summaries),
        usage=raw.usage,
        usage_complete=usage_complete,
    )
    evidence = PipelineEvidence(
        workspace=WorkItemTrace(
            workspace_id=item.workspace_id,
            work_item_id=item.work_item_id,
            thread_id=item.thread_id,
            claim_revision=item.claim_revision,
            input_revision=item.input_revision,
        ),
        stages=tuple(stages),
        final_candidate=final.candidate_snapshot if final else None,
        operations=operations,
        tool_coverage_complete=tool_complete,
        raw_evidence_refs=(ref,),
    )
    outcome = "inconclusive"
    if run.state == "cancelled":
        outcome = "cancelled"
    elif final and final.root_final_validation in {"accepted", "rejected"}:
        outcome = final.root_final_validation
    elif (
        any(
            s.verdict == "rejected" and s.check_origin == raw.origin for s in raw.coding
        )
        and raw.origin.backend == "docker"
    ):
        outcome = "rejected"
    if outcome == "accepted" and (
        run.state != "succeeded" or not usage_complete or not tool_complete
    ):
        outcome = "inconclusive"
    reason = (
        final.reason_code
        if final
        else latest_root.error_code or raw.start.error_code or run.state
    )
    if (
        final
        and outcome == "inconclusive"
        and final.root_final_validation == "accepted"
    ):
        reason = "incomplete_request_or_tool_accounting"
    trial = PilotTrial(
        trial_id=run.run_id,
        repetition=repetition,
        mode=raw.mode,
        fixture_id=raw.fixture_id,
        fixture_hash=summary.fixture_hash,
        config_hash=config.fingerprint(),
        outcome=outcome,
        run=summary,
        root_attempt_id=latest_root.attempt_id,
        reason=reason,
        pipeline=evidence,
        interventions=tuple(
            f"{e.kind}:{e.event_id}"
            for e in raw.workspace_events
            if e.kind
            in {
                "input_clarified",
                "cancel_requested",
                "execution_resume_requested",
                "delivery_reviewed",
            }
        ),
    )
    evidence.validate_run(
        summary, mode=raw.mode, outcome=outcome, config=config.pipeline
    )
    return trial


def _fixture_hash(fixture_id: str) -> str:
    spec = fixture_spec(fixture_id)
    return _digest(
        {spec.source_path: spec.initial_sha256, spec.public_test: spec.test_sha256}
    )


def export_trial(
    service: _FixtureWorkspaceService,
    member: Member,
    work_item_id: str,
    output_root: Path,
    *,
    repetition: int = 0,
) -> Path:
    """Owner-only local export. Write immutable raw facts even for an unfinished run."""
    if type(repetition) is not int or repetition < 0:
        raise ValueError("Repetition must be a nonnegative integer.")
    raw = capture(service, member, work_item_id)
    config = _config(raw, service.pilot_conditions)
    payload = raw.model_dump_json(indent=2).encode("utf-8")
    checksum = _sha(payload)
    ref = ArtifactRef(
        artifact_id=stable_id("artifact", raw.run.run_id + ":pilot-raw:" + checksum),
        content_hash=checksum,
    )
    directory = Path(output_root) / raw.run.run_id
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    files = {
        "raw.json": payload,
        "config.json": config.model_dump_json(indent=2).encode("utf-8"),
    }
    # Preserve the actual facts before formatting or validating their projection.
    # A comparison-schema limitation must not erase a run from the inventory.
    for name, data in files.items():
        with (directory / name).open("xb") as stream:
            stream.write(data)
    try:
        trial = _trial(raw, config, ref, repetition)
    except ValueError as exc:
        name = "incomplete.json"
        data = json.dumps(
            {
                "run_id": raw.run.run_id,
                "reason": str(exc) if isinstance(exc, Incomplete) else "pilot_contract_validation_failed",
                "raw_evidence_ref": ref.model_dump(mode="json"),
            },
            indent=2,
        ).encode()
    else:
        export_run(trial.run, directory / "bundle")
        name, data = "trial.json", trial.model_dump_json(indent=2).encode("utf-8")
    with (directory / name).open("xb") as stream:
        stream.write(data)
    files[name] = data
    with (directory / "pilot-seal.json").open("x", encoding="utf-8") as stream:
        json.dump(
            {name: _sha(data) for name, data in files.items()}, stream, sort_keys=True
        )
    return directory


def _read(directory: Path, name: str) -> bytes:
    path = directory / name
    if (
        directory.is_symlink()
        or path.is_symlink()
        or not path.is_file()
        or path.stat().st_size > 32 * 1024 * 1024
    ):
        raise ValueError("Expected bounded regular pilot evidence files.")
    return path.read_bytes()


def assemble_report(run_dirs: Sequence[Path]) -> PilotReport:
    """Only combine verified bundles, never fill a missing outcome or silently drop one."""
    trials, config = [], None
    for directory in map(Path, run_dirs):
        seal = json.loads(_read(directory, "pilot-seal.json"))
        required = {"raw.json", "trial.json", "config.json"}
        if not isinstance(seal, dict) or set(seal) != required:
            raise ValueError("A run is incomplete or has no full trial seal.")
        files = {name: _read(directory, name) for name in required}
        if any(seal[n] != _sha(data) for n, data in files.items()):
            raise ValueError("A pilot evidence file failed its hash check.")
        frozen = PilotConfig.model_validate_json(files["config.json"])
        if config is not None and frozen != config:
            raise ValueError("Pilot trials use different frozen conditions.")
        config = frozen
        trial = PilotTrial.model_validate_json(files["trial.json"])
        expected = ArtifactRef(
            artifact_id=stable_id(
                "artifact", directory.name + ":pilot-raw:" + seal["raw.json"]
            ),
            content_hash=seal["raw.json"],
        )
        if (
            trial.pipeline is None
            or trial.pipeline.raw_evidence_refs != (expected,)
            or trial.run is None
            or trial.run.run_id != directory.name
            or load_run_export(directory / "bundle" / directory.name) != trial.run
        ):
            raise ValueError("The trial is not bound to this raw and summary bundle.")
        trials.append(trial)
    if config is None:
        raise ValueError("No trial directories supplied.")
    return PilotReport(config=config, trials=tuple(trials))


def assemble_matrix(run_dirs: Sequence[Path]) -> PilotReport:
    """Require both frozen fixture pairs in one repetition, including real failures."""
    report = assemble_report(run_dirs)
    expected = {(fixture, mode) for fixture in FIXTURE_IDS for mode in ("single", "coder_reviewer")}
    if (
        report.config.pipeline is None
        or len(report.trials) != len(expected)
        or {(t.fixture_id, t.mode) for t in report.trials} != expected
        or len({t.repetition for t in report.trials}) != 1
    ):
        raise ValueError("Expected both fixture/mode pairs from one four-cell repetition.")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", action="store_true", help="Require the complete two-fixture, two-mode repetition.")
    parser.add_argument("--output", type=Path, help="Write UTF-8 JSON to a new file (default: stdout).")
    parser.add_argument("run_dirs", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        report = (assemble_matrix if args.matrix else assemble_report)(args.run_dirs)
        payload = report.model_dump_json(indent=2)
        if args.output is not None:
            with args.output.open("x", encoding="utf-8") as stream:
                stream.write(payload + "\n")
        else:
            print(payload)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"Cannot assemble pilot evidence: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
