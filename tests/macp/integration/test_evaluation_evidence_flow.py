"""D-only component integration with simulated host observations, not runtime E2E.

No model, tool broker, generated Python, or sandbox is executed here. These cases
exercise the evaluator -> run export -> pilot report path before A/B/C integration.
"""

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from macp.contracts.domain import ArtifactRef, SnapshotRef, Usage
from macp.contracts.handoff import CheckEvidence, HandoffResult
from macp.evaluation.fixtures import default_manifest_path, load_fixture_registry
from macp.evaluation.pilot import PilotConfig, PilotReport, PilotTrial
from macp.evaluation.scoring import score_handoff
from macp.telemetry.summary import (
    AttemptSummary,
    RunSummary,
    export_run,
    load_run_export,
)


def identity(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


@pytest.fixture
def component_evidence():
    fixture, *_ = load_fixture_registry()
    fixture_hash = hashlib.sha256(default_manifest_path().read_bytes()).hexdigest()
    snapshot = SnapshotRef(
        snapshot_id=identity("snapshot"), content_hash="a" * 64, revision="component_v1"
    )
    check = CheckEvidence(
        operation_id="operation_" + "b" * 64,
        ok=True,
        error_code=None,
        stdout="Simulated check result; no broker execution.",
        stderr="",
        exit_code=0,
        timed_out=False,
        duration_ms=1,
        checked_snapshot=snapshot,
    )
    handoff = HandoffResult(
        handoff_id=identity("handoff"),
        run_id=identity("run"),
        task_id=identity("task"),
        attempt_id=identity("attempt"),
        generation=0,
        summary="Simulated worker claims success.",
        artifact_refs=(
            ArtifactRef(artifact_id=identity("artifact"), content_hash="c" * 64),
        ),
        base_snapshot=snapshot,
        changed_files=("repair.py",),
        checks=(check,),
        unresolved_issues=(),
        worker_exit_reason="completed",
        proposed_next_action="Review evidence.",
    )
    return fixture, fixture_hash, snapshot, handoff


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        ("success", "accepted"),
        ("model_failure", "inconclusive"),
        ("tool_failure", "rejected"),
        ("denied_access", "rejected"),
        ("missing_credentials", "inconclusive"),
        ("unsupported_usage", "accepted"),
        ("budget_exhausted", "rejected"),
        ("invalid_check_reference", "inconclusive"),
    ],
)
def test_simulated_component_evidence_flow(
    component_evidence, tmp_path: Path, scenario, expected, request
):
    fixture, fixture_hash, snapshot, handoff = component_evidence
    (check,) = handoff.checks
    if scenario == "tool_failure":
        check = check.model_copy(update={"ok": False, "exit_code": 1})
        handoff = handoff.model_copy(update={"checks": (check,)})
    if scenario in {"model_failure", "missing_credentials"}:
        handoff = handoff.model_copy(
            update={"checks": (), "worker_exit_reason": "failed"}
        )
    verdict = score_handoff(
        fixture.fixture_id,
        handoff,
        snapshot,
        lambda _: None if scenario == "invalid_check_reference" else check,
        lambda *_: scenario not in {"denied_access", "budget_exhausted"},
    )
    assert verdict.outcome == expected
    attempt = AttemptSummary(
        task_id=handoff.task_id,
        attempt_id=handoff.attempt_id,
        agent_id=identity("agent"),
        generation=0,
        worker_exit_reason=handoff.worker_exit_reason,
        schema_valid=True,
        acceptance=verdict.outcome,
        elapsed_seconds=0.01,
        failures=() if expected == "accepted" else (scenario,),
        handoff=handoff,
    )
    run = RunSummary(
        run_id=handoff.run_id,
        fixture_id=fixture.fixture_id,
        fixture_hash=fixture_hash,
        evidence_mode="deterministic",
        elapsed_seconds=0.02,
        attempts=(attempt,),
        usage_complete=True,
    )
    retained_root = request.config.getoption("--component-evidence-root", default=None)
    output_root = Path(retained_root) / scenario if retained_root else tmp_path
    restored = load_run_export(export_run(run, output_root))
    assert restored == run
    assert restored.metrics()["total_tokens"] is None
    assert restored.metrics()["actual_cost"] is None
    config = PilotConfig(
        provider="fake",
        model="component",
        tools_hash="1" * 64,
        fixtures_hash=fixture_hash,
        evaluator_hash="2" * 64,
        sandbox_hash="3" * 64,
        root_request_budget=3,
        root_token_budget=100,
    )
    trial = PilotTrial(
        trial_id=scenario,
        mode="single",
        fixture_id=run.fixture_id,
        fixture_hash=fixture_hash,
        config_hash=config.fingerprint(),
        outcome=expected,
        run=restored,
        root_attempt_id=attempt.attempt_id,
        reason="Simulated D-only component integration.",
    )
    pending = PilotTrial(
        trial_id="pending",
        mode="parent_child",
        fixture_id=run.fixture_id,
        fixture_hash=fixture_hash,
        config_hash=config.fingerprint(),
        outcome="not_run",
        reason="Parent-child engine unavailable.",
    )
    report = PilotReport(config=config, trials=(trial, pending))
    if retained_root:
        (output_root / "pilot.json").write_text(
            report.model_dump_json(indent=2), encoding="utf-8"
        )
        (output_root / "pilot.md").write_text(report.markdown(), encoding="utf-8")
    assert report.metrics()["single"]["completion_rate"] == (
        1 if expected == "accepted" else 0
    )
    assert report.metrics()["parent_child"]["completion_rate"] is None
    assert handoff.checks == () or check.operation_id in report.markdown()
    if expected != "accepted":
        with pytest.raises(ValidationError):
            trial.model_copy(update={"outcome": "accepted"})


