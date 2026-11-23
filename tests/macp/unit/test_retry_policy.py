"""Safe failure mapping does not add hidden requests or repair authority fields."""

import pytest

from macp.adapters.provider_usage import ModelRequestRecord
from macp.agents.retry_policy import RetryPlan, plan_retry
from macp.workspace.coder_demo import demo_id, request_identity


@pytest.fixture
def invalid_record(workspace_demo) -> ModelRequestRecord:
    binding = workspace_demo.binding
    return ModelRequestRecord(
        identity=request_identity(binding, 0),
        provider="fake",
        model="fixed-responses-v1",
        elapsed_ms=2,
        status="invalid_decision",
        schema_version="turn-decision/1",
        prompt_version="durable-turn/1",
        profile_id=binding.teammate.profile_id,
        profile_version=binding.teammate.profile_version,
        error_code="invalid_decision",
    )


def test_correction_is_separate_and_bound_to_the_original_execution(
    workspace_demo, invalid_record
):
    plan = plan_retry(invalid_record, error_code="invalid_decision", turn_index=0)
    assert plan is not None and plan.kind == "decision_correction"
    assert RetryPlan.model_validate_json(plan.model_dump_json()) == plan
    identity = request_identity(workspace_demo.binding, 1)
    assert plan.matches(identity, 1)
    for changes in (
        {"request_id": invalid_record.identity.request_id},
        {"budget_reservation_id": invalid_record.identity.budget_reservation_id},
        {"attempt_id": demo_id("attempt", 999)},
        {"session_id": demo_id("session", 999)},
        {"generation": 1},
    ):
        assert not plan.matches(identity.model_copy(update=changes), 1)
    assert not plan.matches(identity, 2)
    assert (
        plan_retry(
            invalid_record,
            error_code="invalid_decision",
            turn_index=1,
            prior_retry=plan,
        )
        is None
    )


@pytest.mark.parametrize(
    ("status", "record_error", "turn_error", "count"),
    [
        ("invalid_decision", "decision_unauthorized", "decision_unauthorized", 1),
        ("invalid_decision", "operation_not_allowed", "operation_not_allowed", 1),
        ("invalid_decision", "invalid_decision", "invalid_decision", 0),
        ("invalid_decision", "invalid_decision", "invalid_decision", 2),
        ("invalid_decision", "invalid_decision", "stale_thread_inputs", 1),
        ("cancelled", "cancelled", "model_timeout", 1),
        ("cancelled", "cancelled", "cancelled", 1),
        ("validated", None, "turn_unauthorized", 1),
    ],
)
def test_failures_without_admissible_followup_do_not_retry(
    invalid_record,
    status,
    record_error,
    turn_error,
    count,
):
    record = invalid_record.model_copy(
        update={"status": status, "error_code": record_error, "request_attempts": count}
    )
    assert (
        plan_retry(
            record,
            error_code=turn_error,
            turn_index=0,
            transport_confirmed_transient=True,
        )
        is None
    )


def test_opaque_provider_errors_need_host_classification(invalid_record):
    failed = invalid_record.model_copy(
        update={"status": "provider_error", "error_code": "provider_error"}
    )
    assert plan_retry(failed, error_code=failed.error_code, turn_index=0) is None
    retry = plan_retry(
        failed,
        error_code=failed.error_code,
        turn_index=0,
        transport_confirmed_transient=True,
    )
    assert retry is not None and retry.kind == "transport_retry"
    assert (
        plan_retry(
            failed,
            error_code=failed.error_code,
            turn_index=1,
            transport_confirmed_transient=True,
            prior_retry=retry,
        )
        is None
    )
    assert plan_retry(None, error_code="invalid_decision", turn_index=0) is None
