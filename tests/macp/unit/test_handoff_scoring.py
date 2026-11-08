"""Exercise D's evaluator against A's strict evidence contracts."""

import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest

from macp.contracts.domain import ArtifactRef, SnapshotRef
from macp.contracts.handoff import CheckEvidence, HandoffResult
from macp.evaluation.scoring import RepairEvidence, score_handoff, score_repair_evidence
from macp.storage.sqlite_store import SQLiteStore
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


def test_sqlite_read_failure_is_inconclusive(evidence, tmp_path: Path):
    snapshot, check, handoff = evidence
    store = SQLiteStore(tmp_path / "corrupted.sqlite")
    try:
        with sqlite3.connect(store.path) as connection:
            connection.execute("ALTER TABLE operations RENAME TO unavailable_operations")
        with pytest.raises(sqlite3.DatabaseError):
            store.get_operation(check.operation_id)
        result = score_handoff(
            "repair", handoff, snapshot, store.get_operation, lambda *_: True,
        )
        assert result.outcome == "inconclusive"
    finally:
        store.close()


def test_host_verification_database_failure_is_inconclusive(evidence):
    snapshot, check, handoff = evidence

    def verify(*_):
        raise sqlite3.DatabaseError("Host references are unavailable")

    result = score_handoff("repair", handoff, snapshot, lambda _: check, verify)
    assert result.outcome == "inconclusive"


@pytest.mark.parametrize("unknown", ["missing", "incomplete", "database_error"])
@pytest.mark.parametrize("reverse", [False, True])
def test_verified_failure_wins_over_unknown_checks(evidence, unknown, reverse):
    snapshot, check, handoff = evidence
    failed = check.model_copy(update={
        "operation_id": "operation_" + "e" * 64, "ok": False, "exit_code": 1,
    })
    pending = check.model_copy(update={"duration_ms": None}) if unknown == "incomplete" else check
    checks = (failed, pending) if reverse else (pending, failed)
    handoff = handoff.model_copy(update={"checks": checks})
    visited = []

    def resolve(operation_id):
        visited.append(operation_id)
        if operation_id == failed.operation_id:
            return failed
        if unknown == "database_error":
            raise sqlite3.DatabaseError("Unreadable operation record")
        return pending if unknown == "incomplete" else None

    result = score_handoff("repair", handoff, snapshot, resolve, lambda *_: True)
    assert result.outcome == "rejected"
    assert result.reason == "The trusted check failed or timed out."
    assert set(visited) == {check.operation_id, failed.operation_id}


@pytest.mark.parametrize("duration", [float("nan"), float("inf"), -float("inf"), -1.0, None, True])
def test_legacy_scoring_rejects_invalid_duration(duration):
    record = RepairEvidence("repair", 0, duration, "completed", True, ("a" * 64,))
    assert score_repair_evidence(record).outcome == "rejected"


@pytest.mark.parametrize("hashes", [(), ("",), ("abc",), ("g" * 64,), ("A" * 64,), ("a" * 64, "")])
def test_legacy_scoring_rejects_invalid_hashes(hashes):
    record = RepairEvidence("repair", 0, 0.0, "completed", True, hashes)
    assert score_repair_evidence(record).outcome == "rejected"


@pytest.mark.parametrize("duration", [0.0, 1.25])
def test_legacy_scoring_accepts_finite_duration_and_sha256(duration):
    record = RepairEvidence("repair", 0, duration, "completed", True, ("a" * 64,))
    assert score_repair_evidence(record).outcome == "accepted"
