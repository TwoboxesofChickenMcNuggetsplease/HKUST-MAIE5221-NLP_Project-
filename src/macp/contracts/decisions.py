"""Proposed decision contract v0.1 for the Week 1 adapter integration.

This single schema is shared with the host, not duplicated in the adapter.
Member A must review it before the team records a frozen contract version.
Host identity, grants, operation IDs and acceptance are never model outputs.
"""

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    TypeAdapter,
)

SCHEMA_VERSION = "turn-decision/0.1-draft"
Identifier = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
]
Text = Annotated[str, StringConstraints(min_length=1, max_length=8000, pattern=r"\S")]


class StrictContract(BaseModel):
    """Forbid coercion and undocumented fields, including upstream class names."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class CallToolArgs(StrictContract):
    tool_name: Annotated[
        str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,95}$")
    ]
    arguments: dict[str, JsonValue]


class CallToolDecision(StrictContract):
    kind: Literal["call_tool"]
    args: CallToolArgs


class SendMessageArgs(StrictContract):
    recipient_id: Identifier
    body: Text
    artifact_ids: list[Identifier]


class SendMessageDecision(StrictContract):
    kind: Literal["send_message"]
    args: SendMessageArgs


class ReportResultArgs(StrictContract):
    summary: Text
    artifact_ids: list[Identifier]
    claimed_outcome: Literal["succeeded", "failed", "partial"]


class ReportResultDecision(StrictContract):
    kind: Literal["report_result"]
    args: ReportResultArgs


class ChildBudget(StrictContract):
    max_model_calls: Annotated[int, Field(gt=0)]
    max_tokens: Annotated[int, Field(gt=0)]


class SpawnSubagentArgs(StrictContract):
    profile_id: Identifier
    objective: Text
    acceptance_criteria: Annotated[list[Text], Field(min_length=1, max_length=32)]
    input_artifact_ids: list[Identifier]
    requested_capabilities: list[Annotated[str, Field(min_length=1, max_length=96)]]
    budget: ChildBudget
    deadline_seconds: Annotated[int, Field(gt=0)]
    depends_on: list[Identifier]


class SpawnSubagentDecision(StrictContract):
    kind: Literal["spawn_subagent"]
    args: SpawnSubagentArgs


class WaitForArgs(StrictContract):
    task_ids: Annotated[list[Identifier], Field(min_length=1, max_length=32)]
    mode: Literal["all", "any"]
    deadline_seconds: Annotated[int, Field(gt=0)]


class WaitForDecision(StrictContract):
    kind: Literal["wait_for"]
    args: WaitForArgs


TurnDecision = Annotated[
    CallToolDecision | SendMessageDecision | ReportResultDecision
    | SpawnSubagentDecision | WaitForDecision,
    Field(discriminator="kind"),
]
TURN_DECISION_ADAPTER: TypeAdapter[TurnDecision] = TypeAdapter(TurnDecision)
