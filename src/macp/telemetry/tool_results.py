"""Convert host-captured C tool results into A's strict observation contract."""

from collections.abc import Mapping

from macp.contracts.domain import OperationId
from macp.contracts.handoff import OperationObservation


def tool_result_to_observation(
    payload: Mapping[str, object],
    *,
    expected_operation_id: OperationId,
) -> OperationObservation:
    """Bind a broker result without filling missing evidence or granting authority.

    The host calls this on C's ToolResult.model_dump(), never on model output.
    Only the list-to-tuple artifact representation changes. Shared validation
    rejects malformed IDs, contradictory outcomes, extra fields, and coercions.
    Snapshot binding, durable storage, and current authority remain host duties.
    """
    values = dict(payload)
    if isinstance(values.get("artifact_ids"), list):
        values["artifact_ids"] = tuple(values["artifact_ids"])
    observation = OperationObservation.model_validate(values)
    if observation.operation_id != expected_operation_id:
        raise ValueError("Tool result belongs to a different host operation.")
    return observation