@pytest.mark.parametrize("overrun", ["requests", "tokens"])
@pytest.mark.parametrize(
    "token_shape", ["total", "input_only", "output_only", "components"]
)
def test_failed_child_usage_counts_against_shared_root_budget(
    component_evidence, overrun, token_shape
):
    fixture, fixture_hash, _, handoff = component_evidence
    root = AttemptSummary(
        task_id=handoff.task_id,
        attempt_id=handoff.attempt_id,
        agent_id=identity("agent"),
        generation=0,
        worker_exit_reason="completed",
        schema_valid=True,
        acceptance="accepted",
        elapsed_seconds=0.1,
        handoff=handoff,
    )
    child = AttemptSummary(
        task_id=identity("task"),
        parent_task_id=root.task_id,
        attempt_id=identity("attempt"),
        agent_id=identity("agent"),
        generation=0,
        worker_exit_reason="failed",
        schema_valid=True,
        acceptance="rejected",
        elapsed_seconds=0.1,
        failures=("tool_failed",),
    )
    token_fields = {
        "total": {"total_tokens": 60, "input_tokens": 40, "output_tokens": 20},
        "input_only": {"input_tokens": 60},
        "output_only": {"output_tokens": 60},
        "components": {"input_tokens": 30, "output_tokens": 30},
    }[token_shape]
    usage = tuple(
        Usage(
            usage_id=identity("usage"),
            run_id=handoff.run_id,
            task_id=attempt.task_id,
            attempt_id=attempt.attempt_id,
            session_id=identity("session"),
            agent_id=attempt.agent_id,
            generation=0,
            request_id=identity("request"),
            request_attempt_index=0,
            reservation_id=identity("reservation"),
            provider="fake",
            model="component",
            started_at=datetime.now(UTC),
            usage_source="fake",
            **token_fields,
            estimated_total_tokens=1000,
            estimate_source="test_fixture",
            estimate_method="fixed_upper_bound",
            estimate_version="v1",
        )
        for attempt in (root, child)
    )
    run = RunSummary(
        run_id=handoff.run_id,
        fixture_id=fixture.fixture_id,
        fixture_hash=fixture_hash,
        evidence_mode="deterministic",
        elapsed_seconds=0.2,
        attempts=(root, child),
        usage=usage,
        usage_complete=True,
    )
    assert run.metrics()["total_tokens"] == (120 if token_shape == "total" else None)
    assert run.metrics()["observed_request_attempts"] == 2
    assert run.metrics()["accepted_attempt_rate"] == 0.5
    config = PilotConfig(
        provider="fake",
        model="component",
        tools_hash="1" * 64,
        fixtures_hash=fixture_hash,
        evaluator_hash="2" * 64,
        sandbox_hash="3" * 64,
        root_request_budget=1 if overrun == "requests" else 3,
        root_token_budget=100 if overrun == "tokens" else 200,
    )
    trial = PilotTrial(
        trial_id="parent",
        mode="parent_child",
        fixture_id=run.fixture_id,
        fixture_hash=fixture_hash,
        config_hash=config.fingerprint(),
        outcome="accepted",
        run=run,
        root_attempt_id=root.attempt_id,
        reason="Simulated root claims acceptance.",
    )
    pending = PilotTrial(
        trial_id="single",
        mode="single",
        fixture_id=run.fixture_id,
        fixture_hash=fixture_hash,
        config_hash=config.fingerprint(),
        outcome="not_run",
        reason="Comparison not executed.",
    )
    with pytest.raises(ValidationError, match="budget exhaustion"):
        PilotReport(config=config, trials=(trial, pending))
    # Exact known usage at the limit is allowed; components must not be added
    # again to a reported total, and estimates must not become actual usage.
    relaxed = config.model_copy(
        update={"root_request_budget": 2, "root_token_budget": 120}
    )
    within_budget = PilotReport(
        config=relaxed,
        trials=tuple(
            item.model_copy(update={"config_hash": relaxed.fingerprint()})
            for item in (trial, pending)
        ),
    )
    assert within_budget.metrics()["parent_child"]["accepted"] == 1
    with pytest.raises(ValidationError, match="child or superseded"):
        trial.model_copy(update={"root_attempt_id": child.attempt_id})
