"""Fake host fixtures for the additive Week 3 adapters. No real effects run."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Literal

from macp.adapters.provider_usage import RequestIdentity
from macp.agents.decisions import DecisionValidator
from macp.agents.retry_policy import RetryPlan
from macp.contracts.decisions import TurnDecision
from macp.contracts.domain import ArtifactId, OperationId, Run, ScopeRequest, Task
from macp.contracts.handoff import CheckEvidence, OperationObservation
from macp.contracts.messages import Message
from macp.messaging.context import ArtifactPreview
from macp.workspace.coder_demo import (
    ScriptedDemoHost,
    demo_id,
    request_identity,
)
from macp.workspace.context_adapter import ThreadMessageRef
from macp.workspace.corrections import ThreadInputs, TurnInputs
from macp.workspace.teammates import DEFAULT_TEAMMATES, TeammateBinding


def child_binding(
    original: TeammateBinding,
    index: int,
    *,
    review_artifact: ArtifactId | None = None,
    input_revision: int | None = None,
) -> TeammateBinding:
    """Model a fresh host-admitted depth-one child, not a role-based grant."""
    role = DEFAULT_TEAMMATES[review_artifact is not None]
    identity = {
        name + "_id": demo_id(name, index)
        for name in (
            "task",
            "attempt",
            "session",
            "agent",
            "grant",
        )
    }
    source = original.source.model_copy(
        update={
            "teammate_id": role.teammate_id,
            "input_revision": original.source.input_revision
            if input_revision is None
            else input_revision,
            "input_artifact_ids": (review_artifact,)
            if review_artifact
            else original.source.input_artifact_ids,
        }
    )
    session = original.session.model_copy(
        update={
            **{k: identity[k] for k in ("session_id", "agent_id", "grant_id")},
            "profile_id": role.profile_id,
            "profile_version": role.profile_version,
        }
    )
    grant = original.grant.model_copy(
        update={
            "subject_id": session.agent_id,
            "grant_id": session.grant_id,
            **(
                {
                    "tool_capabilities": (),
                    "readable_resources": (),
                    "writable_resources": (),
                    "delegable_subset": ScopeRequest(),
                }
                if review_artifact
                else {}
            ),
        }
    )
    task = Task.model_validate(
        {
            **original.task.model_dump(),
            "task_id": identity["task_id"],
            "assignee": session.session_id,
            "grant_id": grant.grant_id,
            **(
                {"objective": "Review the candidate and captured checks."}
                if review_artifact
                else {}
            ),
        }
    )
    attempt = original.attempt.model_copy(
        update={
            "task_id": task.task_id,
            "session_id": session.session_id,
            "attempt_id": identity["attempt_id"],
        }
    )
    return TeammateBinding(
        source=source,
        teammate=role,
        run=original.run,
        task=task,
        attempt=attempt,
        session=session,
        grant=grant,
    )


@dataclass
class RootLedger:
    """Test-only allocator shared by all stages; reservations count against one cap."""

    root: Run
    reservations: set[RequestIdentity] = field(default_factory=set)

    def reserve(self, binding: TeammateBinding, turn_index: int) -> RequestIdentity:
        if binding.run != self.root:
            raise RuntimeError(
                "The stage must use the original root ledger and deadline."
            )
        identity = request_identity(binding, turn_index)
        if len(self.reservations) >= self.root.budget.max_model_calls:
            raise RuntimeError("Root model-call budget exhausted.")
        if identity in self.reservations:
            raise RuntimeError("A reservation cannot be issued twice.")
        self.reservations.add(identity)
        return identity


class FakeTurnHost:
    def __init__(
        self,
        source: ScriptedDemoHost,
        ledger: RootLedger | None = None,
    ) -> None:
        self.source = source
        self.binding = source.binding
        self.ledger = ledger or RootLedger(self.binding.run)
        self.revision = self.binding.source.input_revision
        self.refs = (source.source,)
        self.corrections: tuple[ThreadMessageRef, ...] = ()
        self.messages = {source.source: source.message}
        self.artifacts = {source.artifact.artifact_id: source.artifact}
        self.observations = source.observations
        self.observation_ids: tuple[OperationId, ...] = ()
        self.release = True
        self.transient_failures: set[RequestIdentity] = set()
        self.authorized_phases: list[str] = []
        self.cursors: list[int] = []

    def add_correction(self, body: str) -> ThreadMessageRef:
        self.revision += 1
        ref = ThreadMessageRef(
            workspace_message_id=f"clarification_{self.revision}",
            input_revision=self.revision,
            message_id=demo_id("message", 1000 + self.revision),
        )
        message = self.source.message.model_copy(
            update={
                "message_id": ref.message_id,
                "body": body,
                "channel_sequence": self.revision + 10,
            }
        )
        self.refs += (ref,)
        self.corrections += (ref,)
        self.messages[ref] = message
        return ref

    def load_thread_inputs(
        self, binding: TeammateBinding, after_revision: int
    ) -> ThreadInputs:
        self.cursors.append(after_revision)
        return ThreadInputs(
            revision=self.revision,
            messages=self.refs,
            corrections=self.corrections[-8:],
            observation_ids=self.observation_ids,
        )

    def current_input_revision(self, binding: TeammateBinding) -> int:
        return self.revision

    def authorize_context(self, binding: TeammateBinding) -> bool:
        return (
            self.binding.model_copy(
                update={
                    "source": self.binding.source.model_copy(
                        update={"input_revision": self.revision}
                    )
                }
            )
            == binding
        )

    def resolve_message(
        self, binding: TeammateBinding, ref: ThreadMessageRef
    ) -> Message | None:
        return self.messages.get(ref) if self.authorize_context(binding) else None

    def resolve_artifact(
        self, binding: TeammateBinding, artifact_id: ArtifactId
    ) -> ArtifactPreview | None:
        return (
            self.artifacts.get(artifact_id) if self.authorize_context(binding) else None
        )

    def resolve_observation(
        self,
        binding: TeammateBinding,
        operation_id: OperationId,
    ) -> OperationObservation | None:
        return (
            self.observations.get(operation_id)
            if self.authorize_context(binding)
            else None
        )

    def authorize_workspace_turn(
        self,
        inputs: TurnInputs,
        identity: RequestIdentity,
        turn_index: int,
        retry: RetryPlan | None,
        phase: Literal["request", "result"],
    ) -> bool:
        self.authorized_phases.append(phase)
        return (
            self.release
            and identity in self.ledger.reservations
            and (
                retry is None
                or retry.kind != "transport_retry"
                or retry.failed_request in self.transient_failures
            )
            and self.authorize_context(inputs.projection.binding)
        )


def validator_with_refs(
    host: ScriptedDemoHost,
    refs: frozenset[str],
    *,
    review: bool = False,
) -> DecisionValidator:
    base = host.validator()

    def allow(decision: TurnDecision) -> bool:
        if review:
            return decision.kind == "report_result"
        return base.context.authorize is not None and base.context.authorize(decision)

    visible = base.visible_reference_ids | refs
    return DecisionValidator(
        context=replace(base.context, known_reference_ids=visible, authorize=allow),
        visible_reference_ids=visible,
        visible_tool_names=base.visible_tool_names,
        visible_capabilities=base.visible_capabilities,
    )


def reviewer_host(
    binding: TeammateBinding,
    ledger: RootLedger,
    candidate: ArtifactPreview,
    check: CheckEvidence,
) -> FakeTurnHost:
    host = FakeTurnHost(ScriptedDemoHost(binding, 40), ledger)
    host.artifacts = {candidate.artifact_id: candidate}
    host.observations = {check.operation_id: check}
    return host
