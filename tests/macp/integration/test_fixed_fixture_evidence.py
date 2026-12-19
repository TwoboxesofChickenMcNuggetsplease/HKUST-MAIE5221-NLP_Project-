"""Run trusted fixed fixtures through D's scoring and evidence pipeline.

These are local component tests of checked-in Python, not a model, broker,
container, or parent-child runtime. No generated or user-supplied code is run.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest

from macp.contracts.domain import ArtifactRef, SnapshotRef, derive_operation_id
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


@pytest.mark.parametrize(
    "fixture", load_fixture_registry(), ids=lambda value: value.fixture_id
)
@pytest.mark.parametrize("solution, expected_exit", [("correct", 0), ("incorrect", 1)])
def test_fixed_fixture_result_flows_into_report(
    fixture, solution, expected_exit, tmp_path, request
):
    started = time.perf_counter()
    retained_root = request.config.getoption("--component-evidence-root", default=None)
    output_root = Path(retained_root) if retained_root else tmp_path / "evidence"
    output_root = output_root / f"actual-{fixture.fixture_id}-{solution}"
    output_root.mkdir(parents=True, exist_ok=False)
    workspace = tmp_path / "fixture"
    shutil.copytree(fixture.root / "initial", workspace)
    shutil.copytree(fixture.root / "public_tests", workspace / "public_tests")
    relative_file = fixture.files[0].split("/", 1)[1]
    target = workspace / relative_file
    base = SnapshotRef(
        snapshot_id=identity("snapshot"),
        revision="fixture_initial_v1",
        content_hash=hashlib.sha256(target.read_bytes()).hexdigest(),
    )
    shutil.copy2(fixture.root / "solutions" / solution / relative_file, target)
    artifact_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    snapshot = SnapshotRef(
        snapshot_id=identity("snapshot"),
        revision="fixture_candidate_v1",
        content_hash=artifact_hash,
    )
    command = [sys.executable, "-X", "utf8", "-m", "pytest", "-q", fixture.public_test]
    test_started = time.perf_counter()
    result = subprocess.run(
        command,
        cwd=workspace,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    test_elapsed = time.perf_counter() - test_started
    (output_root / "stdout.txt").write_text(result.stdout, encoding="utf-8")
    (output_root / "stderr.txt").write_text(result.stderr, encoding="utf-8")
    (output_root / "execution.json").write_text(
        json.dumps(
            {
                "scope": "Trusted fixed fixture on the local host; no broker or sandbox",
                "command": command,
                "working_directory": str(workspace),
                "exit_code": result.returncode,
                "elapsed_seconds": test_elapsed,
                "artifact_sha256": artifact_hash,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    assert result.returncode == expected_exit, result.stdout + result.stderr
    attempt_id = identity("attempt")
    observed = CheckEvidence(
        operation_id=derive_operation_id(attempt_id, 0, 0),
        ok=result.returncode == 0,
        error_code=None,
        stdout=result.stdout,
        stderr=result.stderr,
        exit_code=result.returncode,
        timed_out=False,
        duration_ms=round(test_elapsed * 1000),
        checked_snapshot=snapshot,
    )
    observation_path = output_root / "check.json"
    observation_path.write_text(observed.model_dump_json(indent=2), encoding="utf-8")
    artifact = ArtifactRef(artifact_id=identity("artifact"), content_hash=artifact_hash)
    shutil.copy2(target, output_root / relative_file)
    handoff = HandoffResult(
        handoff_id=identity("handoff"),
        run_id=identity("run"),
        task_id=identity("task"),
        attempt_id=attempt_id,
        generation=0,
        summary="Fixture candidate is ready for review.",
        artifact_refs=(artifact,),
        base_snapshot=base,
        changed_files=(relative_file,),
        checks=(observed,),
        unresolved_issues=(),
        worker_exit_reason="completed",
        proposed_next_action="Review the actual public-test result.",
    )

    def resolve_check(operation_id: str) -> CheckEvidence | None:
        stored = CheckEvidence.model_validate_json(
            observation_path.read_text(encoding="utf-8")
        )
        return stored if operation_id == stored.operation_id else None

    def verify_fixture(
        candidate: HandoffResult, candidate_snapshot: SnapshotRef
    ) -> bool:
        # This verifier covers this trusted component fixture only. A's host must
        # supply live grants, generations, and artifact authority for runtime use.
        return (
            candidate == handoff
            and candidate_snapshot == snapshot
            and hashlib.sha256(target.read_bytes()).hexdigest() == artifact.content_hash
        )

    verdict = score_handoff(
        fixture.fixture_id, handoff, snapshot, resolve_check, verify_fixture
    )
    expected = "accepted" if expected_exit == 0 else "rejected"
    assert verdict.outcome == expected
    attempt = AttemptSummary(
        task_id=handoff.task_id,
        attempt_id=attempt_id,
        agent_id=identity("agent"),
        generation=0,
        worker_exit_reason="completed",
        schema_valid=True,
        acceptance=verdict.outcome,
        elapsed_seconds=time.perf_counter() - started,
        failures=() if expected_exit == 0 else ("public_tests_failed",),
        handoff=handoff,
    )
    fixture_hash = hashlib.sha256(default_manifest_path().read_bytes()).hexdigest()
    run = RunSummary(
        run_id=handoff.run_id,
        fixture_id=fixture.fixture_id,
        fixture_hash=fixture_hash,
        evidence_mode="deterministic",
        elapsed_seconds=time.perf_counter() - started,
        attempts=(attempt,),
        usage_complete=True,
    )
    restored = load_run_export(export_run(run, output_root))
    assert restored.attempts[0].handoff.checks[0].exit_code == expected_exit
    assert restored.metrics()["actual_cost"] is None
    assert restored.metrics()["observed_request_attempts"] == 0
    # Configuration labels describe this component probe, not an actual pilot.
    config = PilotConfig(
        provider="fake",
        model="no_model_fixture_probe",
        tools_hash="1" * 64,
        fixtures_hash=fixture_hash,
        evaluator_hash="2" * 64,
        sandbox_hash="3" * 64,
        root_request_budget=1,
        root_token_budget=1,
    )
    trial = PilotTrial(
        trial_id="local_fixture",
        mode="single",
        fixture_id=fixture.fixture_id,
        fixture_hash=fixture_hash,
        config_hash=config.fingerprint(),
        outcome=expected,
        run=restored,
        root_attempt_id=attempt_id,
        reason="Actual fixed-fixture test; no model, broker, sandbox, or runtime.",
    )
    pending = PilotTrial(
        trial_id="pending_parent_child",
        mode="parent_child",
        fixture_id=fixture.fixture_id,
        fixture_hash=fixture_hash,
        config_hash=config.fingerprint(),
        outcome="not_run",
        reason="Parent-child runtime is unavailable.",
    )
    report = PilotReport(config=config, trials=(trial, pending))
    (output_root / "pilot.json").write_text(
        report.model_dump_json(indent=2), encoding="utf-8"
    )
    (output_root / "pilot.md").write_text(report.markdown(), encoding="utf-8")
    assert report.metrics()["single"]["completion_rate"] == (
        1 if expected_exit == 0 else 0
    )
    assert report.metrics()["parent_child"]["executed"] == 0
