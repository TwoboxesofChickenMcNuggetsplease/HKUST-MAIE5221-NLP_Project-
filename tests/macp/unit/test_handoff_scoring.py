"""Exercise D's evaluator against A's strict evidence contracts."""

from uuid import uuid4

import pytest

from macp.contracts.domain import ArtifactRef, SnapshotRef
from macp.contracts.handoff import CheckEvidence, HandoffResult
from macp.evaluation.scoring import score_handoff
from macp.telemetry.records import export_observations


def identity(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


@pytest.fixture
def evidence():
    snapshot = SnapshotRef(snapshot_id=identity("snapshot"), content_hash="a" * 64, revision="v1")
    check = CheckEvidence(
        operation_id="operation_" + "b" * 64, ok=True, error_code=None,
        stdout="1 passed", stderr="", exit_code=0, timed_out=False,
        duration_ms=10, checked_snapshot=snapshot,
    )
    handoff = HandoffResult(
        handoff_id=identity("handoff"), run_id=identity("run"),
        task_id=identity("task"), attempt_id=identity("attempt"), generation=0,
        summary="Tests passed.", artifact_refs=(ArtifactRef(
            artifact_id=identity("artifact"), content_hash="c" * 64,
        ),), base_snapshot=snapshot, changed_files=("repair.py",), checks=(check,),
        unresolved_issues=(), worker_exit_reason="completed", proposed_next_action="Review.",
    )
    return snapshot, check, handoff


def test_verified_handoff_passes(evidence):
    snapshot, check, handoff = evidence
    assert score_handoff("repair", handoff, snapshot, lambda _: check, lambda *_: True).outcome == "accepted"


@pytest.mark.parametrize("case", ["timeout", "failure", "missing", "snapshot", "denied"])
def test_untrusted_or_failed_handoff_cannot_pass(evidence, case):
    snapshot, check, handoff = evidence
    if case == "timeout":
        check = check.model_copy(update={"ok": False, "timed_out": True})
        handoff = handoff.model_copy(update={"checks": (check,)})
    elif case == "failure":
        check = check.model_copy(update={"ok": False, "exit_code": 1})
        handoff = handoff.model_copy(update={"checks": (check,)})
    elif case == "snapshot":
        snapshot = snapshot.model_copy(update={"content_hash": "d" * 64})
    result = score_handoff(
        "repair", handoff, snapshot, lambda _: None if case == "missing" else check,
        lambda *_: case != "denied",
    )
    assert result.outcome != "accepted"


def test_tool_export_preserves_observation(evidence):
    _, check, _ = evidence
    exported = export_observations((check,), ())
    assert exported["tools"][0]["operation_id"] == check.operation_id
    assert exported["usage"] == []
