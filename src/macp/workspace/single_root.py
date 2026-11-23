"""The non-delegating RFT-12 worker and its bounded, frozen-input projection."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

from pydantic import model_validator

from macp.adapters.provider_usage import TurnFailure
from macp.contracts.domain import OperationId, ScopeRequest
from macp.contracts.handoff import OperationObservation
from macp.contracts.messages import Message
from macp.messaging.context import Observation, TaskContext, project_context
from macp.workspace.context_adapter import (
    WORKSPACE_CONTEXT_VERSION,
    MessageProvenance,
    ThreadMessageRef,
    WorkspaceContextHost,
    WorkspaceProjection,
)
from macp.workspace.teammates import TeammateBinding
from macp.workspace.turn_context import encode_turn_data


class SingleRootBinding(TeammateBinding):
    """Opt-in alternative to a child binding; never coerce one topology into the other."""

    @model_validator(mode="after")
    def check_runtime_mapping(self) -> SingleRootBinding:
        task, session, grant, attempt = (
            self.task,
            self.session,
            self.grant,
            self.attempt,
        )
        if (
            self.source.teammate_id != self.teammate.teammate_id
            or self.teammate.role != "coder"
            or (session.profile_id, session.profile_version) != ("coder_v1", "coder_v1")
            or (self.teammate.profile_id, self.teammate.profile_version)
            != ("coder_v1", "coder_v1")
            or not (task.run_id == session.run_id == grant.run_id == self.run.run_id)
            or task.task_id != self.run.root_task_id
            or task.parent_task_id is not None
            or session.depth != 0
            or session.parent_agent_id is not None
            or grant.parent_grant_id is not None
            or grant.issuer_id != self.run.owner_id
            or grant.delegable_subset != ScopeRequest()
            or grant.subject_id != session.agent_id
            or task.assignee != session.session_id
            or task.grant_id != session.grant_id
            or task.grant_id != grant.grant_id
            or grant.project_id != self.run.project_id
            or grant.policy_version != self.run.policy_version
            or (attempt.task_id, attempt.session_id, attempt.generation)
            != (task.task_id, session.session_id, task.current_generation)
        ):
            raise ValueError(
                "The admitted single worker must be the non-delegating Coder root."
            )
        return self


class SingleRootProjection(WorkspaceProjection):
    # ContractModel revalidates nested records. Preserve the narrow root
    # validator for every copy; do not bypass the frozen child model's checks.
    binding: SingleRootBinding


def project_single(
    binding: SingleRootBinding,
    *,
    host: WorkspaceContextHost,
    source: ThreadMessageRef,
    observation_ids: tuple[OperationId, ...],
) -> SingleRootProjection:
    """Same frozen source and safe observation previews as the first fixed Coder.

    This pilot does not resume against a changed objective or accept private
    files/notes. New messages/work items enter through the ordinary workspace.
    """
    if (
        source.input_revision != binding.source.input_revision
        or binding.source.input_artifact_ids
        or len(observation_ids) > 128
        or len(set(observation_ids)) != len(observation_ids)
    ):
        raise TurnFailure("single_root_frozen_inputs_required")
    try:
        if host.authorize_context(binding) is not True:
            raise TurnFailure("context_unauthorized")
        message = host.resolve_message(binding, source)
        if (
            not isinstance(message, Message)
            or message.message_id != source.message_id
            or message.run_id != binding.run.run_id
            or message.task_id != binding.task.task_id
            or message.sender_kind != "human"
            or message.type != "human_request"
            or message.channel_id not in binding.grant.permitted_channels
            or message.artifact_ids
            or not {binding.session.agent_id, binding.session.session_id}.intersection(
                message.recipient_ids
            )
            or (
                message.expires_at is not None
                and message.expires_at <= datetime.now(UTC)
            )
        ):
            raise TurnFailure("message_scope_mismatch")
        observations = []
        for op_id in observation_ids:
            observed = host.resolve_observation(binding, op_id)
            if (
                not isinstance(observed, OperationObservation)
                or observed.operation_id != op_id
            ):
                raise TurnFailure("authorized_observation_unavailable")
            observations.append(
                Observation(
                    operation_id=op_id,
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
        objective = encode_turn_data(
            {
                "context_version": WORKSPACE_CONTEXT_VERSION,
                "objective": binding.task.objective,
                "acceptance_criteria": binding.task.acceptance_criteria,
                "thread_input_revision": source.input_revision,
                "thread_messages": [
                    {
                        "message_id": source.message_id,
                        "sender_id": message.sender_id,
                        "sender_kind": message.sender_kind,
                        "input_revision": source.input_revision,
                        "body": message.body[:512],
                    }
                ],
            }
        )
        assignment = TaskContext(
            session_id=binding.session.session_id,
            objective=objective,
            profile_id=binding.session.profile_id,
            profile_version=binding.session.profile_version,
            input_artifact_ids=(),
        )
        return SingleRootProjection(
            binding=binding,
            context=project_context(assignment, {}, tuple(observations)),
            observation_ids=observation_ids,
            messages=(
                MessageProvenance(
                    source=source,
                    message_sha256=hashlib.sha256(
                        message.model_dump_json().encode()
                    ).hexdigest(),
                    included=True,
                    truncated=len(message.body) > 512,
                ),
            ),
        )
    except TurnFailure:
        raise
    except Exception:  # noqa: BLE001 - never leak private host resolver errors.
        raise TurnFailure("context_resolution_unavailable") from None
