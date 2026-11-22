"""Verify attribution, honest unknown usage, and failure-preserving exports."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from macp.contracts.domain import Usage
from macp.telemetry.summary import (
    AttemptSummary,
    RunSummary,
    export_run,
    load_run_export,
)


def identity(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


@pytest.fixture
def summary():
    attempt = AttemptSummary(
        task_id=identity("task"),
        attempt_id=identity("attempt"),
        agent_id=identity("agent"),
        generation=0,
        worker_exit_reason="failed",
        schema_valid=True,
        acceptance="rejected",
        elapsed_seconds=0.5,
        failures=("tool_failed",),
    )
    return RunSummary(
        run_id=identity("run"),
        fixture_id="inclusive-sum",
        fixture_hash="a" * 64,
        evidence_mode="deterministic",
        elapsed_seconds=1.0,
        attempts=(attempt,),
    )


def usage_for(summary):
    attempt = summary.attempts[0]
    return Usage(
        usage_id=identity("usage"),
        run_id=summary.run_id,
        task_id=attempt.task_id,
        attempt_id=attempt.attempt_id,
        session_id=identity("session"),
        agent_id=attempt.agent_id,
        generation=0,
        request_id=identity("request"),
        request_attempt_index=0,
        reservation_id=identity("reservation"),
        provider="fake",
        model="offline",
        started_at=datetime.now(UTC),
    )


def test_failed_attempt_export_retains_evidence(summary, tmp_path: Path):
    directory = export_run(summary, tmp_path)
    payload = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
    assert payload["summary"]["attempts"][0]["failures"] == ["tool_failed"]
    assert payload["metrics"]["accepted_attempt_rate"] == 0
    assert payload["metrics"]["total_tokens"] is None
    assert payload["metrics"]["actual_cost"] is None
    assert summary.attempts[0].attempt_id in (directory / "handoff.md").read_text(
        encoding="utf-8"
    )
    with pytest.raises(FileExistsError):
        export_run(summary, tmp_path)


def test_unknown_usage_is_not_zero(summary):
    record = summary.model_copy(
        update={"usage": (usage_for(summary),), "usage_complete": True}
    )
    assert record.metrics()["observed_request_attempts"] == 1
    assert record.metrics()["total_tokens"] is None
    assert record.metrics()["actual_cost"] is None


@pytest.mark.parametrize("case", ["run", "attempt", "duplicate", "mode"])
def test_invalid_usage_attribution_fails(summary, case):
    usage = usage_for(summary)
    if case == "run":
        usage = usage.model_copy(update={"run_id": identity("run")})
    elif case == "attempt":
        usage = usage.model_copy(update={"attempt_id": identity("attempt")})
    updates = {"usage": (usage, usage) if case == "duplicate" else (usage,)}
    if case == "mode":
        updates["evidence_mode"] = "live"
    with pytest.raises(ValidationError):
        summary.model_copy(update=updates)


def test_failed_child_counts_in_denominator(summary):
    second = summary.attempts[0].model_copy(
        update={
            "attempt_id": identity("attempt"),
            "task_id": identity("task"),
            "parent_task_id": summary.attempts[0].task_id,
            "worker_exit_reason": "completed",
            "acceptance": "inconclusive",
        }
    )
    record = summary.model_copy(update={"attempts": (*summary.attempts, second)})
    assert record.metrics()["attempt_count"] == 2
    assert record.metrics()["accepted_attempt_rate"] == 0


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1.0])
def test_invalid_run_timing_fails(summary, value):
    with pytest.raises(ValidationError):
        summary.model_copy(update={"elapsed_seconds": value})


def test_partial_request_coverage_never_reports_complete_totals(summary):
    usage = usage_for(summary).model_copy(
        update={
            "usage_source": "fake",
            "total_tokens": 12,
            "actual_cost": Decimal("0.25"),
            "currency": "USD",
        }
    )
    record = summary.model_copy(update={"usage": (usage,)})
    assert record.metrics()["total_tokens"] is None
    assert record.metrics()["actual_cost"] is None
    complete = record.model_copy(update={"usage_complete": True})
    assert complete.metrics()["total_tokens"] == 12
    assert complete.metrics()["actual_cost"] == "0.25"


def test_mixed_currency_cost_is_unknown_but_tokens_are_measured(summary):
    first = usage_for(summary).model_copy(
        update={
            "usage_source": "fake",
            "total_tokens": 12,
            "actual_cost": Decimal("0.25"),
            "currency": "USD",
        }
    )
    second = first.model_copy(
        update={
            "usage_id": identity("usage"),
            "request_id": identity("request"),
            "currency": "HKD",
        }
    )
    record = summary.model_copy(
        update={"usage": (first, second), "usage_complete": True}
    )
    assert record.metrics()["total_tokens"] == 24
    assert record.metrics()["actual_cost"] is None
    assert record.metrics()["currency"] is None


def test_unknown_contributor_invalidates_token_total(summary):
    known = usage_for(summary).model_copy(
        update={"usage_source": "fake", "total_tokens": 12}
    )
    missing = usage_for(summary)
    record = summary.model_copy(
        update={"usage": (known, missing), "usage_complete": True}
    )
    assert record.metrics()["total_tokens"] is None


def test_claimed_completion_without_handoff_cannot_be_accepted(summary):
    with pytest.raises(ValidationError):
        summary.attempts[0].model_copy(
            update={
                "worker_exit_reason": "completed",
                "acceptance": "accepted",
            }
        )


@pytest.mark.parametrize("filename", ["summary.json", "handoff.md", "complete.json"])
def test_corrupt_export_is_rejected(summary, tmp_path, filename):
    directory = export_run(summary, tmp_path)
    (directory / filename).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        load_run_export(directory)


def test_export_write_failure_leaves_no_complete_bundle(summary, tmp_path, monkeypatch):
    original = Path.open

    def fail_handoff(path, *args, **kwargs):
        if path.name == "handoff.md":
            raise OSError("Simulated disk failure")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_handoff)
    with pytest.raises(OSError, match="Simulated disk failure"):
        export_run(summary, tmp_path)
    assert not (tmp_path / summary.run_id / "complete.json").exists()
    with pytest.raises(ValueError):
        load_run_export(tmp_path / summary.run_id)


def test_export_roundtrip(summary, tmp_path):
    assert load_run_export(export_run(summary, tmp_path)) == summary


@pytest.mark.parametrize(
    "marker", [None, 1, True, {"schema_version": 1, "run_id": "run", "sha256": None}]
)
def test_malformed_completion_marker_is_rejected(summary, tmp_path, marker):
    directory = export_run(summary, tmp_path)
    (directory / "complete.json").write_text(json.dumps(marker), encoding="utf-8")
    with pytest.raises(ValueError):
        load_run_export(directory)


def test_missing_parent_is_rejected(summary):
    child = summary.attempts[0].model_copy(update={"parent_task_id": identity("task")})
    with pytest.raises(ValidationError):
        summary.model_copy(update={"attempts": (child,)})


def test_task_parent_cannot_change_between_retries(summary):
    other = summary.attempts[0].model_copy(
        update={
            "attempt_id": identity("attempt"),
            "parent_task_id": identity("task"),
        }
    )
    with pytest.raises(ValidationError):
        summary.model_copy(update={"attempts": (*summary.attempts, other)})
