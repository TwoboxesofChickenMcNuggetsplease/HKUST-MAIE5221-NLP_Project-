"""Project Week 3 context as UTF-8 without changing the frozen Week 2 adapter."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from macp.adapters.provider_usage import TurnFailure
from macp.agents.decisions import (
    SCHEMA_VERSION,
    TURN_DECISION_ADAPTER,
    DecisionValidator,
)
from macp.agents.turn_action import PROMPT_VERSION
from macp.contracts.domain import OperationId
from macp.contracts.handoff import OperationObservation
from macp.contracts.messages import Message
from macp.messaging.context import (
    ArtifactPreview,
    Observation,
    ProjectedContext,
    TaskContext,
    project_context,
)
from macp.workspace.context_adapter import (
    WORKSPACE_CONTEXT_VERSION,
    MessageProvenance,
    ThreadMessageRef,
    WorkspaceContextHost,
    WorkspaceProjection,
)
from macp.workspace.teammates import TeammateBinding


def encode_turn_data(data: dict[str, object]) -> str:
    """Keep Unicode literal in the inner JSON; the outer context counts UTF-8 bytes."""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _action_json_bytes(data: object) -> int:
    # ASCII escaping makes the serialized character and UTF-8 byte counts equal.
    return len(json.dumps(data, ensure_ascii=True, separators=(",", ":")))


def action_context_budget(validator: DecisionValidator) -> int:
    """Reserve the frozen Action's non-context prompt bytes without invoking it."""
    envelope = {
        "prompt_version": PROMPT_VERSION,
        "schema_version": SCHEMA_VERSION,
        "policy_version": validator.context.run_policy_version,
        "context": None,
        "allowed_kinds": sorted(validator.allowed_kinds),
        "tool_definitions": validator.tool_definitions(),
        "reference_ids": sorted(validator.visible_reference_ids),
        "profile_ids": sorted(validator.visible_profile_ids),
        "capabilities": sorted(validator.visible_capabilities),
        "decision_schema": TURN_DECISION_ADAPTER.json_schema(),
    }
    # Replace just the null value; the Action remains the final prompt-size guard.
    return 32768 - (_action_json_bytes(envelope) - len("null"))


def require_action_context_fit(context: ProjectedContext, budget: int | None) -> None:
    if (
        budget is not None
        and _action_json_bytes(context.model_dump(mode="json")) > budget
    ):
        raise TurnFailure("prompt_limit_exceeded")


def project_turn_context(
    binding: TeammateBinding,
    *,
    host: WorkspaceContextHost,
    messages: tuple[ThreadMessageRef, ...],
    observation_ids: tuple[OperationId, ...],
    objective_fields: dict[str, object],
    required_messages: frozenset[ThreadMessageRef] = frozenset(),
) -> WorkspaceProjection:
    """Authorize every reference, then apply the v1 byte cap to the complete view.

    Week 2's adapter resolves and serializes in one step, so its ASCII-escaped
    objective can fail before a UTF-8 view can be built. Keep that entry point
    frozen while reusing the v1 record shapes and bounded context projector.
    """
    if len(messages) > 128 or len(observation_ids) > 128:
        raise TurnFailure("context_input_limit_exceeded")
    if (
        len({ref.workspace_message_id for ref in messages}) != len(messages)
        or len({ref.message_id for ref in messages}) != len(messages)
        or len(set(observation_ids)) != len(observation_ids)
    ):
        raise TurnFailure("duplicate_context_reference")

    resolved: list[tuple[ThreadMessageRef, Message]] = []
    artifacts: dict[str, ArtifactPreview] = {}
    observations: list[Observation] = []
    try:
        if host.authorize_context(binding) is not True:
            raise TurnFailure("context_unauthorized")
        recipients = {binding.session.agent_id, binding.session.session_id}
        allowed_artifacts = set(binding.source.input_artifact_ids)
        last_sequence = 0
        for ref in messages:
            if ref.input_revision > binding.source.input_revision:
                raise TurnFailure("thread_revision_mismatch")
            message = host.resolve_message(binding, ref)
            if not isinstance(message, Message) or message.message_id != ref.message_id:
                raise TurnFailure("authorized_message_unavailable")
            if (
                message.run_id != binding.run.run_id
                or message.task_id not in (None, binding.task.task_id)
                or message.channel_id not in binding.grant.permitted_channels
                or not recipients.intersection(message.recipient_ids)
                or not allowed_artifacts.issuperset(message.artifact_ids)
                or (
                    message.expires_at is not None
                    and message.expires_at <= datetime.now(UTC)
                )
                or message.channel_sequence <= last_sequence
            ):
                raise TurnFailure("message_scope_mismatch")
            last_sequence = message.channel_sequence
            resolved.append((ref, message))
        for artifact_id in binding.source.input_artifact_ids:
            artifact = host.resolve_artifact(binding, artifact_id)
            if (
                not isinstance(artifact, ArtifactPreview)
                or artifact.artifact_id != artifact_id
            ):
                raise TurnFailure("authorized_input_unavailable")
            artifacts[artifact_id] = artifact
        for operation_id in observation_ids:
            observed = host.resolve_observation(binding, operation_id)
            if (
                not isinstance(observed, OperationObservation)
                or observed.operation_id != operation_id
            ):
                raise TurnFailure("authorized_observation_unavailable")
            observations.append(
                Observation(
                    operation_id=operation_id,
                    safe_summary=encode_turn_data(
                        {
                            "ok": observed.ok,
                            "error_code": observed.error_code,
                            "exit_code": observed.exit_code,
                            "timed_out": observed.timed_out,
                            "safe_summary": observed.safe_summary[:256],
                        }
                    ),
                )
            )
    except TurnFailure:
        raise
    except Exception:  # noqa: BLE001 - keep host resolver details out of turn errors.
        raise TurnFailure("context_resolution_unavailable") from None

    # Only optional history may fall outside the preview. A new worker can
    # inherit more than eight corrections already observed by its predecessor.
    selected = [
        entry for index, entry in enumerate(resolved)
        if index >= len(resolved) - 8 or entry[0] in required_messages
    ]
    objective = encode_turn_data(
        {
            **objective_fields,
            "context_version": WORKSPACE_CONTEXT_VERSION,
            "objective": binding.task.objective,
            "acceptance_criteria": binding.task.acceptance_criteria,
            "thread_input_revision": binding.source.input_revision,
            "thread_messages": [
                {
                    "message_id": message.message_id,
                    "sender_id": message.sender_id,
                    "sender_kind": message.sender_kind,
                    "input_revision": ref.input_revision,
                    "body": message.body[:512],
                }
                for ref, message in selected
            ],
        }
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
    context = project_context(assignment, artifacts, tuple(observations))
    included = {ref for ref, _ in selected}
    return WorkspaceProjection(
        binding=binding,
        context=context,
        observation_ids=observation_ids,
        messages=tuple(
            MessageProvenance(
                source=ref,
                message_sha256=hashlib.sha256(
                    message.model_dump_json().encode("utf-8")
                ).hexdigest(),
                included=ref in included,
                truncated=len(message.body) > 512,
            )
            for ref, message in resolved
        ),
    )
