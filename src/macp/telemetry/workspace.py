"""Preserve workspace worker provenance without inventing complete run usage."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from macp.contracts.domain import (
    AgentId,
    ArtifactId,
    AttemptId,
    ContractModel,
    GrantId,
    MessageId,
    NonNegativeInt,
    OperationId,
    ProfileId,
    RequestId,
    ReservationId,
    RunId,
    SessionId,
    Sha256,
    TaskId,
    VersionId,
)

if TYPE_CHECKING:
    from macp.agents.runner import WorkerTurn

WorkspaceKey = Annotated[
    str,
    StringConstraints(min_length=1, max_length=128, pattern=r"^[a-z][a-z0-9_.:-]*$"),
]


class WorkspaceAssignmentTrace(ContractModel):
    """Copy B's source attribution; these identifiers confer no authority."""

    workspace_id: WorkspaceKey
    work_item_id: WorkspaceKey
    thread_id: WorkspaceKey
    teammate_id: WorkspaceKey
    claim_revision: NonNegativeInt
    input_revision: NonNegativeInt
    input_artifact_ids: tuple[ArtifactId, ...] = ()

    @model_validator(mode="after")
    def unique_artifacts(self) -> WorkspaceAssignmentTrace:
        if len(set(self.input_artifact_ids)) != len(self.input_artifact_ids):
            raise ValueError("Workspace input artifacts cannot be duplicated.")
        return self


class WorkerRequestIdentity(ContractModel):
    run_id: RunId
    task_id: TaskId
    attempt_id: AttemptId
    session_id: SessionId
    agent_id: AgentId
    request_id: RequestId
    generation: NonNegativeInt
    budget_reservation_id: ReservationId


class WorkerRequestTrace(ContractModel):
    """B's current request record has no wall timestamps or measured usage.

    Keep aggregate observed attempt counts as counts. Do not split them into
    invented physical request identities or convert them to A's Usage records.
    A future adapter with actual usage requires an explicit schema extension.
    """

    identity: WorkerRequestIdentity
    provider: Literal["fake"]
    model: str = Field(min_length=1)
    elapsed_ms: float = Field(ge=0, allow_inf_nan=False)
    request_attempts: NonNegativeInt
    status: Literal["validated", "invalid_decision", "provider_error", "cancelled"]
    schema_version: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    profile_id: ProfileId
    profile_version: VersionId
    error_code: VersionId | None = None
    prompt_tokens: None = None
    completion_tokens: None = None
    total_tokens: None = None
    cost: None = None
    usage_source: Literal["unavailable"] = "unavailable"

    @model_validator(mode="after")
    def observed_outcome(self) -> WorkerRequestTrace:
        if (self.status == "validated") != (self.error_code is None):
            raise ValueError("Request failure status and error must agree.")
        if (
            self.status in {"validated", "invalid_decision"}
            and not self.request_attempts
        ):
            raise ValueError("A model response requires an observed request attempt.")
        return self


class MessageTrace(ContractModel):
    workspace_message_id: WorkspaceKey
    input_revision: NonNegativeInt
    message_id: MessageId
    message_sha256: Sha256
    included: bool
    truncated: bool


class WorkspaceTurnTrace(ContractModel):
    """A partial worker observation, never a root verdict or delivery approval."""

    schema_version: Literal["workspace-turn-trace/1"] = "workspace-turn-trace/1"
    assignment: WorkspaceAssignmentTrace
    identity: WorkerRequestIdentity
    parent_task_id: TaskId
    grant_id: GrantId
    profile_id: ProfileId
    profile_version: VersionId
    turn_index: NonNegativeInt
    context_version: Literal["workspace-context/1"]
    context_sha256: Sha256
    messages: tuple[MessageTrace, ...]
    observation_ids: tuple[OperationId, ...]
    decision_kind: str | None = Field(default=None, min_length=1)
    error_code: VersionId | None = None
    request_record: WorkerRequestTrace | None = None

    @model_validator(mode="after")
    def consistent_observation(self) -> WorkspaceTurnTrace:
        if (self.decision_kind is None) == (self.error_code is None):
            raise ValueError("A turn must retain either a proposal or a failure.")
        if self.parent_task_id == self.identity.task_id:
            raise ValueError("A workspace worker cannot parent itself.")
        for field in ("workspace_message_id", "message_id"):
            if len({getattr(item, field) for item in self.messages}) != len(
                self.messages
            ):
                raise ValueError(
                    "Message provenance cannot contain duplicate identities."
                )
        if any(
            item.input_revision > self.assignment.input_revision
            for item in self.messages
        ):
            raise ValueError("Message provenance cannot refer to future input.")
        if len(set(self.observation_ids)) != len(self.observation_ids):
            raise ValueError("Observation identities cannot be duplicated.")
        record = self.request_record
        if record is not None and (
            record.identity != self.identity
            or record.profile_id != self.profile_id
            or record.profile_version != self.profile_version
        ):
            raise ValueError("Request evidence must match the worker and profile.")
        if self.decision_kind is not None and (
            record is None or record.status != "validated"
        ):
            raise ValueError("A proposal requires a validated request record.")
        return self


