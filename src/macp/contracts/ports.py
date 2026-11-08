"""Typed host interfaces for atomic storage, isolated execution, and providers.

These contracts perform no storage, network, process, or credential operations.
Records supplied to these ports are host-owned. Models supply proposals through
the decision parser; validating a host record does not authenticate its source.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import SerializeAsAny, field_validator, model_validator

from macp.contracts.decisions import validate_immutable_tool_arguments
from macp.contracts.domain import (
    AgentSession,
    Artifact,
    ArtifactId,
    Attempt,
    AttemptId,
    BoundedText,
    BudgetReservation,
    CapabilityName,
    ChannelCursor,
    DispatchId,
    EventId,
    EvidenceRef,
    Grant,
    GrantId,
    HandoffId,
    HostId,
    HostRecord,
    JobId,
    MessageId,
    ModelProposal,
    NonEmptyText,
    NonNegativeInt,
    OperationId,
    PositiveInt,
    PrincipalId,
    ProjectId,
    RequestId,
    ReservationId,
    Run,
    RunId,
    SessionId,
    Sha256,
    SnapshotRef,
    Task,
    TaskId,
    Usage,
    UtcDateTime,
    VersionId,
    derive_operation_id,
)
from macp.contracts.handoff import HandoffResult, OperationObservation
from macp.contracts.messages import Message

if TYPE_CHECKING:
    from macp.contracts.decisions import TurnDecision


class ExecutionFence(HostRecord):
    """Host execution identity checked against current durable task state."""

    task_id: TaskId
    attempt_id: AttemptId
    generation: NonNegativeInt


class OperationIdentity(HostRecord):
    """Stable host command identity plus its separately verified fingerprint."""

    operation_id: OperationId
    attempt_id: AttemptId
    turn_index: NonNegativeInt
    command_index: NonNegativeInt
    arguments_hash: Sha256

    @model_validator(mode="after")
    def check_derived_identity(self) -> OperationIdentity:
        expected = derive_operation_id(
            self.attempt_id, self.turn_index, self.command_index
        )
        if self.operation_id != expected:
            raise ValueError("Operation identity must match its persisted turn command.")
        return self


class IntakeReceipt(HostRecord):
    """A host intake mapping scoped to an authenticated project and principal."""

    project_id: ProjectId
    owner_id: PrincipalId
    client_request_id: NonEmptyText
    request_hash: Sha256
    run_id: RunId
    root_task_id: TaskId


class DomainEvent(HostRecord):
    """Append-only host event referencing durable observations and state."""

    event_id: EventId
    run_id: RunId
    task_id: TaskId
    attempt_id: AttemptId | None
    generation: NonNegativeInt | None
    aggregate_revision: NonNegativeInt
    sequence: PositiveInt
    event_type: VersionId
    created_at: UtcDateTime
    evidence_refs: tuple[EvidenceRef, ...] = ()
    safe_summary: BoundedText = ""

    @model_validator(mode="after")
    def check_attempt_reference(self) -> DomainEvent:
        if (self.attempt_id is None) != (self.generation is None):
            raise ValueError("Event attempt identity and generation are paired.")
        if len(self.evidence_refs) != len(set(self.evidence_refs)):
            raise ValueError("Event evidence references cannot contain duplicates.")
        return self


class ExecutionRequest(HostRecord):
    """A committed, host-authorized invocation for one isolated tool operation.

    arguments must be an already validated registered ModelProposal subclass.
    Persistence adapters must reconstruct it using the exact registry schema;
    deserializing an arbitrary object into a generic mapping is not supported.
    The broker rechecks current grants, resources, generation, snapshot ownership,
    isolation controls, and deadline immediately before dispatch.
    """

    identity: OperationIdentity
    fence: ExecutionFence
    run_id: RunId
    session_id: SessionId
    grant_id: GrantId
    tool_name: CapabilityName
    arguments: SerializeAsAny[ModelProposal]
    snapshot: SnapshotRef
    deadline_at: UtcDateTime
    timeout_seconds: PositiveInt
    max_output_bytes: PositiveInt
    max_workspace_bytes: PositiveInt

    @field_validator("arguments", mode="plain")
    @classmethod
    def validate_concrete_arguments(cls, value: object) -> ModelProposal:
        if not isinstance(value, ModelProposal) or type(value) is ModelProposal:
            raise ValueError("Execution requires an instance of registered typed arguments.")
        argument_model = type(value)
        config = argument_model.model_config
        if (
            config.get("strict") is not True
            or config.get("extra") != "forbid"
            or config.get("frozen") is not True
        ):
            raise ValueError("Tool argument schemas must be strict, frozen, and closed.")
        arguments = argument_model.model_validate(value.model_dump(mode="python"))
        validate_immutable_tool_arguments(arguments)
        return arguments

    @model_validator(mode="after")
    def check_invocation_identity(self) -> ExecutionRequest:
        if self.identity.attempt_id != self.fence.attempt_id:
            raise ValueError("Operation and execution fence must name the same attempt.")
        canonical = json.dumps(
            {
                "tool_name": self.tool_name,
                "arguments": self.arguments.model_dump(mode="json"),
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")
        if hashlib.sha256(canonical).hexdigest() != self.identity.arguments_hash:
            raise ValueError("The operation fingerprint must match its tool arguments.")
        return self


class JobObservation(HostRecord):
    """Observed execution state, including uncertainty and termination evidence."""

    job_id: JobId
    operation_id: OperationId
    fence: ExecutionFence
    state: Literal["pending", "running", "ended", "unknown"]
    termination_confirmed: bool
    observed_at: UtcDateTime
    result: OperationObservation | None

    @model_validator(mode="after")
    def check_job_observation(self) -> JobObservation:
        if self.result is not None and self.result.operation_id != self.operation_id:
            raise ValueError("A job result must belong to the observed operation.")
        if self.state != "ended" and self.termination_confirmed:
            raise ValueError("Only ended work can have confirmed termination.")
        if self.state != "ended" and self.result is not None:
            raise ValueError("Only ended work can carry a terminal result.")
        if self.state == "ended" and not self.termination_confirmed:
            raise ValueError("Ended work requires observed termination.")
        return self


class OperationReceipt(HostRecord):
    """Host operation state for deduplication and explicit reconciliation."""

    identity: OperationIdentity
    fence: ExecutionFence
    state: Literal["pending", "running", "completed", "failed", "cancelled", "uncertain"]
    job_id: JobId | None
    result: OperationObservation | None

    @model_validator(mode="after")
    def check_receipt_identity(self) -> OperationReceipt:
        if self.identity.attempt_id != self.fence.attempt_id:
            raise ValueError("An operation receipt must use one originating attempt.")
        if self.result is not None and (
            self.result.operation_id != self.identity.operation_id
        ):
            raise ValueError("An operation receipt cannot contain another result.")
        if self.state == "completed" and self.result is None:
            raise ValueError("A completed operation requires a durable result.")
        return self


class OutboxItem(HostRecord):
    """A persisted effect whose delivery lease is independent of its identity."""

    dispatch_id: DispatchId
    event_id: EventId
    operation_id: OperationId
    originating_attempt_id: AttemptId
    generation: NonNegativeInt
    destination_id: PrincipalId
    kind: Literal["execute", "deliver_message", "deliver_handoff"]
    payload: ExecutionRequest | Message | HandoffResult
    state: Literal["pending", "claimed", "delivered", "withdrawn"] = "pending"
    claim_owner: HostId | None = None
    claim_expires_at: UtcDateTime | None = None
    claim_revision: NonNegativeInt = 0
    delivery_attempts: NonNegativeInt = 0

    @model_validator(mode="after")
    def check_payload_and_claim(self) -> OutboxItem:
        expected = {
            "execute": ExecutionRequest,
            "deliver_message": Message,
            "deliver_handoff": HandoffResult,
        }[self.kind]
        if not isinstance(self.payload, expected):
            raise ValueError("Outbox kind must match its typed payload.")  # noqa: TRY004 - Pydantic must wrap validation errors.
        if (self.claim_owner is None) != (self.claim_expires_at is None):
            raise ValueError("Outbox claim owner and expiry must be present together.")
        if self.state == "claimed" and self.claim_owner is None:
            raise ValueError("A claimed outbox item requires a delivery lease.")
        if isinstance(self.payload, ExecutionRequest) and (
            self.payload.identity.operation_id != self.operation_id
            or self.payload.fence.attempt_id != self.originating_attempt_id
            or self.payload.fence.generation != self.generation
        ):
            raise ValueError("Execution delivery must retain its originating identity.")
        if isinstance(self.payload, HandoffResult) and (
            self.payload.attempt_id != self.originating_attempt_id
            or self.payload.generation != self.generation
        ):
            raise ValueError("Handoff delivery must retain its originating identity.")
        return self


class DeliveryClaim(HostRecord):
    """A conditional claim revision prevents acknowledgement by an old owner."""

    dispatch_id: DispatchId
    owner_id: HostId
    claim_revision: PositiveInt
    expires_at: UtcDateTime


class ConsumptionReceipt(HostRecord):
    """The immutable consumer/message pair is the mailbox idempotency key."""

    consumer_id: PrincipalId
    message_id: MessageId
    consumed_at: UtcDateTime


class CommitReceipt(HostRecord):
    """Durable command outcome, not proof that an external effect ran once."""

    operation_id: OperationId
    task_id: TaskId
    revision: NonNegativeInt
    event_ids: tuple[EventId, ...]
    dispatch_ids: tuple[DispatchId, ...]


class ProviderRequest(HostRecord):
    """One host-budgeted transport attempt with an approved configuration reference.

    URLs and credentials are absent deliberately: only the host adapter resolves
    provider_config_version, and fake identifies an explicit offline fixture.
    A correction receives a new persisted turn/request; transport retries retain
    request_id with a new request_attempt_index and separately recorded usage.
    """

    request_id: RequestId
    request_attempt_index: NonNegativeInt
    run_id: RunId
    session_id: SessionId
    fence: ExecutionFence
    reservation_id: ReservationId
    provider: Literal["deepseek", "hkgai", "fake"]
    provider_config_version: VersionId
    model: NonEmptyText
    prompt: BoundedText
    max_output_tokens: PositiveInt
    deadline_at: UtcDateTime


class ProviderResponse(HostRecord):
    """Untrusted model text accompanied by separately observed host/provider usage."""

    kind: Literal["response"] = "response"
    request_id: RequestId
    request_attempt_index: NonNegativeInt
    output_text: BoundedText
    usage: Usage

    @model_validator(mode="after")
    def check_request_attribution(self) -> ProviderResponse:
        if (
            self.usage.request_id != self.request_id
            or self.usage.request_attempt_index != self.request_attempt_index
        ):
            raise ValueError("Provider usage must name the same request attempt.")
        return self


class ProviderFailure(HostRecord):
    """A failed request attempt still carries measured timing and nullable usage."""

    kind: Literal["failure"] = "failure"
    request_id: RequestId
    request_attempt_index: NonNegativeInt
    error_code: VersionId
    retryable: bool
    safe_summary: BoundedText
    usage: Usage

    @model_validator(mode="after")
    def check_request_attribution(self) -> ProviderFailure:
        if (
            self.usage.request_id != self.request_id
            or self.usage.request_attempt_index != self.request_attempt_index
        ):
            raise ValueError("Failed-request usage must retain request attribution.")
        if self.usage.error_code != self.error_code:
            raise ValueError("Failure and usage must retain the same error code.")
        return self


class StorageTransaction(Protocol):
    """One serialized host unit of work; all staged writes commit or roll back.

    No method may await a model, tool, or network operation. Implementations check
    foreign keys, immutable task bindings, legal transitions, current grants,
    current-generation fencing, and revision compare-and-swap before commit.
    The engine stages the task transition, event, budget, mailbox, and required
    outbox intents together; releasing a wakeup before commit is forbidden.
    """

    def get_run(self, run_id: RunId) -> Run | None: ...

    def get_task(self, task_id: TaskId) -> Task | None: ...

    def get_attempt(self, attempt_id: AttemptId) -> Attempt | None: ...

    def get_session(self, session_id: SessionId) -> AgentSession | None: ...

    def get_grant(self, grant_id: GrantId) -> Grant | None: ...

    def get_artifact(self, artifact_id: ArtifactId) -> Artifact | None: ...

    def get_handoff(self, handoff_id: HandoffId) -> HandoffResult | None: ...

    def get_reservation(
        self, reservation_id: ReservationId
    ) -> BudgetReservation | None: ...

    def find_intake(
        self, project_id: ProjectId, owner_id: PrincipalId,
        client_request_id: NonEmptyText,
    ) -> IntakeReceipt | None: ...

    def put_intake(self, receipt: IntakeReceipt) -> IntakeReceipt:
        """Return an existing mapping on replay; reject a changed request hash."""
        ...

    def put_run(self, run: Run) -> None: ...

    def put_task(
        self, task: Task, expected_revision: NonNegativeInt | None,
        fence: ExecutionFence | None,
    ) -> None:
        """None revision/fence is create-only; updates require both and a CAS."""
        ...

    def put_attempt(self, attempt: Attempt, fence: ExecutionFence) -> None: ...

    def put_session(self, session: AgentSession) -> None: ...

    def put_grant(self, grant: Grant) -> None: ...

    def put_artifact(self, artifact: Artifact, fence: ExecutionFence) -> None: ...

    def put_handoff(self, handoff: HandoffResult, fence: ExecutionFence) -> None: ...

    def put_reservation(self, reservation: BudgetReservation) -> None:
        """Atomically check the same root ledger and prevent double allocation."""
        ...

    def record_usage(self, usage: Usage) -> None:
        """Deduplicate full observations and supplement unknowns before settlement.

        Known values and request attribution cannot change. Supplemental usage
        retains the original identity and does not authorize execution effects.
        """
        ...

    def record_turn(
        self,
        fence: ExecutionFence,
        turn_index: NonNegativeInt,
        decision: TurnDecision,
        input_cursor: tuple[ChannelCursor, ...],
    ) -> None:
        """Persist one decision and cursor; reject a conflicting turn replay."""
        ...

    def get_operation(self, operation_id: OperationId) -> OperationReceipt | None: ...

    def put_operation(self, operation: OperationReceipt) -> OperationReceipt:
        """Reuse the recorded outcome; reject an existing ID with a new hash."""
        ...

    def append_event(self, event: DomainEvent) -> None: ...

    def put_message(self, message: Message) -> None: ...

    def enqueue(self, item: OutboxItem) -> None: ...

    def claim_delivery(
        self, dispatch_id: DispatchId, owner_id: HostId, now: UtcDateTime,
        expires_at: UtcDateTime,
    ) -> DeliveryClaim | None:
        """Conditionally claim pending/expired work and advance its claim revision."""
        ...

    def mark_delivered(self, claim: DeliveryClaim, now: UtcDateTime) -> None:
        """Check current claim owner/revision/expiry before acknowledging delivery."""
        ...

    def record_consumption(self, receipt: ConsumptionReceipt) -> bool:
        """Return false on replay; commit new consumption with its state effect."""
        ...


class StoragePort(Protocol):
    """Local transactional persistence; callers arrange a single writer thread."""

    def transaction(self) -> AbstractContextManager[StorageTransaction]: ...

    def get_task(self, task_id: TaskId) -> Task | None: ...

    def get_attempt(self, attempt_id: AttemptId) -> Attempt | None: ...

    def get_operation(self, operation_id: OperationId) -> OperationReceipt | None: ...

    def list_outbox(self, run_id: RunId) -> tuple[OutboxItem, ...]: ...


class ExecutorPort(Protocol):
    """Execution occurs after commit, with required isolation and bounded cleanup."""

    async def submit(self, request: ExecutionRequest) -> JobObservation:
        """Revalidate authority/fence; replay an existing operation instead of spawning."""
        ...

    async def inspect(self, job_id: JobId) -> JobObservation:
        """Inspect recorded old-generation jobs too; unknown is not stopped."""
        ...

    async def cancel(self, job_id: JobId, reason: NonEmptyText) -> JobObservation:
        """Allow host cleanup of old generations; report observed termination."""
        ...


class ProviderPort(Protocol):
    """One request attempt, no hidden retry, correction, tool call, or provider fallback."""

    async def request_once(
        self, request: ProviderRequest
    ) -> ProviderResponse | ProviderFailure:
        """Use the approved host config; enforce deadline/cancellation and record usage."""
        ...


__all__ = [
    "CommitReceipt", "ConsumptionReceipt", "DeliveryClaim", "DomainEvent",
    "ExecutionFence", "ExecutionRequest", "ExecutorPort", "IntakeReceipt",
    "JobObservation", "OperationIdentity", "OperationReceipt", "OutboxItem",
    "ProviderFailure", "ProviderPort", "ProviderRequest", "ProviderResponse",
    "StoragePort", "StorageTransaction",
]
