"""Resolve authorized thread inputs, then compose the frozen context projector."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Protocol

from macp.adapters.provider_usage import TurnFailure
from macp.contracts.domain import (
    ArtifactId,
    ContractModel,
    MessageId,
    NonNegativeInt,
    OperationId,
    Sha256,
)
from macp.contracts.handoff import OperationObservation
from macp.contracts.messages import Message
from macp.messaging.context import (
    ArtifactPreview,
    Observation,
    ProjectedContext,
    TaskContext,
    project_context,
)
from macp.workspace.teammates import TeammateBinding, WorkspaceKey

WORKSPACE_CONTEXT_VERSION = "workspace-context/1"


class ThreadMessageRef(ContractModel):
    """A host-resolved source-to-v1 link; the original key stays in the receipt."""

    workspace_message_id: WorkspaceKey
    input_revision: NonNegativeInt
    message_id: MessageId


class MessageProvenance(ContractModel):
    source: ThreadMessageRef
    message_sha256: Sha256
    included: bool
    truncated: bool


class WorkspaceProjection(ContractModel):
    """Only context enters the Action; the rest is host-side attribution."""

    context_version: str = WORKSPACE_CONTEXT_VERSION
    binding: TeammateBinding
    context: ProjectedContext
    messages: tuple[MessageProvenance, ...]
    observation_ids: tuple[OperationId, ...]


class WorkspaceContextHost(Protocol):
    """A implements current membership, history boundaries and ACL checks.

    Resolvers return only immutable, authorized host records for this binding.
    A missing record or unavailable authorization must fail closed. Complete
    messages and tool results remain in host storage, outside prompt previews.
    """

    def authorize_context(self, binding: TeammateBinding) -> bool: ...

    def resolve_message(
        self, binding: TeammateBinding, source: ThreadMessageRef
    ) -> Message | None: ...

    def resolve_artifact(
        self, binding: TeammateBinding, artifact_id: ArtifactId
    ) -> ArtifactPreview | None: ...

    def resolve_observation(
        self, binding: TeammateBinding, operation_id: OperationId
    ) -> OperationObservation | None: ...


def project_workspace_context(
    binding: TeammateBinding,
    *,
    host: WorkspaceContextHost,
    messages: tuple[ThreadMessageRef, ...] = (),
    observation_ids: tuple[OperationId, ...] = (),
    max_context_bytes: int = 12000,
) -> WorkspaceProjection:
    """Inject bounded task data through TaskContext without changing v1 models.

    Every supplied message is resolved/authorized, including omitted history.
    Extension IDs are retained in receipts, not the model's reference registry.
    The objective contains JSON task data; it never changes effective authority.
    """
    if len(messages) > 128 or len(observation_ids) > 128:
        raise TurnFailure("context_input_limit_exceeded")
    if (
        len({item.workspace_message_id for item in messages}) != len(messages)
        or len({item.message_id for item in messages}) != len(messages)
        or len(set(observation_ids)) != len(observation_ids)
    ):
        raise TurnFailure("duplicate_context_reference")
    try:
        if host.authorize_context(binding) is not True:
            raise TurnFailure("context_unauthorized")
        resolved = []
        last_sequence = 0
        for source in messages:
            if source.input_revision > binding.source.input_revision:
                raise TurnFailure("thread_revision_mismatch")
            message = host.resolve_message(binding, source)
            if (
                not isinstance(message, Message)
                or message.message_id != source.message_id
            ):
                raise TurnFailure("authorized_message_unavailable")
            if (
                message.run_id != binding.run.run_id
                or message.task_id not in (None, binding.task.task_id)
                or message.channel_id not in binding.grant.permitted_channels
                or not {
                    binding.session.agent_id,
                    binding.session.session_id,
                }.intersection(message.recipient_ids)
                or not set(message.artifact_ids).issubset(
                    binding.source.input_artifact_ids
                )
                or (
                    message.expires_at is not None
                    and message.expires_at <= datetime.now(UTC)
                )
                or message.channel_sequence <= last_sequence
            ):
                raise TurnFailure("message_scope_mismatch")
            last_sequence = message.channel_sequence
            resolved.append((source, message))
        artifacts = {}
        for artifact_id in binding.source.input_artifact_ids:
            artifact = host.resolve_artifact(binding, artifact_id)
            if (
                not isinstance(artifact, ArtifactPreview)
                or artifact.artifact_id != artifact_id
            ):
                raise TurnFailure("authorized_input_unavailable")
            artifacts[artifact_id] = artifact
        observations = []
        for operation_id in observation_ids:
            observed = host.resolve_observation(binding, operation_id)
            if (
                not isinstance(observed, OperationObservation)
                or observed.operation_id != operation_id
            ):
                raise TurnFailure("authorized_observation_unavailable")
            # Do not imply a pass when only an operation summary is available.
            summary = json.dumps(
                {
                    "ok": observed.ok,
                    "error_code": observed.error_code,
                    "exit_code": observed.exit_code,
                    "timed_out": observed.timed_out,
                    "safe_summary": observed.safe_summary[:256],
                },
                ensure_ascii=True,
                separators=(",", ":"),
            )
            observations.append(
                Observation(operation_id=operation_id, safe_summary=summary)
            )
    except TurnFailure:
        raise
    except Exception:  # noqa: BLE001 - never expose private resolver errors.
        raise TurnFailure("context_resolution_unavailable") from None

    selected = resolved[-8:]
    objective = json.dumps(
        {
            "context_version": WORKSPACE_CONTEXT_VERSION,
            "objective": binding.task.objective,
            "acceptance_criteria": binding.task.acceptance_criteria,
            "thread_input_revision": binding.source.input_revision,
            "thread_messages": [
                {
                    "message_id": message.message_id,
                    "sender_id": message.sender_id,
                    "sender_kind": message.sender_kind,
                    "input_revision": source.input_revision,
                    "body": message.body[:512],
                }
                for source, message in selected
            ],
        },
        ensure_ascii=True,
        separators=(",", ":"),
    )
    try:
        assignment = TaskContext(
            session_id=binding.session.session_id,
            objective=objective,
            profile_id=binding.session.profile_id,
            profile_version=binding.session.profile_version,
            input_artifact_ids=binding.source.input_artifact_ids,
        )
    except ValueError:
        raise TurnFailure("context_limit_exceeded") from None
    context = project_context(
        assignment,
        artifacts,
        tuple(observations),
        max_context_bytes=max_context_bytes,
    )
    included = {source.message_id for source, _ in selected}
    return WorkspaceProjection(
        binding=binding,
        context=context,
        observation_ids=observation_ids,
        messages=tuple(
            MessageProvenance(
                source=source,
                message_sha256=hashlib.sha256(
                    message.model_dump_json().encode("utf-8")
                ).hexdigest(),
                included=message.message_id in included,
                truncated=len(message.body) > 512,
            )
            for source, message in resolved
        ),
    )