def capture_worker_turn(turn: WorkerTurn) -> WorkspaceTurnTrace:
    """Adapt an actual B WorkerTurn without importing B in a D-only checkout.

    Only the host calls this function. B remains responsible for authorization;
    D validates attribution and preserves both model and host failure states.
    Pre-request exceptions have no WorkerTurn and belong in the host event log.
    """
    binding = turn.binding
    if turn.projection.binding != binding:
        raise ValueError("The context projection belongs to another binding.")
    identity = WorkerRequestIdentity.model_validate(turn.identity.model_dump())
    expected = (
        binding.run.run_id,
        binding.task.task_id,
        binding.attempt.attempt_id,
        binding.session.session_id,
        binding.session.agent_id,
        binding.task.current_generation,
    )
    actual = (
        identity.run_id,
        identity.task_id,
        identity.attempt_id,
        identity.session_id,
        identity.agent_id,
        identity.generation,
    )
    if actual != expected:
        raise ValueError("The request identity belongs to another worker binding.")
    if (
        turn.request_record is not None
        and turn.request_record.provider != binding.run.provider
    ):
        raise ValueError("Provider evidence must match its admitted run.")
    return WorkspaceTurnTrace(
        assignment=WorkspaceAssignmentTrace.model_validate(binding.source.model_dump()),
        identity=identity,
        parent_task_id=binding.task.parent_task_id,
        grant_id=binding.grant.grant_id,
        profile_id=binding.session.profile_id,
        profile_version=binding.session.profile_version,
        turn_index=turn.turn_index,
        context_version=turn.projection.context_version,
        context_sha256=hashlib.sha256(
            turn.projection.context.model_dump_json().encode("utf-8")
        ).hexdigest(),
        messages=tuple(
            MessageTrace(
                **item.source.model_dump(),
                message_sha256=item.message_sha256,
                included=item.included,
                truncated=item.truncated,
            )
            for item in turn.projection.messages
        ),
        observation_ids=turn.projection.observation_ids,
        decision_kind=turn.decision.kind if turn.decision is not None else None,
        error_code=turn.error_code,
        request_record=WorkerRequestTrace.model_validate(
            turn.request_record.model_dump()
        )
        if turn.request_record is not None
        else None,
    )


class WorkspaceTrace(ContractModel):
    """Export partial worker coverage without inventing missing root execution."""

    schema_version: Literal["workspace-trace/1"] = "workspace-trace/1"
    turns: tuple[WorkspaceTurnTrace, ...] = Field(min_length=1)
    coverage: Literal["partial_worker_evidence"] = "partial_worker_evidence"
    task_acceptance: Literal["not_evaluated"] = "not_evaluated"

    @model_validator(mode="after")
    def no_duplicate_observations(self) -> WorkspaceTrace:
        turns, requests = set(), set()
        bindings: dict[str, tuple[object, ...]] = {}
        for item in self.turns:
            key = (item.identity.run_id, item.identity.attempt_id, item.turn_index)
            request = item.identity.request_id
            if key in turns or request in requests:
                raise ValueError("Turn and request identities cannot be counted twice.")
            turns.add(key)
            requests.add(request)
            assignment, identity = item.assignment, item.identity
            anchor = (
                identity.run_id,
                identity.task_id,
                identity.session_id,
                identity.agent_id,
                identity.generation,
                item.parent_task_id,
                item.grant_id,
                item.profile_id,
                item.profile_version,
                assignment.workspace_id,
                assignment.work_item_id,
                assignment.thread_id,
                assignment.teammate_id,
                assignment.claim_revision,
            )
            if (
                identity.attempt_id in bindings
                and bindings[identity.attempt_id] != anchor
            ):
                raise ValueError(
                    "An attempt cannot change its workspace execution binding."
                )
            bindings[identity.attempt_id] = anchor
        return self

    def metrics(self) -> dict[str, object]:
        records = [
            item.request_record
            for item in self.turns
            if item.request_record is not None
        ]
        return {
            "recorded_turns": len(self.turns),
            "failed_turns": sum(item.error_code is not None for item in self.turns),
            "observed_model_attempts": sum(item.request_attempts for item in records),
            "recorded_model_elapsed_ms": sum(item.elapsed_ms for item in records),
            "total_tokens": None,
            "actual_cost": None,
            "coverage": self.coverage,
            "task_acceptance": self.task_acceptance,
        }
