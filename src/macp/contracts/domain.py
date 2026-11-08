"""Strict domain records and untrusted proposals for the MACP control plane.

The host constructs authoritative records after validating a proposal against
current policy and storage. Parsing a record never authenticates its contents.
Cross-record authorization, state transitions, and compare-and-swap updates
remain responsibilities of the engine and storage ports.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, ClassVar, Literal, TypeVar

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from macp.contracts.internal import _ReservationState, _SessionState

_ModelT = TypeVar("_ModelT", bound="ContractModel")
_UUID4_HEX = r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}"

ID_PREFIXES: Mapping[str, str] = {
    "ProjectId": "project",
    "UserId": "user",
    "HostId": "host",
    "RunId": "run",
    "TaskId": "task",
    "AttemptId": "attempt",
    "SessionId": "session",
    "AgentId": "agent",
    "GrantId": "grant",
    "ArtifactId": "artifact",
    "ResourceId": "resource",
    "ChannelId": "channel",
    "MessageId": "message",
    "CorrelationId": "correlation",
    "OperationId": "operation",
    "ProposalId": "proposal",
    "SnapshotId": "snapshot",
    "HandoffId": "handoff",
    "RequestId": "request",
    "ReservationId": "reservation",
    "UsageId": "usage",
    "LedgerId": "ledger",
    "EventId": "event",
    "DispatchId": "dispatch",
    "JobId": "job",
    "VerdictId": "verdict",
}


def _strict_int(value: Any) -> int:
    if type(value) is not int:
        raise ValueError("An integer is required without coercion.")
    return value


def _identifier(prefix: str) -> Any:
    pattern = rf"{re.escape(prefix)}_{_UUID4_HEX}"

    def validate(value: str) -> str:
        if re.fullmatch(pattern, value) is None:
            raise ValueError(f"Expected a lowercase {prefix} UUID4 identifier.")
        return value

    return Annotated[
        str,
        StringConstraints(strict=True, pattern=rf"^{pattern}$"),
        AfterValidator(validate),
    ]


ProjectId = _identifier("project")
UserId = _identifier("user")
HostId = _identifier("host")
RunId = _identifier("run")
TaskId = _identifier("task")
AttemptId = _identifier("attempt")
SessionId = _identifier("session")
AgentId = _identifier("agent")
GrantId = _identifier("grant")
ArtifactId = _identifier("artifact")
ResourceId = _identifier("resource")
ChannelId = _identifier("channel")
MessageId = _identifier("message")
CorrelationId = _identifier("correlation")
ProposalId = _identifier("proposal")
SnapshotId = _identifier("snapshot")
HandoffId = _identifier("handoff")
RequestId = _identifier("request")
ReservationId = _identifier("reservation")
UsageId = _identifier("usage")
LedgerId = _identifier("ledger")
EventId = _identifier("event")
DispatchId = _identifier("dispatch")
JobId = _identifier("job")
VerdictId = _identifier("verdict")
PrincipalId = UserId | AgentId | SessionId | HostId
OwnerId = PrincipalId


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("Text must contain a non-whitespace character.")
    return value


def _safe_name(value: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value) is None:
        raise ValueError("Expected a registered name of at most 128 characters.")
    return value


def _sha256(value: str) -> str:
    if re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("Expected a lowercase SHA-256 digest.")
    return value


def _operation_id(value: str) -> str:
    if re.fullmatch(r"operation_[0-9a-f]{64}", value) is None:
        raise ValueError("Expected an operation identifier with a SHA-256 digest.")
    return value


def _utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("An explicit UTC datetime is required.")
    return value


def _relative_path(value: str) -> str:
    if not value or len(value) > 4096 or "\\" in value or ":" in value:
        raise ValueError("Expected a bounded relative POSIX path.")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("Paths cannot contain control characters.")
    reserved = {"CON", "PRN", "AUX", "NUL"}
    reserved.update(f"COM{index}" for index in range(1, 10))
    reserved.update(f"LPT{index}" for index in range(1, 10))
    for part in value.split("/"):
        if part in {"", ".", ".."} or part.endswith((" ", ".")):
            raise ValueError("Paths must be canonical and cannot traverse parents.")
        if part.split(".", 1)[0].upper() in reserved:
            raise ValueError("Device paths are not allowed.")
    return value


NonEmptyText = Annotated[
    str,
    StringConstraints(strict=True, min_length=1, max_length=16384),
    AfterValidator(_nonblank),
]
BoundedText = Annotated[str, StringConstraints(strict=True, max_length=65536)]
ProfileId = Annotated[str, StringConstraints(strict=True), AfterValidator(_safe_name)]
VersionId = Annotated[str, StringConstraints(strict=True), AfterValidator(_safe_name)]
CapabilityName = Annotated[
    str, StringConstraints(strict=True), AfterValidator(_safe_name)
]
NonNegativeInt = Annotated[int, Field(strict=True, ge=0)]
PositiveInt = Annotated[int, Field(strict=True, gt=0)]
NonNegativeDecimal = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
UtcDateTime = Annotated[datetime, AfterValidator(_utc_datetime)]
Sha256 = Annotated[str, StringConstraints(strict=True), AfterValidator(_sha256)]
OperationId = Annotated[
    str, StringConstraints(strict=True), AfterValidator(_operation_id)
]
RelativePath = Annotated[
    str, StringConstraints(strict=True), AfterValidator(_relative_path)
]
SchemaVersion = Annotated[Literal[1], BeforeValidator(_strict_int)]

TaskState = Literal[
    "queued",
    "running",
    "waiting_for_children",
    "waiting_for_message",
    "waiting_for_tool",
    "waiting_for_human",
    "validating",
    "paused",
    "cancelling",
    "succeeded",
    "failed",
    "cancelled",
]
AttemptState = Literal["pending", "running", "ended"]
AttemptExitReason = Literal[
    "completed", "retryable_error", "host_restarted", "cancelled", "failed"
]


def derive_operation_id(
    attempt_id: str, turn_index: int, command_index: int
) -> str:
    """Derive the immutable identity of one persisted turn command.

    Identity excludes arguments deliberately. Storage separately compares the
    canonical argument hash and rejects reuse with different arguments.
    """
    if type(attempt_id) is not str or re.fullmatch(
        rf"attempt_{_UUID4_HEX}", attempt_id
    ) is None:
        raise ValueError("A valid attempt UUID4 identifier is required.")
    for value in (turn_index, command_index):
        if type(value) is not int or value < 0:
            raise ValueError("Turn and command indices must be nonnegative integers.")
    payload = json.dumps(
        [attempt_id, turn_index, command_index], separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    return f"operation_{hashlib.sha256(payload).hexdigest()}"


def _unique(values: tuple[Any, ...], label: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"{label} cannot contain duplicates.")


class ContractModel(BaseModel):
    """Immutable validated values shared by host records and model proposals."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        validate_default=True,
        revalidate_instances="always",
    )

    def model_copy(  # noqa: PYI019 - Retain Python 3.10 compatibility without typing.Self.
        self: _ModelT,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> _ModelT:
        """Validate copied values instead of allowing unvalidated updates."""
        values = {name: getattr(self, name) for name in type(self).model_fields}
        if update is not None:
            values.update(update)
        if deep:
            values = deepcopy(values)
        return type(self).model_validate(values)


class HostRecord(ContractModel):
    """Host-owned record; never accept this type directly as model output."""

    schema_version: SchemaVersion = 1


class ModelProposal(ContractModel):
    """Untrusted requested values that require host admission before effects."""


class ArtifactRef(ContractModel):
    artifact_id: ArtifactId
    content_hash: Sha256


class SnapshotRef(ContractModel):
    snapshot_id: SnapshotId
    content_hash: Sha256
    revision: VersionId


class EvidenceRef(ContractModel):
    kind: Literal["operation", "artifact", "event", "verdict"]
    ref_id: OperationId | ArtifactId | EventId | VerdictId

    @model_validator(mode="after")
    def check_reference_kind(self) -> EvidenceRef:
        if not self.ref_id.startswith(f"{self.kind}_"):
            raise ValueError("Evidence kind must match the referenced identifier.")
        return self


class AclEntry(ContractModel):
    principal_id: PrincipalId
    rights: tuple[Literal["read", "share"], ...] = Field(min_length=1)

    @model_validator(mode="after")
    def check_rights(self) -> AclEntry:
        _unique(self.rights, "ACL rights")
        return self


class ChannelCursor(ContractModel):
    """A host-committed position in one channel, not a global message order."""

    channel_id: ChannelId
    sequence: NonNegativeInt


class ScopeRequest(ModelProposal):
    tool_capabilities: tuple[CapabilityName, ...] = ()
    readable_resources: tuple[ResourceId, ...] = ()
    writable_resources: tuple[ResourceId, ...] = ()
    permitted_channels: tuple[ChannelId, ...] = ()

    @model_validator(mode="after")
    def check_duplicates(self) -> ScopeRequest:
        for name in (
            "tool_capabilities",
            "readable_resources",
            "writable_resources",
            "permitted_channels",
        ):
            _unique(getattr(self, name), name)
        return self


class BudgetRequest(ModelProposal):
    max_model_calls: PositiveInt
    max_tokens: PositiveInt


class TaskSpec(ModelProposal):
    """An unaccepted child-work proposal with no authenticated host identities.

    Admission must resolve profile_id in the host registry, validate every input
    and dependency, and bind new task/session/grant identities itself.
    """

    profile_id: ProfileId
    objective: NonEmptyText
    acceptance_criteria: tuple[NonEmptyText, ...] = Field(min_length=1)
    input_artifact_ids: tuple[ArtifactId, ...] = ()
    requested_capabilities: tuple[CapabilityName, ...] = ()
    requested_read_resources: tuple[ResourceId, ...] = ()
    requested_write_resources: tuple[ResourceId, ...] = ()
    requested_channels: tuple[ChannelId, ...] = ()
    budget: BudgetRequest
    deadline_seconds: PositiveInt
    depends_on: tuple[TaskId, ...] = ()

    @model_validator(mode="after")
    def check_requested_sets(self) -> TaskSpec:
        for name in (
            "acceptance_criteria",
            "input_artifact_ids",
            "requested_capabilities",
            "requested_read_resources",
            "requested_write_resources",
            "requested_channels",
            "depends_on",
        ):
            _unique(getattr(self, name), name)
        return self


class Run(HostRecord):
    """Host-owned run identity, pinned policy, and aggregate execution limits.

    Model output cannot supply the effective owner, provider configuration,
    budget, deadlines, or run status.
    """

    run_id: RunId
    owner_id: OwnerId
    project_id: ProjectId
    root_task_id: TaskId
    policy_version: VersionId
    provider: Literal["deepseek", "hkgai", "fake"]
    provider_config_version: VersionId
    active_deadline_seconds: PositiveInt
    wall_deadline_at: UtcDateTime
    root_ledger_id: LedgerId
    budget: BudgetRequest
    state: Literal[
        "active", "paused", "cancelling", "succeeded", "failed", "cancelled"
    ] = "active"


class Task(HostRecord):
    """Host-accepted work bound to an immutable session and effective grant.

    Models propose TaskSpec values; host admission chooses these bindings.
    Reassignment creates a new Task, while revocation updates the Grant record.
    """

    task_id: TaskId
    run_id: RunId
    parent_task_id: TaskId | None
    objective: NonEmptyText
    acceptance_criteria: tuple[NonEmptyText, ...] = Field(min_length=1)
    assignee: SessionId
    grant_id: GrantId
    depends_on: tuple[TaskId, ...] = ()
    state: TaskState = "queued"
    revision: NonNegativeInt = 0
    current_generation: NonNegativeInt = 0

    _immutable_bindings: ClassVar[frozenset[str]] = frozenset(
        {"task_id", "run_id", "parent_task_id", "assignee", "grant_id"}
    )

    @model_validator(mode="after")
    def check_local_dependencies(self) -> Task:
        _unique(self.depends_on, "Task dependencies")
        if self.task_id in self.depends_on or self.parent_task_id == self.task_id:
            raise ValueError("A task cannot depend on or parent itself.")
        return self

    def model_copy(
        self,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> Task:
        if update is not None:
            for field in self._immutable_bindings:
                if field in update and update[field] != getattr(self, field):
                    raise ValueError(f"The task binding {field} is immutable.")
        return super().model_copy(update=update, deep=deep)


class Attempt(HostRecord):
    """Host-observed execution lifecycle and generation fence for one task.

    Leases, durable progress, job references, and exit reasons come from the
    scheduler and execution records, never from a worker's generated claims.
    """

    attempt_id: AttemptId
    task_id: TaskId
    session_id: SessionId
    generation: NonNegativeInt
    lease_owner: HostId | None = None
    lease_expires_at: UtcDateTime | None = None
    state: AttemptState = "pending"
    last_durable_turn: NonNegativeInt | None = None
    active_job_ids: tuple[JobId, ...] = ()
    error_code: VersionId | None = None
    exit_reason: AttemptExitReason | None = None

    @model_validator(mode="after")
    def check_lifecycle(self) -> Attempt:
        if (self.lease_owner is None) != (self.lease_expires_at is None):
            raise ValueError("Lease owner and expiry must be present together.")
        if self.state == "running" and self.lease_owner is None:
            raise ValueError("A running attempt requires a lease.")
        if (self.state == "ended") != (self.exit_reason is not None):
            raise ValueError("Only ended attempts have a required exit reason.")
        _unique(self.active_job_ids, "Active job identifiers")
        return self


class AgentSession(HostRecord):
    """Host-bound identity and private context position for one logical session.

    The host resolves the profile, grant, ancestry, and committed per-channel
    cursors. A requested role name supplies no authority or private history.
    """

    session_id: SessionId
    agent_id: AgentId
    profile_id: ProfileId
    profile_version: VersionId
    run_id: RunId
    parent_agent_id: AgentId | None
    depth: NonNegativeInt
    context_cursor: tuple[ChannelCursor, ...] = ()
    grant_id: GrantId
    state: _SessionState = "idle"

    @model_validator(mode="after")
    def check_parent_and_cursor(self) -> AgentSession:
        if (self.parent_agent_id is None) != (self.depth == 0):
            raise ValueError("Only a root session has no parent and depth zero.")
        if self.parent_agent_id == self.agent_id:
            raise ValueError("An agent cannot parent itself.")
        _unique(tuple(cursor.channel_id for cursor in self.context_cursor), "Channels")
        return self


class Grant(HostRecord):
    """Host-issued effective authority, including its narrower delegable scope.

    ScopeRequest is reused as a value shape only: in this record the host fills
    the effective subset after evaluating parent, profile, policy, and request.
    """

    grant_id: GrantId
    parent_grant_id: GrantId | None = None
    issuer_id: PrincipalId
    subject_id: PrincipalId
    project_id: ProjectId
    run_id: RunId
    tool_capabilities: tuple[CapabilityName, ...] = ()
    readable_resources: tuple[ResourceId, ...] = ()
    writable_resources: tuple[ResourceId, ...] = ()
    permitted_channels: tuple[ChannelId, ...] = ()
    delegable_subset: ScopeRequest
    expires_at: UtcDateTime
    policy_version: VersionId
    revocation_state: Literal["active", "revoked"] = "active"
    revoked_at: UtcDateTime | None = None

    @model_validator(mode="after")
    def check_delegable_scope(self) -> Grant:
        if self.parent_grant_id == self.grant_id:
            raise ValueError("A grant cannot be its own parent.")
        for name in (
            "tool_capabilities",
            "readable_resources",
            "writable_resources",
            "permitted_channels",
        ):
            current = getattr(self, name)
            _unique(current, name)
            if not set(getattr(self.delegable_subset, name)).issubset(current):
                raise ValueError(f"Delegable {name} cannot exceed the effective scope.")
        if (self.revocation_state == "revoked") != (self.revoked_at is not None):
            raise ValueError("Revoked grants require a revocation timestamp.")
        return self


class Artifact(HostRecord):
    """Immutable published content whose hash and evidence are host-observed."""

    artifact_id: ArtifactId
    content_hash: Sha256
    owner_id: OwnerId
    project_id: ProjectId
    run_id: RunId
    media_type: Literal["text/markdown", "text/plain"]
    provenance: tuple[EvidenceRef, ...] = ()
    base_revision: SnapshotRef | None = None
    creation_attempt_id: AttemptId
    generation: NonNegativeInt
    evidence_links: tuple[EvidenceRef, ...] = ()
    acl: tuple[AclEntry, ...]

    @model_validator(mode="after")
    def check_evidence_and_acl(self) -> Artifact:
        _unique(self.provenance, "Artifact provenance")
        _unique(self.evidence_links, "Artifact evidence")
        _unique(tuple(entry.principal_id for entry in self.acl), "ACL principals")
        return self


class BudgetReservation(HostRecord):
    """Host-owned root-ledger allocation or request hold.

    Requested budgets are proposals. Only the host reserves, charges, reconciles,
    or releases capacity. Unknown charges remain null and keep their hold.
    """

    reservation_id: ReservationId
    root_ledger_id: LedgerId
    parent_reservation_id: ReservationId | None = None
    run_id: RunId
    task_id: TaskId
    attempt_id: AttemptId | None = None
    generation: NonNegativeInt | None = None
    request_id: RequestId | None = None
    operation_id: OperationId | None = None
    kind: Literal["child_allocation", "model_request", "operation"]
    reserved_maximum: BudgetRequest
    reserved_cost: NonNegativeDecimal | None = None
    actual_model_calls: NonNegativeInt | None = None
    actual_tokens: NonNegativeInt | None = None
    actual_cost: NonNegativeDecimal | None = None
    currency: VersionId | None = None
    state: _ReservationState = "reserved"
    created_at: UtcDateTime
    reconciled_at: UtcDateTime | None = None
    released_at: UtcDateTime | None = None

    @model_validator(mode="after")
    def check_accounting_references(self) -> BudgetReservation:
        if self.parent_reservation_id == self.reservation_id:
            raise ValueError("A reservation cannot be its own parent.")
        if (self.attempt_id is None) != (self.generation is None):
            raise ValueError("Attempt identity and generation must be present together.")
        if self.kind == "model_request" and (
            self.request_id is None or self.attempt_id is None
        ):
            raise ValueError("A model request reservation requires request and attempt IDs.")
        if self.kind == "operation" and (
            self.operation_id is None or self.attempt_id is None
        ):
            raise ValueError("An operation reservation requires operation and attempt IDs.")
        if (self.reserved_cost is not None or self.actual_cost is not None) and (
            self.currency is None
        ):
            raise ValueError("A monetary amount requires a currency.")
        if self.reconciled_at is not None and self.reconciled_at < self.created_at:
            raise ValueError("Reconciliation cannot precede reservation creation.")
        if self.released_at is not None and self.released_at < self.created_at:
            raise ValueError("Release cannot precede reservation creation.")
        if self.state in {"settled", "released"}:
            if self.reconciled_at is None:
                raise ValueError("Settled or released reservations require reconciliation.")
            if self.actual_model_calls is None or self.actual_tokens is None:
                raise ValueError("Unknown usage must retain its reservation hold.")
            if self.reserved_cost is not None and self.actual_cost is None:
                raise ValueError("An unknown monetary charge must retain its cost hold.")
        if (self.state == "released") != (self.released_at is not None):
            raise ValueError("Only a released reservation has a release timestamp.")
        if self.released_at is not None and (
            self.reconciled_at is None or self.released_at < self.reconciled_at
        ):
            raise ValueError("Release cannot precede reconciliation.")
        return self


class Usage(HostRecord):
    """Host-attributed provider observations for one physical request attempt.

    Counts and costs originate in adapter metadata, never generated model text.
    Estimates have separate fields and provenance; unknown actuals remain null.
    """

    usage_id: UsageId
    run_id: RunId
    task_id: TaskId
    attempt_id: AttemptId
    session_id: SessionId
    agent_id: AgentId
    generation: NonNegativeInt
    request_id: RequestId
    request_attempt_index: NonNegativeInt
    operation_id: OperationId | None = None
    reservation_id: ReservationId
    provider: Literal["deepseek", "hkgai", "fake"]
    model: NonEmptyText
    started_at: UtcDateTime
    finished_at: UtcDateTime | None = None
    duration_ms: NonNegativeInt | None = None
    input_tokens: NonNegativeInt | None = None
    output_tokens: NonNegativeInt | None = None
    total_tokens: NonNegativeInt | None = None
    actual_cost: NonNegativeDecimal | None = None
    currency: VersionId | None = None
    estimated_input_tokens: NonNegativeInt | None = None
    estimated_output_tokens: NonNegativeInt | None = None
    estimated_total_tokens: NonNegativeInt | None = None
    estimated_cost: NonNegativeDecimal | None = None
    estimate_source: NonEmptyText | None = None
    estimate_method: NonEmptyText | None = None
    estimate_version: VersionId | None = None
    usage_source: Literal["provider", "fake", "unavailable"] = "unavailable"
    error_code: VersionId | None = None

    @model_validator(mode="after")
    def check_usage_provenance(self) -> Usage:
        if self.finished_at is not None and self.finished_at < self.started_at:
            raise ValueError("A request cannot finish before it starts.")
        if self.duration_ms is not None and self.finished_at is None:
            raise ValueError("A measured duration requires a request end timestamp.")
        actual = (
            self.input_tokens,
            self.output_tokens,
            self.total_tokens,
            self.actual_cost,
        )
        if self.usage_source == "unavailable" and any(v is not None for v in actual):
            raise ValueError("Unavailable usage must keep all actual values null.")
        if self.provider == "fake" and self.usage_source == "provider":
            raise ValueError("Fake usage cannot be represented as live provider usage.")
        if self.provider != "fake" and self.usage_source == "fake":
            raise ValueError("Live provider records cannot contain fake usage.")
        self._check_token_total(
            self.input_tokens, self.output_tokens, self.total_tokens, "Reported"
        )
        estimates = (
            self.estimated_input_tokens,
            self.estimated_output_tokens,
            self.estimated_total_tokens,
            self.estimated_cost,
        )
        if any(v is not None for v in estimates) and any(
            v is None
            for v in (self.estimate_source, self.estimate_method, self.estimate_version)
        ):
            raise ValueError("Estimates require a source, method, and version.")
        self._check_token_total(
            self.estimated_input_tokens,
            self.estimated_output_tokens,
            self.estimated_total_tokens,
            "Estimated",
        )
        if (self.actual_cost is not None or self.estimated_cost is not None) and (
            self.currency is None
        ):
            raise ValueError("A monetary amount requires a currency.")
        return self

    @staticmethod
    def _check_token_total(
        input_tokens: int | None,
        output_tokens: int | None,
        total_tokens: int | None,
        label: str,
    ) -> None:
        if total_tokens is None:
            return
        for component in (input_tokens, output_tokens):
            if component is not None and total_tokens < component:
                raise ValueError(f"{label} token total cannot be below a known component.")
        if (
            input_tokens is not None
            and output_tokens is not None
            and total_tokens != input_tokens + output_tokens
        ):
            raise ValueError(f"{label} token total must match its known components.")


__all__ = [
    "ID_PREFIXES",
    "AclEntry", "AgentId", "AgentSession", "Artifact", "ArtifactId", "ArtifactRef",
    "Attempt", "AttemptExitReason", "AttemptId", "AttemptState", "BoundedText",
    "BudgetRequest", "BudgetReservation", "CapabilityName", "ChannelCursor", "ChannelId",
    "ContractModel", "CorrelationId", "DispatchId", "EventId", "EvidenceRef", "Grant",
    "GrantId", "HandoffId", "HostId", "HostRecord", "JobId", "LedgerId",
    "MessageId", "ModelProposal", "NonEmptyText", "NonNegativeDecimal", "NonNegativeInt",
    "OperationId", "OwnerId", "PositiveInt", "PrincipalId", "ProfileId", "ProjectId",
    "ProposalId", "RelativePath", "RequestId", "ReservationId", "ResourceId", "Run",
    "RunId", "SchemaVersion", "ScopeRequest", "SessionId", "Sha256", "SnapshotId",
    "SnapshotRef", "Task", "TaskId", "TaskSpec", "TaskState", "Usage", "UsageId",
    "UserId", "UtcDateTime", "VerdictId", "VersionId", "derive_operation_id",
]
