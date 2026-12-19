"""Bound model failures to one explicitly admitted, separately counted follow-up."""

from typing import Literal

from macp.adapters.provider_usage import ModelRequestRecord, RequestIdentity
from macp.contracts.domain import ContractModel, NonNegativeInt


class RetryPlan(ContractModel):
    """Persistence input for the host, not authority to dispatch a model request."""

    kind: Literal["decision_correction", "transport_retry"]
    failed_request: RequestIdentity
    failed_turn_index: NonNegativeInt

    def matches(self, identity: RequestIdentity, turn_index: int) -> bool:
        failed = self.failed_request
        return (
            turn_index == self.failed_turn_index + 1
            and identity.request_id != failed.request_id
            and identity.budget_reservation_id != failed.budget_reservation_id
            and identity.model_copy(
                update={
                    "request_id": failed.request_id,
                    "budget_reservation_id": failed.budget_reservation_id,
                }
            )
            == failed
        )


def plan_retry(
    record: ModelRequestRecord | None,
    *,
    error_code: str | None,
    turn_index: int,
    prior_retry: RetryPlan | None = None,
    transport_confirmed_transient: bool = False,
) -> RetryPlan | None:
    """Use captured failure data, never model text, to propose one follow-up.

    Opaque provider failures are not assumed transient. The host may explicitly
    classify a transport failure using its own telemetry before admitting a retry.
    Cancellation, authority failures, unsupported operations, and failure of a
    follow-up do not qualify for another request.
    """
    if (
        prior_retry is not None
        or record is None
        or record.request_attempts != 1
        or error_code != record.error_code
    ):
        return None
    result = (record.status, error_code)
    if result == ("invalid_decision", "invalid_decision"):
        kind = "decision_correction"
    elif (
        result == ("provider_error", "provider_error")
        and transport_confirmed_transient is True
    ):
        kind = "transport_retry"
    else:
        return None
    return RetryPlan(
        kind=kind, failed_request=record.identity, failed_turn_index=turn_index
    )
