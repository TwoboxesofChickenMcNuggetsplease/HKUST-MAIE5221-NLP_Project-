"""Run one host-admitted Coder turn and return an undispatched proposal."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from macp.adapters.fake import FakeProvider
from macp.adapters.provider_usage import (
    ModelRequestRecord,
    RequestIdentity,
    TurnFailure,
)
from macp.agents.decisions import DecisionValidator
from macp.agents.evo_backend import build_agent
from macp.contracts.decisions import TurnDecision
from macp.workspace.context_adapter import WorkspaceProjection
from macp.workspace.teammates import TeammateBinding

TurnAuthorizer = Callable[
    [TeammateBinding, RequestIdentity, int, Literal["request", "result"]], bool
]


@dataclass(frozen=True)
class WorkerTurn:
    """Host persistence input; validation is separate from dispatch/acceptance."""

    binding: TeammateBinding
    turn_index: int
    identity: RequestIdentity
    projection: WorkspaceProjection
    decision: TurnDecision | None
    error_code: str | None
    request_record: ModelRequestRecord | None
    prompt: str | None = None


class SingleTurnRunner:
    """Compose the frozen Agent/Action; own no scheduler, tools or retries.

    The host must validate/reserve a durable turn before authorization and
    persist the returned proposal before dispatch, rechecking current authority.
    Local duplicate guards do not replace those durable host responsibilities.
    """

    def __init__(
        self,
        binding: TeammateBinding,
        projection: WorkspaceProjection,
        provider: FakeProvider,
        validator: DecisionValidator,
    ) -> None:
        if binding.teammate.role != "coder":
            raise TurnFailure("reviewer_execution_deferred")
        if binding.run.provider != "fake" or not isinstance(provider, FakeProvider):
            raise TurnFailure("unsupported_provider")
        if projection.binding != binding:
            raise TurnFailure("projection_binding_mismatch")
        if validator.context.run_policy_version != binding.run.policy_version:
            raise TurnFailure("worker_policy_mismatch")
        if not set(binding.source.input_artifact_ids).issubset(
            validator.visible_reference_ids
        ):
            raise TurnFailure("context_scope_mismatch")
        self.binding = binding
        self.provider = provider
        self.agent = build_agent(projection.context.assignment, provider, validator)
        self._action = self.agent.get_action("DurableTurnAction")
        self._records: list[WorkerTurn] = []
        self._next_turn = 0
        self._in_flight = False

    @property
    def turns(self) -> tuple[WorkerTurn, ...]:
        return tuple(self._records)

    @property
    def request_records(self) -> tuple[ModelRequestRecord, ...]:
        return self._action.request_records

    def _authorize(
        self,
        identity: RequestIdentity,
        turn_index: int,
        authorize: TurnAuthorizer,
        phase: Literal["request", "result"],
    ) -> None:
        binding = self.binding
        now = datetime.now(UTC)
        if (
            binding.run.state != "active"
            or binding.task.state != "running"
            or binding.session.state != "active"
            or binding.attempt.state != "running"
            or binding.grant.revocation_state != "active"
            or binding.grant.expires_at <= now
            or binding.run.wall_deadline_at <= now
            or binding.attempt.lease_expires_at is None
            or binding.attempt.lease_expires_at <= now
        ):
            raise TurnFailure("worker_not_runnable")
        if (
            identity.run_id,
            identity.task_id,
            identity.attempt_id,
            identity.session_id,
            identity.agent_id,
            identity.generation,
        ) != (
            binding.run.run_id,
            binding.task.task_id,
            binding.attempt.attempt_id,
            binding.session.session_id,
            binding.session.agent_id,
            binding.task.current_generation,
        ):
            raise TurnFailure("request_binding_mismatch")
        try:
            permitted = authorize(binding, identity, turn_index, phase)
        except Exception:  # noqa: BLE001 - authority outages fail closed.
            raise TurnFailure("turn_authorization_unavailable") from None
        if permitted is not True:
            raise TurnFailure("turn_unauthorized")

    async def run_turn(
        self,
        projection: WorkspaceProjection,
        identity: RequestIdentity,
        *,
        turn_index: int,
        authorize: TurnAuthorizer,
        timeout_seconds: float = 30.0,
    ) -> WorkerTurn:
        """Return typed failures, preserving cancellation and consumed attempts."""
        if self._in_flight:
            raise TurnFailure("turn_already_running")
        if type(turn_index) is not int or turn_index != self._next_turn:
            raise TurnFailure("unexpected_turn_index")
        if projection.binding != self.binding:
            raise TurnFailure("projection_binding_mismatch")
        if (
            type(timeout_seconds) not in (int, float)
            or not math.isfinite(timeout_seconds)
            or not 0 < timeout_seconds <= 300
        ):
            raise TurnFailure("invalid_turn_timeout")
        self._authorize(identity, turn_index, authorize, "request")
        self._in_flight = True
        self._next_turn += 1
        before = len(self.request_records)
        decision, error_code, prompt = None, None, None
        try:
            deadline = min(
                self.binding.run.wall_deadline_at,
                self.binding.grant.expires_at,
                self.binding.attempt.lease_expires_at,
            )
            timeout = min(
                timeout_seconds, (deadline - datetime.now(UTC)).total_seconds()
            )
            message = await asyncio.wait_for(
                self.agent.async_execute(
                    action_name="DurableTurnAction",
                    action_input_data={
                        "context": projection.context,
                        "identity": identity,
                    },
                ),
                timeout=max(0.0, timeout),
            )
            prompt = message.prompt
            self._authorize(identity, turn_index, authorize, "result")
            decision = message.content
        except asyncio.CancelledError:
            error_code = "cancelled"
            raise
        except TimeoutError:
            error_code = "model_timeout"
        except TurnFailure as exc:
            error_code = exc.code
        except Exception:  # noqa: BLE001 - a worker failure must not stop the host.
            error_code = "worker_error"
        finally:
            self._in_flight = False
            records = self.request_records[before:]
            outcome = WorkerTurn(
                binding=self.binding,
                turn_index=turn_index,
                identity=identity,
                projection=projection,
                decision=decision,
                error_code=error_code,
                request_record=records[0] if records else None,
                prompt=prompt,
            )
            self._records.append(outcome)
        return outcome
