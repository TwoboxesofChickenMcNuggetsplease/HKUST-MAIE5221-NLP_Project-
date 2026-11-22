"""Run one authorized workspace turn with the frozen, single-request Action."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol

from pydantic import Field, model_validator

from macp.adapters.fake import FakeProvider
from macp.adapters.provider_usage import (
    ModelRequestRecord,
    RequestIdentity,
    TurnFailure,
)
from macp.agents.decisions import DecisionValidator
from macp.agents.evo_backend import build_agent
from macp.agents.retry_policy import RetryPlan, plan_retry
from macp.contracts.decisions import ReportResultDecision, TurnDecision
from macp.contracts.domain import ContractModel, NonNegativeInt, Sha256
from macp.workspace.context_adapter import MessageProvenance
from macp.workspace.corrections import (
    ThreadInputHost,
    TurnInputs,
    current_revision,
    project_turn_inputs,
)
from macp.workspace.notes import MAX_ACTIVE_NOTES, NoteReference, TeammateNotes
from macp.workspace.review import (
    ReviewDecisionValidator,
    ReviewEvidence,
    ReviewReport,
    RevisionPair,
)
from macp.workspace.teammates import TeammateBinding
from macp.workspace.turn_context import action_context_budget


class WorkspaceTurnHost(ThreadInputHost, Protocol):
    def authorize_workspace_turn(
        self,
        inputs: TurnInputs,
        identity: RequestIdentity,
        turn_index: int,
        retry: RetryPlan | None,
        phase: Literal["request", "result"],
    ) -> bool:
        """Check durable admission, budget, candidate release, revision and grants."""
        ...


class TurnReceipt(ContractModel):
    """Persist before scheduling further work; no model-generated trust fields."""

    identity: RequestIdentity
    turn_index: NonNegativeInt
    input_revision: NonNegativeInt
    corrections: tuple[MessageProvenance, ...]
    notes_version: NonNegativeInt | None
    notes_sha256: Sha256 | None
    error_code: str | None
    model_request: ModelRequestRecord | None
    retry: RetryPlan | None
    # Empty means a request sent no notes; None means no attempt or legacy evidence.
    included_notes: tuple[NoteReference, ...] | None = Field(
        default=None, max_length=MAX_ACTIVE_NOTES
    )

    @model_validator(mode="after")
    def _check_receipt(self) -> TurnReceipt:
        if (
            (self.notes_version is None) != (self.notes_sha256 is None)
            or (
                self.model_request is not None
                and self.model_request.identity != self.identity
            )
            or (
                self.retry is not None
                and not self.retry.matches(self.identity, self.turn_index)
            )
        ):
            raise ValueError("Receipt metadata does not match the admitted turn.")
        if self.included_notes is not None:
            ids = tuple(note.note_id for note in self.included_notes)
            if (
                self.model_request is None
                or not self.model_request.request_attempts
                or (self.included_notes and self.notes_sha256 is None)
                or ids != tuple(sorted(set(ids)))
            ):
                raise ValueError(
                    "Receipt note projection does not match a model attempt."
                )
        return self

    def follow_up(
        self, *, transport_confirmed_transient: bool = False
    ) -> RetryPlan | None:
        return plan_retry(
            self.model_request,
            error_code=self.error_code,
            turn_index=self.turn_index,
            prior_retry=self.retry,
            transport_confirmed_transient=transport_confirmed_transient,
        )


@dataclass(frozen=True)
class WorkspaceTurn:
    inputs: TurnInputs
    receipt: TurnReceipt
    decision: TurnDecision | None

    def review_report(self) -> ReviewReport:
        if self.inputs.review is None or not isinstance(
            self.decision, ReportResultDecision
        ):
            raise TurnFailure("review_report_unavailable")
        return ReviewReport(
            evidence=self.inputs.review,
            decision=self.decision,
            request=self.receipt.identity,
        )


class WorkspaceTurnRunner:
    """Project a fresh view per turn; never dispatch tools, retries or revisions.

    The host must already have a reserved turn, verify release/authority at the
    callbacks, and persist the result before effects. On restart supply the
    persisted turn receipts for this assignment; local replay checks do not
    replace durable admission or reconcile an in-flight request.
    """

    def __init__(
        self,
        binding: TeammateBinding,
        validator: DecisionValidator,
        provider: FakeProvider,
        *,
        host: WorkspaceTurnHost,
        notes: TeammateNotes | None = None,
        review: ReviewEvidence | None = None,
        rework: RevisionPair | None = None,
        history: tuple[TurnReceipt, ...] = (),
    ) -> None:
        if binding.run.provider != "fake" or not isinstance(provider, FakeProvider):
            raise TurnFailure("unsupported_provider")
        if validator.context.run_policy_version != binding.run.policy_version:
            raise TurnFailure("worker_policy_mismatch")
        if not set(binding.source.input_artifact_ids).issubset(
            validator.visible_reference_ids
        ):
            raise TurnFailure("context_scope_mismatch")
        if (binding.teammate.role == "reviewer") != (review is not None) or (
            review is not None and binding != review.pair.reviewer
        ):
            raise TurnFailure("review_binding_mismatch")
        self.binding = binding
        self.provider = provider
        self._validator = (
            ReviewDecisionValidator(validator, review) if review else validator
        )
        if rework is not None and binding != rework.pair.coder:
            raise TurnFailure("rework_binding_mismatch")
        self._host, self._notes, self._review, self._rework = (
            host,
            notes,
            review,
            rework,
        )
        self._history: list[TurnReceipt] = []
        self._request_ids: set[str] = set()
        self._reservation_ids: set[str] = set()
        self._in_flight = False
        for item in history:
            self._check_admission(item.identity, item.turn_index, item.retry)
            if item.input_revision < self._last_revision:
                raise TurnFailure("turn_history_revision_mismatch")
            self._remember(item)

    @property
    def receipts(self) -> tuple[TurnReceipt, ...]:
        return tuple(self._history)

    @property
    def _last_revision(self) -> int:
        return (
            self._history[-1].input_revision
            if self._history
            else self.binding.source.input_revision
        )

    def _remember(self, receipt: TurnReceipt) -> None:
        self._history.append(receipt)
        self._request_ids.add(receipt.identity.request_id)
        self._reservation_ids.add(receipt.identity.budget_reservation_id)

    def _check_admission(
        self,
        identity: RequestIdentity,
        turn_index: int,
        retry: RetryPlan | None,
    ) -> None:
        binding = self.binding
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
        if type(turn_index) is not int or turn_index != len(self._history):
            raise TurnFailure("unexpected_turn_index")
        if turn_index >= binding.run.budget.max_model_calls:
            raise TurnFailure("turn_budget_exhausted")
        if (
            identity.request_id in self._request_ids
            or identity.budget_reservation_id in self._reservation_ids
        ):
            raise TurnFailure("turn_identity_reused")
        previous = self._history[-1] if self._history else None
        if retry is not None:
            if (
                previous is None
                or not retry.matches(identity, turn_index)
                or retry
                != previous.follow_up(
                    transport_confirmed_transient=retry.kind == "transport_retry",
                )
            ):
                raise TurnFailure("retry_not_admissible")
        elif previous is not None and previous.error_code not in (
            None,
            "stale_thread_inputs",
        ):
            raise TurnFailure("previous_turn_failed")

    def _runnable_deadline(self) -> datetime:
        binding = self.binding
        lease = binding.attempt.lease_expires_at
        if (
            binding.run.state != "active"
            or binding.task.state != "running"
            or binding.session.state != "active"
            or binding.attempt.state != "running"
            or binding.grant.revocation_state != "active"
            or lease is None
        ):
            raise TurnFailure("worker_not_runnable")
        deadline = min(binding.run.wall_deadline_at, binding.grant.expires_at, lease)
        if deadline <= datetime.now(UTC):
            raise TurnFailure("worker_not_runnable")
        return deadline

    def _authorize(
        self,
        inputs: TurnInputs,
        identity: RequestIdentity,
        turn_index: int,
        retry: RetryPlan | None,
        phase: Literal["request", "result"],
    ) -> float:
        deadline = self._runnable_deadline()
        if current_revision(self._host, self.binding) != inputs.input_revision:
            raise TurnFailure("stale_thread_inputs")
        try:
            allowed = self._host.authorize_workspace_turn(
                inputs, identity, turn_index, retry, phase
            )
        except Exception:  # noqa: BLE001 - fail closed on host authority outages.
            raise TurnFailure("turn_authorization_unavailable") from None
        if allowed is not True:
            raise TurnFailure("turn_unauthorized")
        if current_revision(self._host, self.binding) != inputs.input_revision:
            raise TurnFailure("stale_thread_inputs")
        remaining = (deadline - datetime.now(UTC)).total_seconds()
        if remaining <= 0:
            raise TurnFailure("worker_not_runnable")
        return remaining

    async def run_turn(
        self,
        identity: RequestIdentity,
        *,
        turn_index: int,
        retry: RetryPlan | None = None,
        timeout_seconds: float = 30.0,
    ) -> WorkspaceTurn:
        if self._in_flight:
            raise TurnFailure("turn_already_running")
        if type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds <= 300:
            raise TurnFailure("invalid_turn_timeout")
        self._check_admission(identity, turn_index, retry)
        self._runnable_deadline()
        inputs = project_turn_inputs(
            self.binding,
            host=self._host,
            review=self._review,
            rework=self._rework,
            notes=self._notes,
            retry=retry,
            after_revision=self._last_revision,
            action_context_budget=action_context_budget(self._validator),
        )
        agent = build_agent(
            inputs.projection.context.assignment, self.provider, self._validator
        )
        action = agent.get_action("DurableTurnAction")
        remaining = self._authorize(inputs, identity, turn_index, retry, "request")
        self._in_flight = True
        error_code, decision = None, None
        try:
            message = await asyncio.wait_for(
                agent.async_execute(
                    action_name="DurableTurnAction",
                    action_input_data={
                        "context": inputs.projection.context,
                        "identity": identity,
                    },
                ),
                timeout=min(timeout_seconds, remaining),
            )
            self._authorize(inputs, identity, turn_index, retry, "result")
            decision = message.content
        except asyncio.CancelledError:
            error_code = "cancelled"
            raise
        except TimeoutError:
            error_code = "model_timeout"
        except TurnFailure as exc:
            error_code = exc.code
        except Exception:  # noqa: BLE001 - worker failures stay bounded and undispatched.
            error_code = "worker_error"
        finally:
            self._in_flight = False
            requested = action.request_records[0] if action.request_records else None
            attempted = requested is not None and requested.request_attempts > 0
            receipt = TurnReceipt(
                identity=identity,
                turn_index=turn_index,
                input_revision=inputs.input_revision,
                corrections=inputs.corrections if attempted else (),
                notes_version=inputs.notes.version
                if inputs.notes is not None
                else None,
                notes_sha256=inputs.notes.content_hash
                if inputs.notes is not None
                else None,
                error_code=error_code,
                model_request=requested,
                retry=retry,
                included_notes=inputs.included_notes if attempted else None,
            )
            self._remember(receipt)
        return WorkspaceTurn(inputs, receipt, decision)
