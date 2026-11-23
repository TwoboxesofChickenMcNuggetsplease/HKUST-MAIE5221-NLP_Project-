"""Versioned collaboration records; none of these IDs are v1 principals.

Request DTOs deliberately have no sender/owner/run/grant fields. Authentication
and admission fill those fields on host records, never from discussion text.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from macp.contracts.domain import (
    AgentId,
    AttemptId,
    BudgetRequest,
    ContractModel,
    GrantId,
    NonNegativeInt,
    OperationId,
    ProfileId,
    ProjectId,
    RequestId,
    RunId,
    SessionId,
    Sha256,
    TaskId,
    UserId,
    UtcDateTime,
    VersionId,
)


def _key(prefix: str):
    return Annotated[
        str,
        StringConstraints(
            strict=True, max_length=128, pattern=rf"^{prefix}_[a-z0-9_.:-]+$"
        ),
    ]


WorkspaceId = _key("workspace")
TeamAgentId = _key("teammate")
WorkspaceChannelId = _key("wchannel")
ThreadId = _key("thread")
WorkspaceMessageId = _key("wmsg")
WorkItemId = _key("workitem")
AssignmentId = _key("assignment")
BindingId = _key("binding")
CommandId = _key("wcmd")
EventId = _key("wevent")
RequestKey = Annotated[
    str,
    StringConstraints(strict=True, min_length=1, max_length=128, pattern=r"^[\w.:-]+$"),
]
Text = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=12000)]
ShortText = Annotated[
    str, StringConstraints(strict=True, min_length=1, max_length=2048)
]
PositiveRevision = Annotated[int, Field(strict=True, ge=1)]


class WorkspaceRecord(ContractModel):
    schema_version: Literal["collab/1"] = "collab/1"


class Workspace(WorkspaceRecord):
    workspace_id: WorkspaceId
    project_id: ProjectId
    name: ShortText
    revision: PositiveRevision = 1


class Member(WorkspaceRecord):
    workspace_id: WorkspaceId
    user_id: UserId
    display_name: ShortText
    role: Literal["owner", "member"] = "member"
    enabled: bool = True
    revision: PositiveRevision = 1


class TeamAgent(WorkspaceRecord):
    workspace_id: WorkspaceId
    teammate_id: TeamAgentId
    name: ShortText
    role: Literal["coder", "reviewer"]
    profile_id: ProfileId
    profile_version: VersionId
    enabled: bool = True
    note_scope: Literal["workspace", "private"] = "workspace"


class Channel(WorkspaceRecord):
    workspace_id: WorkspaceId
    channel_id: WorkspaceChannelId
    name: ShortText


class Thread(WorkspaceRecord):
    workspace_id: WorkspaceId
    channel_id: WorkspaceChannelId
    thread_id: ThreadId
    title: ShortText
    revision: PositiveRevision = 1


class WorkspaceMessage(WorkspaceRecord):
    workspace_id: WorkspaceId
    thread_id: ThreadId
    message_id: WorkspaceMessageId
    sender_id: UserId
    sender_kind: Literal["human"] = "human"
    body: Text
    sequence: PositiveRevision
    created_at: UtcDateTime
    reply_to: WorkspaceMessageId | None = None
    mentions: tuple[TeamAgentId, ...] = ()


class WorkItem(WorkspaceRecord):
    workspace_id: WorkspaceId
    work_item_id: WorkItemId
    thread_id: ThreadId
    source_message_id: WorkspaceMessageId
    teammate_id: TeamAgentId
    objective: ShortText
    acceptance_criteria: tuple[ShortText, ...] = (
        "Provide captured checks for the requested repair.",
    )
    revision: PositiveRevision = 1
    input_revision: PositiveRevision = 1
    acknowledged_input_revision: NonNegativeInt = 0
    predecessor_id: WorkItemId | None = None
    claim_revision: NonNegativeInt = 0
    owner_id: UserId | None = None
    delivery_state: Literal["todo", "in_progress", "in_review", "done", "closed"] = (
        "todo"
    )
    stage: Literal["pending", "coder", "reviewer", "rework_coder", "rework_reviewer", "blocked", "complete"] = "pending"
    root_state: Literal["active", "paused", "cancelling", "succeeded", "failed", "cancelled"] | None = None
    delivery_accepted: bool = False
    cancel_requested: bool = False
    execution_outcome: str | None = None
    waiting_reason: str | None = None
    cleanup_status: Literal["not_required", "pending", "acknowledged", "blocked"] = (
        "not_required"
    )

    @model_validator(mode="after")
    def coherent_owner(self) -> WorkItem:
        if (self.owner_id is None) != (self.claim_revision == 0):
            raise ValueError(
                "A claim revision requires exactly one authenticated owner."
            )
        if self.delivery_state == "todo" and self.owner_id is not None:
            raise ValueError("A todo item cannot have an owner.")
        if self.delivery_state == "closed" and self.cleanup_status != "acknowledged":
            raise ValueError("Closing requires acknowledged cleanup.")
        if self.acknowledged_input_revision > self.input_revision:
            raise ValueError("A worker cannot acknowledge a future input.")
        if (self.delivery_state == "done") != self.delivery_accepted:
            raise ValueError("Done requires a separate authenticated delivery acceptance.")
        if self.predecessor_id == self.work_item_id:
            raise ValueError("A predecessor must be a distinct work item.")
        if not self.acceptance_criteria:
            raise ValueError("Acceptance criteria are required.")
        return self


class Assignment(WorkspaceRecord):
    assignment_id: AssignmentId
    workspace_id: WorkspaceId
    work_item_id: WorkItemId
    owner_id: UserId
    teammate_id: TeamAgentId
    claim_revision: PositiveRevision
    input_revision: PositiveRevision
    created_at: UtcDateTime
    stage: Literal["coder"] = "coder"


class WorkspaceCommand(WorkspaceRecord):
    command_id: CommandId
    workspace_id: WorkspaceId
    work_item_id: WorkItemId
    actor_id: UserId
    idempotency_key: RequestKey
    payload_hash: Sha256
    intake_key: RequestKey
    expected_revision: PositiveRevision
    claim_revision: PositiveRevision
    input_revision: PositiveRevision
    budget: BudgetRequest
    deadline_at: UtcDateTime
    created_at: UtcDateTime
    state: Literal["pending", "applied", "reconciled", "cancelled", "blocked"] = (
        "pending"
    )


class WorkspaceStartCommand(WorkspaceRecord):
    """One explicit claimant-authorized start; uncertain attempts cannot restart."""

    command_id: CommandId
    workspace_id: WorkspaceId
    work_item_id: WorkItemId
    actor_id: UserId
    idempotency_key: RequestKey
    payload_hash: Sha256
    expected_revision: PositiveRevision
    claim_revision: PositiveRevision
    input_revision: PositiveRevision
    created_at: UtcDateTime
    state: Literal["dispatched", "applied", "uncertain"] = "dispatched"
    model_requests: NonNegativeInt | None = None
    decision_kind: str | None = None
    error_code: str | None = None


class ExecutionBinding(WorkspaceRecord):
    binding_id: BindingId
    workspace_id: WorkspaceId
    work_item_id: WorkItemId
    command_id: CommandId
    stage: Literal["coder"] = "coder"
    teammate_id: TeamAgentId
    claim_revision: PositiveRevision
    input_revision: PositiveRevision
    intake_key: RequestKey
    run_id: RunId
    root_task_id: TaskId
    task_id: TaskId
    session_id: SessionId
    agent_id: AgentId
    grant_id: GrantId
    attempt_id: AttemptId


class ProjectionReceipt(WorkspaceRecord):
    binding_id: BindingId
    source_event_id: RequestKey
    projection_kind: RequestKey
    payload_hash: Sha256
    event_id: EventId


class WorkspaceEvent(WorkspaceRecord):
    event_id: EventId
    workspace_id: WorkspaceId
    thread_id: ThreadId
    work_item_id: WorkItemId | None = None
    sequence: PositiveRevision
    kind: RequestKey
    created_at: UtcDateTime
    payload: dict[str, object]


class PostMessage(WorkspaceRecord):
    thread_id: ThreadId
    body: Text
    idempotency_key: RequestKey
    reply_to: WorkspaceMessageId | None = None
    mentions: tuple[TeamAgentId, ...] = Field(default=(), max_length=8)


class SubmitWorkItem(WorkspaceRecord):
    source_message_id: WorkspaceMessageId
    predecessor_id: WorkItemId | None = None
    teammate_id: TeamAgentId = "teammate_coder"
    objective: ShortText
    acceptance_criteria: tuple[ShortText, ...] = Field(
        default=("Provide captured checks for the requested repair.",),
        min_length=1,
        max_length=16,
    )
    idempotency_key: RequestKey


class ClaimWorkItem(WorkspaceRecord):
    work_item_id: WorkItemId
    expected_revision: PositiveRevision
    idempotency_key: RequestKey
    budget: BudgetRequest = BudgetRequest(max_model_calls=6, max_tokens=8192)
    deadline_seconds: Annotated[int, Field(strict=True, ge=1, le=3600)] = 600

    @model_validator(mode="after")
    def bounded_budget(self) -> ClaimWorkItem:
        if self.budget.max_model_calls > 32 or self.budget.max_tokens > 131072:
            raise ValueError("Requested budget exceeds the local host policy.")
        return self


class CancelWorkItem(WorkspaceRecord):
    work_item_id: WorkItemId
    expected_revision: PositiveRevision
    idempotency_key: RequestKey
    reason: ShortText = "Cancelled by an authenticated workspace member."


class StartWorkItem(WorkspaceRecord):
    work_item_id: WorkItemId
    expected_revision: PositiveRevision
    idempotency_key: RequestKey


class ResumeByRun(WorkspaceRecord):
    """Wire alias only. The host resolves it to the canonical command before CAS."""

    run_id: RunId
    expected_revision: PositiveRevision
    idempotency_key: RequestKey


class ClarifyWorkItem(WorkspaceRecord):
    """New requirement in a thread, not a tool permission or a request to dispatch."""

    work_item_id: WorkItemId
    expected_revision: PositiveRevision
    idempotency_key: RequestKey
    # B's frozen turn contract never silently truncates a pending clarification.
    body: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=512)]


class InputAcknowledgement(WorkspaceRecord):
    work_item_id: WorkItemId
    run_id: RunId
    task_id: TaskId
    attempt_id: AttemptId
    request_id: RequestId
    after_revision: PositiveRevision
    input_revision: PositiveRevision
    message_hashes: tuple[Sha256, ...] = Field(max_length=128)
    projected_message_hashes: tuple[Sha256, ...] = Field(default=(), max_length=128)


class DeliveryTarget(WorkspaceRecord):
    """A trusted resolver's *readback*, never a client request type.

    The resolver checks v1 terminal success, current item/candidate identity,
    artifact access, completed Reviewer and actual separate passing checks.
    """

    work_item_id: WorkItemId
    run_id: RunId
    claim_revision: PositiveRevision
    input_revision: PositiveRevision
    candidate_sha256: Sha256
    snapshot_sha256: Sha256
    coder_check_operation_ids: tuple[OperationId, ...] = Field(min_length=1, max_length=8)
    root_check_operation_ids: tuple[OperationId, ...] = Field(min_length=1, max_length=8)
    reviewer_task_id: TaskId
    reviewer_attempt_id: AttemptId
    review_request_id: RequestId

    @model_validator(mode="after")
    def separate_checks(self) -> DeliveryTarget:
        checks = self.coder_check_operation_ids + self.root_check_operation_ids
        if len(checks) != len(set(checks)):
            raise ValueError("Coding and independent final checks require distinct operations.")
        return self


class ReviewDelivery(WorkspaceRecord):
    work_item_id: WorkItemId
    expected_revision: PositiveRevision
    input_revision: PositiveRevision
    input_sha256: Sha256 | None = None
    candidate_sha256: Sha256
    snapshot_sha256: Sha256
    check_operation_ids: tuple[OperationId, ...] = Field(min_length=2, max_length=16)
    decision: Literal["accept", "reject"]
    idempotency_key: RequestKey

    @model_validator(mode="after")
    def unique_checks(self) -> ReviewDelivery:
        if len(self.check_operation_ids) != len(set(self.check_operation_ids)):
            raise ValueError("A delivery review cannot repeat a check reference.")
        return self


class DeliveryReview(WorkspaceRecord):
    review_id: _key("deliveryreview")
    actor_id: UserId
    item_revision: PositiveRevision
    input_sha256: Sha256
    decision: Literal["accept", "reject"]
    created_at: UtcDateTime
    target: DeliveryTarget


class WorkspaceSetup(WorkspaceRecord):
    workspace: Workspace
    channel: Channel
    thread: Thread
    members: tuple[Member, ...]
    tokens: dict[str, str] = Field(default_factory=dict, repr=False)


def utc_now() -> datetime:
    return datetime.now(UTC)
