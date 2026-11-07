"""Host-bound request identity and honest model-attempt evidence for Member D."""

from typing import Annotated, Literal

from pydantic import Field

from macp.contracts.decisions import Identifier, StrictContract


class RequestIdentity(StrictContract):
    """Assigned by the host; never reconstructed from a model decision."""

    run_id: Identifier
    task_id: Identifier
    attempt_id: Identifier
    session_id: Identifier
    agent_id: Identifier
    request_id: Identifier
    generation: Annotated[int, Field(ge=0)]
    budget_reservation_id: Identifier


class ModelRequestRecord(StrictContract):
    """A validated decision is not a trusted task-success verdict."""

    identity: RequestIdentity
    provider: str
    model: str
    elapsed_ms: Annotated[float, Field(ge=0)]
    request_attempts: Annotated[int, Field(ge=0)] = 1
    status: Literal["validated", "invalid_decision", "provider_error", "cancelled"]
    schema_version: str
    prompt_version: str
    profile_id: str
    profile_version: str
    error_code: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cost: float | None = None
    usage_source: Literal["unavailable"] = "unavailable"


class TurnFailure(Exception):
    """A bounded error the host can persist before deciding whether to retry."""

    def __init__(self, code: str, issues: tuple[str, ...] = ()) -> None:
        self.code = code
        self.issues = issues
        self.record: ModelRequestRecord | None = None
        super().__init__(code + (": " + "; ".join(issues) if issues else ""))


class DecisionValidationError(TurnFailure):
    """No decision can be dispatched after this error; no automatic repair occurs."""
