"""Map host-admitted assignments to stable teammate profiles and private workers.

These adapter values are not workspace persistence models. Member A's bridge
owns durable identity, claims, grants and admission; this registry checks their
local consistency without creating any of those authorities.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import StringConstraints, model_validator

from macp.adapters.provider_usage import TurnFailure
from macp.contracts.domain import (
    AgentSession,
    ArtifactId,
    Attempt,
    ContractModel,
    Grant,
    NonNegativeInt,
    ProfileId,
    Run,
    Task,
    VersionId,
)

if TYPE_CHECKING:
    from macp.agents.decisions import DecisionValidator
    from macp.agents.runner import SingleTurnRunner
    from macp.workspace.context_adapter import WorkspaceProjection

WorkspaceKey = Annotated[
    str,
    StringConstraints(
        strict=True, min_length=1, max_length=128, pattern=r"^[a-z][a-z0-9_.:-]*$"
    ),
]


class TeammateProfile(ContractModel):
    """A display/profile association; no role name confers permissions."""

    teammate_id: WorkspaceKey
    role: Literal["coder", "reviewer"]
    profile_id: ProfileId
    profile_version: VersionId


DEFAULT_TEAMMATES = (
    TeammateProfile(
        teammate_id="teammate_coder",
        role="coder",
        profile_id="coder_v1",
        profile_version="coder_v1",
    ),
    TeammateProfile(
        teammate_id="teammate_reviewer",
        role="reviewer",
        profile_id="reviewer_v1",
        profile_version="reviewer_v1",
    ),
)


class WorkspaceAssignment(ContractModel):
    """Extension provenance copied by the host from its admitted binding.

    These keys are never inserted into the v1 reference registry. Only explicitly
    selected input artifacts may enter the worker's context.
    """

    workspace_id: WorkspaceKey
    work_item_id: WorkspaceKey
    thread_id: WorkspaceKey
    teammate_id: WorkspaceKey
    claim_revision: NonNegativeInt
    input_revision: NonNegativeInt
    input_artifact_ids: tuple[ArtifactId, ...] = ()

    @model_validator(mode="after")
    def unique_inputs(self) -> WorkspaceAssignment:
        if len(self.input_artifact_ids) != len(set(self.input_artifact_ids)):
            raise ValueError("Workspace input artifacts must be unique.")
        return self


class TeammateBinding(ContractModel):
    """Structurally consistent host records; current authority is checked later."""

    source: WorkspaceAssignment
    teammate: TeammateProfile
    run: Run
    task: Task
    attempt: Attempt
    session: AgentSession
    grant: Grant

    @model_validator(mode="after")
    def check_runtime_mapping(self) -> TeammateBinding:
        task, session, grant, attempt = (
            self.task,
            self.session,
            self.grant,
            self.attempt,
        )
        if self.source.teammate_id != self.teammate.teammate_id:
            raise ValueError(
                "The admitted teammate does not match the profile mapping."
            )
        if (session.profile_id, session.profile_version) != (
            self.teammate.profile_id,
            self.teammate.profile_version,
        ):
            raise ValueError("The admitted profile and version do not match.")
        if not (task.run_id == session.run_id == grant.run_id == self.run.run_id):
            raise ValueError("All worker records must belong to the same run.")
        if task.parent_task_id != self.run.root_task_id or session.depth != 1:
            raise ValueError("Week 2 workers must be direct children of the root.")
        if task.assignee != session.session_id or task.grant_id != session.grant_id:
            raise ValueError("The accepted task's session and grant are immutable.")
        if grant.grant_id != task.grant_id or grant.subject_id not in (
            session.agent_id,
            session.session_id,
        ):
            raise ValueError("The grant must name this admitted worker.")
        if (
            grant.project_id != self.run.project_id
            or grant.policy_version != self.run.policy_version
        ):
            raise ValueError("Grant project and policy must match the run.")
        if (attempt.task_id, attempt.session_id, attempt.generation) != (
            task.task_id,
            session.session_id,
            task.current_generation,
        ):
            raise ValueError("The attempt must match the task's current generation.")
        return self


class TeammateRegistry:
    """Keep one private worker per fresh binding in this host process.

    A reconstructs profiles from its durable teammate records after restart.
    This local uniqueness guard is not a durable claim or a scheduler.
    """

    def __init__(
        self, profiles: tuple[TeammateProfile, ...] = DEFAULT_TEAMMATES
    ) -> None:
        if len({profile.teammate_id for profile in profiles}) != len(profiles):
            raise ValueError("Teammate registrations must be unique.")
        self._profiles = {profile.teammate_id: profile for profile in profiles}
        self._bindings: dict[str, TeammateBinding] = {}
        self._workers: dict[str, SingleTurnRunner] = {}

    @property
    def profiles(self) -> tuple[TeammateProfile, ...]:
        return tuple(self._profiles.values())

    def bind(
        self,
        source: WorkspaceAssignment,
        *,
        run: Run,
        task: Task,
        attempt: Attempt,
        session: AgentSession,
        grant: Grant,
    ) -> TeammateBinding:
        profile = self._profiles.get(source.teammate_id)
        if profile is None:
            raise TurnFailure("unknown_teammate")
        binding = TeammateBinding(
            source=source,
            teammate=profile,
            run=run,
            task=task,
            attempt=attempt,
            session=session,
            grant=grant,
        )
        previous = self._bindings.get(session.session_id)
        if previous == binding:
            return previous
        for existing in self._bindings.values():
            if (
                existing.session.session_id == session.session_id
                or existing.session.agent_id == session.agent_id
                or existing.task.task_id == task.task_id
                or existing.grant.grant_id == grant.grant_id
            ):
                raise TurnFailure("execution_identity_reused")
            if (existing.source.workspace_id, existing.source.work_item_id) == (
                source.workspace_id,
                source.work_item_id,
            ):
                raise TurnFailure("work_item_already_bound")
        self._bindings[session.session_id] = binding
        return binding

    def create_runner(
        self,
        binding: TeammateBinding,
        projection: WorkspaceProjection,
        validator: DecisionValidator,
        responses: Sequence[str | Exception],
    ) -> SingleTurnRunner:
        from macp.adapters.fake import FakeProvider
        from macp.agents.runner import SingleTurnRunner

        session_id = binding.session.session_id
        if self._bindings.get(session_id) != binding:
            raise TurnFailure("unregistered_binding")
        if session_id in self._workers:
            raise TurnFailure("worker_already_created")
        worker = SingleTurnRunner(
            binding, projection, FakeProvider(responses), validator
        )
        self._workers[session_id] = worker
        return worker
