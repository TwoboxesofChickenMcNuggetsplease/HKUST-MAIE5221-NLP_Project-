"""Partial workspace traces must retain attribution, failures and unknown usage."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from macp.telemetry.workspace import (
    MessageTrace,
    WorkerRequestIdentity,
    WorkerRequestTrace,
    WorkspaceAssignmentTrace,
    WorkspaceTrace,
    WorkspaceTurnTrace,
)


def identity(prefix):
    return f"{prefix}_{uuid4().hex}"


@pytest.fixture
def turn():
    request = WorkerRequestIdentity(
        run_id=identity("run"),
        task_id=identity("task"),
        attempt_id=identity("attempt"),
        session_id=identity("session"),
        agent_id=identity("agent"),
        request_id=identity("request"),
        generation=0,
        budget_reservation_id=identity("reservation"),
    )
    return WorkspaceTurnTrace(
        assignment=WorkspaceAssignmentTrace(
            workspace_id="workspace_demo",
            work_item_id="workitem_1",
            thread_id="thread_1",
            teammate_id="teammate_coder",
            claim_revision=1,
            input_revision=2,
        ),
        identity=request,
        parent_task_id=identity("task"),
        grant_id=identity("grant"),
        profile_id="coder_v1",
        profile_version="coder_v1",
        turn_index=0,
        context_version="workspace-context/1",
        context_sha256="a" * 64,
        messages=(
            MessageTrace(
                workspace_message_id="workspace_message_1",
                input_revision=1,
                message_id=identity("message"),
                message_sha256="b" * 64,
                included=True,
                truncated=False,
            ),
        ),
        observation_ids=(),
        decision_kind="call_tool",
        request_record=WorkerRequestTrace(
            identity=request,
            provider="fake",
            model="fixed-responses-v1",
            elapsed_ms=1.5,
            request_attempts=1,
            status="validated",
            schema_version="turn-decision/1",
            prompt_version="durable-turn/1",
            profile_id="coder_v1",
            profile_version="coder_v1",
        ),
    )


def test_trace_roundtrip_retains_workspace_and_unknown_usage(turn):
    trace = WorkspaceTrace(turns=(turn,))
    restored = WorkspaceTrace.model_validate_json(trace.model_dump_json())
    assert restored == trace
    assert restored.turns[0].assignment.input_revision == 2
    assert restored.turns[0].parent_task_id != turn.identity.task_id
    assert restored.metrics() == {
        "recorded_turns": 1,
        "failed_turns": 0,
        "observed_model_attempts": 1,
        "recorded_model_elapsed_ms": 1.5,
        "total_tokens": None,
        "actual_cost": None,
        "coverage": "partial_worker_evidence",
        "task_acceptance": "not_evaluated",
    }


@pytest.mark.parametrize("field", ["request_id", "task_id", "attempt_id", "session_id"])
def test_request_cannot_be_attributed_to_another_worker(turn, field):
    changed = turn.identity.model_copy(
        update={field: identity(field.removesuffix("_id"))}
    )
    with pytest.raises(ValidationError, match="must match"):
        turn.model_copy(update={"identity": changed})


@pytest.mark.parametrize("value", [-1.0, float("nan"), float("inf")])
def test_invalid_model_time_rejected(turn, value):
    with pytest.raises(ValidationError):
        turn.request_record.model_copy(update={"elapsed_ms": value})


@pytest.mark.parametrize(
    "field", ["prompt_tokens", "completion_tokens", "total_tokens", "cost"]
)
def test_unavailable_usage_cannot_gain_an_invented_zero(turn, field):
    with pytest.raises(ValidationError):
        turn.request_record.model_copy(update={field: 0})


def test_stale_result_retains_validated_request_and_host_failure(turn):
    stale = turn.model_copy(
        update={"decision_kind": None, "error_code": "turn_unauthorized"}
    )
    assert stale.request_record.status == "validated"
    assert WorkspaceTrace(turns=(stale,)).metrics()["failed_turns"] == 1


def test_pre_provider_worker_error_does_not_invent_a_request(turn):
    failed = turn.model_copy(
        update={
            "decision_kind": None,
            "error_code": "worker_error",
            "request_record": None,
        }
    )
    metrics = WorkspaceTrace(turns=(failed,)).metrics()
    assert metrics["observed_model_attempts"] == 0
    assert metrics["total_tokens"] is None
    assert metrics["coverage"] == "partial_worker_evidence"


def test_cancelled_request_retains_consumed_attempts(turn):
    cancelled = turn.model_copy(
        update={
            "decision_kind": None,
            "error_code": "cancelled",
            "request_record": turn.request_record.model_copy(
                update={
                    "status": "cancelled",
                    "error_code": "cancelled",
                    "request_attempts": 2,
                }
            ),
        }
    )
    assert WorkspaceTrace(turns=(cancelled,)).metrics()["observed_model_attempts"] == 2
    assert cancelled.request_record.identity.request_id == turn.identity.request_id


def test_duplicate_turns_or_request_ids_cannot_inflate_counts(turn):
    with pytest.raises(ValidationError, match="counted twice"):
        WorkspaceTrace(turns=(turn, turn))
    with pytest.raises(ValidationError, match="counted twice"):
        WorkspaceTrace(turns=(turn, turn.model_copy(update={"turn_index": 1})))


def test_same_attempt_cannot_move_between_work_items(turn):
    second_identity = turn.identity.model_copy(
        update={
            "request_id": identity("request"),
            "budget_reservation_id": identity("reservation"),
        }
    )
    second = turn.model_copy(
        update={
            "turn_index": 1,
            "identity": second_identity,
            "assignment": turn.assignment.model_copy(
                update={"work_item_id": "other_item"}
            ),
            "request_record": turn.request_record.model_copy(
                update={"identity": second_identity}
            ),
        }
    )
    with pytest.raises(ValidationError, match="execution binding"):
        WorkspaceTrace(turns=(turn, second))


def test_future_message_revision_and_duplicate_receipts_rejected(turn):
    with pytest.raises(ValidationError, match="future input"):
        turn.model_copy(
            update={
                "messages": (turn.messages[0].model_copy(update={"input_revision": 3}),)
            }
        )
    with pytest.raises(ValidationError, match="duplicate identities"):
        turn.model_copy(update={"messages": turn.messages * 2})


@pytest.mark.parametrize(
    "update",
    [
        {"request_record": None},
        {"decision_kind": None},
        {"error_code": "failed"},
        {"parent_task_id": "self"},
    ],
)
def test_inconsistent_turn_outcomes_are_rejected(turn, update):
    with pytest.raises(ValidationError):
        turn.model_copy(update=update)
