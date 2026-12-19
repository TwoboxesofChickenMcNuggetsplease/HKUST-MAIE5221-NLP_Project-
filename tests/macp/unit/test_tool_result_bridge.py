"""Strict C-to-A result conversion without a dependency on C's branch."""

from uuid import uuid4

import pytest

from macp.telemetry.tool_results import tool_result_to_observation


@pytest.fixture
def payload():
    return {
        "operation_id": "operation_" + "a" * 64,
        "ok": True,
        "error_code": None,
        "stdout": "Observed output",
        "stderr": "",
        "exit_code": 0,
        "timed_out": False,
        "duration_ms": 4,
        "artifact_ids": [f"artifact_{uuid4().hex}"],
        "safe_summary": "Observed completion.",
    }


def test_conversion_preserves_and_detaches_host_evidence(payload):
    observation = tool_result_to_observation(
        payload, expected_operation_id=payload["operation_id"]
    )
    assert observation.model_dump(mode="json") == {"schema_version": 1, **payload}
    payload["artifact_ids"].clear()
    assert len(observation.artifact_ids) == 1


def test_denial_does_not_invent_a_process_exit(payload):
    payload.update(
        ok=False,
        error_code="UNAUTHORIZED",
        stdout=None,
        stderr=None,
        exit_code=None,
        artifact_ids=[],
    )
    observation = tool_result_to_observation(
        payload, expected_operation_id=payload["operation_id"]
    )
    assert observation.exit_code is None
    assert observation.stdout is None
    assert observation.error_code == "UNAUTHORIZED"


@pytest.mark.parametrize(
    "change",
    [
        {"operation_id": "invalid"},
        {"artifact_ids": ["invalid"]},
        {"ok": "true"},
        {"duration_ms": -1},
        {"exit_code": 1},
        {"timed_out": True},
        {"error_code": "HANDLER_ERROR"},
        {"unexpected": "field"},
    ],
)
def test_invalid_result_cannot_be_normalized_into_success(payload, change):
    expected = payload["operation_id"]
    payload.update(change)
    with pytest.raises(ValueError):
        tool_result_to_observation(payload, expected_operation_id=expected)


def test_another_operation_cannot_supply_evidence(payload):
    with pytest.raises(ValueError, match="different host operation"):
        tool_result_to_observation(
            payload, expected_operation_id="operation_" + "b" * 64
        )


def test_missing_measurement_is_not_replaced_with_zero(payload):
    payload.pop("duration_ms")
    with pytest.raises(ValueError):
        tool_result_to_observation(
            payload, expected_operation_id=payload["operation_id"]
        )
