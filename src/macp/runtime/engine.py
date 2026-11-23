"""Durable root/Coder admission and bounded, single-slot worker scheduling.

This module uses only public SQLiteStore/SQLiteTransaction methods. It owns no
filesystem executor: unavailable isolated tools fail closed. A useful worker
message is never promoted to a successful repair or delivery acceptance.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from queue import Empty, Queue
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from macp.adapters.fake import FakeProvider
from macp.adapters.provider_usage import RequestIdentity
from macp.agents.decisions import DecisionValidator
from macp.agents.runner import SingleTurnRunner, WorkerTurn
from macp.contracts.decisions import DecisionContext, OperationPolicy, TurnDecision
from macp.contracts.domain import (
    AgentSession,
    ArtifactRef,
    Attempt,
    BudgetRequest,
    BudgetReservation,
    ContractModel,
    Grant,
    Run,
    ScopeRequest,
    Sha256,
    Task,
    Usage,
    derive_operation_id,
)
from macp.contracts.handoff import HandoffResult, OperationObservation
from macp.contracts.messages import Message
from macp.contracts.ports import (
    ConsumptionReceipt,
    DomainEvent,
    ExecutionFence,
    IntakeReceipt,
    JobObservation,
    OperationIdentity,
    OperationReceipt,
    OutboxItem,
)
from macp.runtime.dispatch import ToolDispatchBlocked, ToolDispatcher, ToolRuntimeConfig
from macp.runtime.evidence import (
    CandidateEvidence,
    CodingStageRecord,
    EvidenceBlocked,
    EvidenceRuntimeConfig,
    EvidenceVerifier,
)
from macp.runtime.host_wait import poll_controls
from macp.runtime.publication import (
    ExportRecord,
    ExportRuntimeConfig,
    committed_exports,
)
from macp.storage.sqlite_store import (
    ConflictError,
    SQLiteStore,
    canonical_arguments_hash,
)
from macp.workspace.context_adapter import WorkspaceProjection
from macp.workspace.teammates import TeammateBinding

if TYPE_CHECKING:
    from macp.runtime.coder_proposals import CoderProposalHooks
    from macp.runtime.fixture_final import RootFinalRecord
    from macp.workspace.turns import TurnReceipt


class RuntimeBlocked(RuntimeError):
    """A bounded host failure; absent prerequisites never authorize fallback."""


def stable_id(prefix: str, key: str) -> str:
    """Derive replay-stable UUID4-shaped host IDs without exposing extension IDs."""
    digest = hashlib.sha256(f"macp-workspace-v1:{prefix}:{key}".encode()).digest()
    return f"{prefix}_{UUID(bytes=digest[:16], version=4).hex}"


@dataclass(frozen=True)
class RuntimeAdmission:
    """Public durable graph snapshot; refresh it before checking authority."""

    intake: IntakeReceipt
    run: Run
    root_task: Task
    root_session: AgentSession
    root_grant: Grant
    root_attempt: Attempt
    task: Task
    session: AgentSession
    grant: Grant
    attempt: Attempt
    allocation: BudgetReservation | None
    reviewer_task_id: str | None = None
    reviewer_agent_id: str | None = None
    round_index: int = 0

    @property
    def single_root(self) -> bool:
        """The worker aliases the admitted root; there is no child or child hold."""
        return self.task.task_id == self.root_task.task_id

    @property
    def handoff_target(self) -> tuple[str, str]:
        return (self.reviewer_task_id or self.root_task.task_id,
                self.reviewer_agent_id or self.root_session.agent_id)

    @property
    def sequence_offset(self) -> int:
        # v1 event sequences are unique per run, not per task.
        return 10_000 * self.round_index


class AdmissionInput(ContractModel):
    """Authenticated host input; callers must not accept this from model text."""

    project_id: str
    owner_id: str
    intake_key: str
    request_hash: str
    objective: str
    acceptance_criteria: tuple[str, ...]
    budget: BudgetRequest
    deadline_at: datetime
    active_deadline_seconds: int = 600
    profile_id: str = "coder_v1"
    profile_version: str = "coder_v1"
    workflow_fingerprint: Sha256 | None = None


class RuntimeController:
    """One synchronous writer and one in-flight model request per host.

    The existing v1 OS writer lock excludes other hosts. Model work runs outside
    transactions on a helper thread; authorization is marshalled back to the
    owner thread before and after the request. Waiting coordinators use no slot.
    Restarted requests with uncertain usage are not silently attempted again.
    """

    def __init__(
        self,
        store: SQLiteStore,
        *,
        tools: ToolRuntimeConfig | None = None,
        evidence: EvidenceRuntimeConfig | None = None,
        exports: ExportRuntimeConfig | None = None,
        proposals: CoderProposalHooks | None = None,
    ) -> None:
        self.store = store
        self.tools = tools
        self.evidence = evidence
        self.exports = exports
        if proposals is not None and (tools is None or evidence is None or exports is None):
            raise ValueError("Coder publication requires explicit tool, export and evidence policies.")
        self.proposals = proposals
        self._policy_fingerprints: dict[str, str] = {}
        self.host_id = f"host_{uuid4().hex}"
        self._continued_leases: dict[str, str] = {}
        self.observed_supersession: Callable[[RuntimeAdmission], bool] = lambda _graph: False
        self.cleanup_model_receipts: Callable[[RuntimeAdmission, Attempt], tuple[TurnReceipt, ...]] = (
            lambda _graph, _attempt: ()
        )
        self._workers: dict[str, SingleTurnRunner] = {}
        self._validators: dict[str, DecisionValidator] = {}
        self._receipts: dict[str, IntakeReceipt] = {}
        self._owner_authorize: Callable[[], bool] = lambda: False
        self._model_active = False
        self._model_run_id: str | None = None
        self.max_observed_model_concurrency = 0
        self.fixed_review = False  # Enabled only by the fingerprinted fixture composition.
        self.single_root = False
        self.review_planned_calls = 14

    def execution_host(self, run_id: str) -> str:
        """A recovered logical lease applies only to the explicitly reconciled Run."""
        return self._continued_leases.get(run_id, self.host_id)

    @staticmethod
    def _key(project_id: str, owner_id: str, intake_key: str) -> str:
        return json.dumps((project_id, owner_id, intake_key), separators=(",", ":"))

    def _policy_fingerprint(self) -> str:
        values = {
            "tools": None if self.tools is None else self.tools.fingerprint(),
            "evidence": None if self.evidence is None else self.evidence.fingerprint(),
        }
        if self.exports is not None:
            values["exports"] = self.exports.fingerprint()
        if self.proposals is not None:
            values["proposals"] = self.proposals.fingerprint()
        if self.single_root:
            values["topology"] = "single_root_v1"
        return canonical_arguments_hash(values)

    def admission_fingerprint(self, inputs: AdmissionInput) -> str:
        """Pin opt-in host policies without changing default admission hashes."""
        values = inputs.model_dump(mode="json", exclude_none=True)
        if self.tools is not None:
            values["tool_runtime"] = self.tools.fingerprint()
        if self.evidence is not None:
            values["evidence_runtime"] = self.evidence.fingerprint()
        if self.exports is not None:
            values["export_runtime"] = self.exports.fingerprint()
        if self.proposals is not None:
            values["proposal_runtime"] = self.proposals.fingerprint()
        if self.single_root:
            values["topology"] = "single_root_v1"
        return canonical_arguments_hash(values)

    def _policy_unchanged(self, receipt: IntakeReceipt) -> bool:
        return (
            self._policy_fingerprints.get(receipt.run_id) == self._policy_fingerprint()
        )

    def admit(self, inputs: AdmissionInput) -> RuntimeAdmission:
        """Admit the same root once and create only the selected execution graph.

        The root intake and child graph are separate recoverable transactions.
        No dispatch occurs here. IDs, budgets and wall deadlines are fixed by the
        workspace command, so a crash cannot mint another root or reset budget.
        """
        if self.single_root and (
            self.fixed_review or (inputs.profile_id, inputs.profile_version) != ("coder_v1", "coder_v1")
        ):
            raise RuntimeBlocked("single_root_requires_only_coder")
        if (
            inputs.deadline_at.tzinfo is None
            or inputs.deadline_at.utcoffset().total_seconds() != 0
        ):
            raise ValueError("Admission requires an explicit UTC deadline.")
        key = self._key(inputs.project_id, inputs.owner_id, inputs.intake_key)
        if (
            type(inputs.active_deadline_seconds) is not int
            or not 1 <= inputs.active_deadline_seconds <= 3600
        ):
            raise ValueError("The admitted deadline duration must be 1..3600 seconds.")
        fingerprint = self.admission_fingerprint(inputs)
        with self.store.transaction() as tx:
            previous = tx.find_intake(
                inputs.project_id, inputs.owner_id, inputs.intake_key
            )
        if previous is not None:
            if previous.request_hash != fingerprint:
                raise ConflictError("The intake key cannot change its payload.")
            with self.store.transaction() as tx:
                admitted = tx.get_run(previous.run_id)
                root = tx.get_task(previous.root_task_id)
            if admitted is None or root is None:
                raise RuntimeBlocked("intake_graph_unavailable")
            if (
                admitted.budget != inputs.budget
                or admitted.wall_deadline_at != inputs.deadline_at
                or root.objective != inputs.objective
                or root.acceptance_criteria != inputs.acceptance_criteria
            ):
                raise ConflictError(
                    "Replay cannot reset admitted limits or requirements."
                )
        elif inputs.deadline_at <= datetime.now(UTC):
            raise RuntimeBlocked("command_deadline_expired")

        run_id = stable_id("run", key)
        root_task_id = stable_id("task", key + ":root")
        root_agent_id = stable_id("agent", key + ":root")
        root_session_id = stable_id("session", key + ":root")
        root_grant_id = stable_id("grant", key + ":root")
        child_key = key + ":coder"
        channel = stable_id("channel", child_key)
        resource = stable_id("resource", child_key)
        scope = ScopeRequest(
            tool_capabilities=() if self.tools is None else self.tools.capabilities,
            readable_resources=(resource,),
            writable_resources=(resource,),
            permitted_channels=(channel,),
        )
        run = Run(
            run_id=run_id,
            owner_id=inputs.owner_id,
            project_id=inputs.project_id,
            root_task_id=root_task_id,
            policy_version="mvp_policy_v1",
            provider="fake",
            provider_config_version=(
                "fake_v1" if inputs.workflow_fingerprint is None
                else "script_" + inputs.workflow_fingerprint
            ),
            active_deadline_seconds=inputs.active_deadline_seconds,
            wall_deadline_at=inputs.deadline_at,
            root_ledger_id=stable_id("ledger", key),
            budget=inputs.budget,
        )
        root_scope = scope
        if self.fixed_review:
            root_scope = scope.model_copy(update={
                "readable_resources": (resource, stable_id("resource", key + ":rework_coder")),
                "writable_resources": (resource, stable_id("resource", key + ":rework_coder")),
                "permitted_channels": (channel, *(stable_id("channel", key + ":" + role)
                    for role in ("reviewer", "rework_coder", "rework_reviewer"))),
            })
        root_grant = Grant(
            grant_id=root_grant_id,
            issuer_id=inputs.owner_id,
            subject_id=root_agent_id,
            project_id=run.project_id,
            run_id=run_id,
            **root_scope.model_dump(),
            delegable_subset=ScopeRequest() if self.single_root else root_scope,
            expires_at=inputs.deadline_at,
            policy_version=run.policy_version,
        )
        root_session = AgentSession(
            session_id=root_session_id,
            agent_id=root_agent_id,
            profile_id=inputs.profile_id if self.single_root else "coordinator_v1",
            profile_version=inputs.profile_version if self.single_root else "coordinator_v1",
            run_id=run_id,
            parent_agent_id=None,
            depth=0,
            grant_id=root_grant_id,
        )
        root_task = Task(
            task_id=root_task_id,
            run_id=run_id,
            parent_task_id=None,
            objective=inputs.objective,
            acceptance_criteria=inputs.acceptance_criteria,
            assignee=root_session_id,
            grant_id=root_grant_id,
        )
        intake = IntakeReceipt(
            project_id=inputs.project_id,
            owner_id=inputs.owner_id,
            client_request_id=inputs.intake_key,
            request_hash=fingerprint,
            run_id=run_id,
            root_task_id=root_task_id,
        )
        receipt = self.store.admit_intake(
            intake,
            run=run,
            task=root_task,
            session=root_session,
            grant=root_grant,
            source="workspace_v1",
            external_event_id=hashlib.sha256(key.encode()).hexdigest(),
        )
        if (receipt.run_id, receipt.root_task_id) != (run_id, root_task_id):
            raise RuntimeBlocked("intake_identity_conflict")
        root_attempt = Attempt(
            attempt_id=stable_id("attempt", key + ":root"),
            task_id=root_task_id,
            session_id=root_session_id,
            generation=0,
        )
        if self.single_root:
            with self.store.transaction() as tx:
                if tx.get_attempt(root_attempt.attempt_id) is None:
                    tx.put_attempt(root_attempt, self.fence(root_attempt))
            self.register(receipt)
            return self.load(receipt)
        child_task_id = stable_id("task", child_key)
        with self.store.transaction() as tx:
            if tx.get_task(child_task_id) is None:
                live_run, live_root = tx.get_run(run_id), tx.get_task(root_task_id)
                if live_run.state != "active" or live_root.state != "queued":
                    raise RuntimeBlocked("superseded_intake_cannot_add_child")
                child_grant = Grant(
                    grant_id=stable_id("grant", child_key),
                    parent_grant_id=root_grant_id,
                    issuer_id=root_agent_id,
                    subject_id=stable_id("agent", child_key),
                    project_id=run.project_id,
                    run_id=run_id,
                    **scope.model_dump(),
                    delegable_subset=ScopeRequest(),
                    expires_at=inputs.deadline_at,
                    policy_version=run.policy_version,
                )
                child_session = AgentSession(
                    session_id=stable_id("session", child_key),
                    agent_id=child_grant.subject_id,
                    profile_id=inputs.profile_id,
                    profile_version=inputs.profile_version,
                    run_id=run_id,
                    parent_agent_id=root_agent_id,
                    depth=1,
                    grant_id=child_grant.grant_id,
                )
                child_task = Task(
                    task_id=child_task_id,
                    run_id=run_id,
                    parent_task_id=root_task_id,
                    objective=inputs.objective,
                    acceptance_criteria=inputs.acceptance_criteria,
                    assignee=child_session.session_id,
                    grant_id=child_grant.grant_id,
                )
                child_attempt = Attempt(
                    attempt_id=stable_id("attempt", child_key),
                    task_id=child_task_id,
                    session_id=child_session.session_id,
                    generation=0,
                )
                tx.put_grant(child_grant)
                tx.put_session(child_session)
                tx.put_task(child_task, None, None)
                tx.put_attempt(root_attempt, self.fence(root_attempt))
                tx.put_attempt(child_attempt, self.fence(child_attempt))
                tx.put_reservation(
                    BudgetReservation(
                        reservation_id=stable_id("reservation", child_key),
                        root_ledger_id=run.root_ledger_id,
                        run_id=run_id,
                        task_id=child_task_id,
                        kind="child_allocation",
                        reserved_maximum=(self.coder_stage_budget(run, 0) if self.fixed_review else inputs.budget),
                        created_at=datetime.now(UTC),
                    )
                )
        self.register(receipt)
        return self.load(receipt)

    @staticmethod
    def stage_budget(run: Run, calls: int) -> BudgetRequest:
        count = min(calls, run.budget.max_model_calls, run.budget.max_tokens)
        return BudgetRequest(max_model_calls=count, max_tokens=count * max(
            1, run.budget.max_tokens // run.budget.max_model_calls))

    def coder_stage_budget(self, run: Run, index: int) -> BudgetRequest:
        """Permit one separately charged correction only out of genuine root headroom."""
        extra = max(0, min(run.budget.max_tokens, run.budget.max_model_calls) - self.review_planned_calls)
        return self.stage_budget(run, 6 + int(extra > index))

    def review_children(self, receipt: IntakeReceipt) -> tuple:
        """Discover all admitted siblings through the public, same-run graph."""
        from macp.runtime.review_stages import children

        return children(self, receipt)

    def load(self, receipt: IntakeReceipt, *, initial: bool = False) -> RuntimeAdmission:
        key = self._key(receipt.project_id, receipt.owner_id, receipt.client_request_id)
        with self.store.transaction() as tx:
            run = tx.get_run(receipt.run_id)
            root = tx.get_task(receipt.root_task_id)
            if self.single_root:
                if run is None or root is None or self.fixed_review:
                    raise RuntimeBlocked("single_root_graph_unavailable")
                session = tx.get_session(root.assignee)
                grant = tx.get_grant(root.grant_id)
                attempt = tx.get_attempt(stable_id("attempt", key + ":root"))
                if (session is None or grant is None or attempt is None
                    or session.profile_id != "coder_v1" or session.depth != 0
                    or root.parent_task_id is not None or root.task_id != run.root_task_id
                    or session.parent_agent_id is not None or grant.parent_grant_id is not None
                    or grant.delegable_subset != ScopeRequest()
                    or tx.get_task(stable_id("task", key + ":coder")) is not None):
                    raise RuntimeBlocked("single_root_bindings_unavailable")
                return RuntimeAdmission(receipt, run, root, session, grant, attempt,
                                        root, session, grant, attempt, None)
            child_key = key + ":coder"
            round_index = 0
            if not initial and self.fixed_review and tx.get_task(stable_id("task", key + ":rework_coder")) is not None:
                child_key = key + ":rework_coder"
                round_index = 1
            task = tx.get_task(stable_id("task", child_key))
            if run is None or root is None or task is None:
                raise RuntimeBlocked("runtime_graph_unavailable")
            records = (
                tx.get_session(root.assignee),
                tx.get_grant(root.grant_id),
                tx.get_attempt(stable_id("attempt", key + ":root")),
                tx.get_session(task.assignee),
                tx.get_grant(task.grant_id),
                tx.get_attempt(stable_id("attempt", child_key)),
                tx.get_reservation(stable_id("reservation", child_key)),
            )
            reviewer = tx.get_task(stable_id("task", key + (":rework_reviewer" if round_index else ":reviewer"))) if self.fixed_review else None
            reviewer_session = tx.get_session(reviewer.assignee) if reviewer is not None else None
        if any(record is None for record in records):
            raise RuntimeBlocked("runtime_bindings_unavailable")
        return RuntimeAdmission(receipt, run, root, *records[:3], task, *records[3:],
                                reviewer.task_id if reviewer is not None else None,
                                reviewer_session.agent_id if reviewer_session is not None else None,
                                round_index)

    @staticmethod
    def fence(attempt: Attempt) -> ExecutionFence:
        return ExecutionFence(
            task_id=attempt.task_id,
            attempt_id=attempt.attempt_id,
            generation=attempt.generation,
        )

    def authorized(self, receipt: IntakeReceipt, *, runnable: bool = False) -> bool:
        """Read all current authority; any unavailable/expired binding denies."""
        try:
            graph = self.load(receipt)
            now = datetime.now(UTC)
            if graph.run.state != "active" or graph.run.wall_deadline_at <= now:
                return False
            for task, session, grant, attempt in (
                (
                    graph.root_task,
                    graph.root_session,
                    graph.root_grant,
                    graph.root_attempt,
                ),
                (graph.task, graph.session, graph.grant, graph.attempt),
            ):
                if (
                    task.state
                    in {"failed", "succeeded", "cancelled", "cancelling", "paused"}
                    or session.state == "ended"
                    or grant.revocation_state != "active"
                    or grant.expires_at <= now
                    or attempt.state == "ended"
                    or task.current_generation != attempt.generation
                    or task.assignee != session.session_id
                    or task.grant_id != grant.grant_id
                ):
                    return False
            return not runnable or (
                graph.task.state == "running"
                and graph.session.state == "active"
                and graph.attempt.state == "running"
                and graph.attempt.lease_owner == self.execution_host(receipt.run_id)
                and graph.attempt.lease_expires_at > now
                and not graph.attempt.active_job_ids
                and not graph.root_attempt.active_job_ids
            )
        except (ValueError, RuntimeError):
            return False

    def start(self, receipt: IntakeReceipt) -> RuntimeAdmission:
        """Lease the coding worker; only a distinct coordinator waits for a child."""
        if not self.authorized(receipt):
            raise RuntimeBlocked("runtime_authority_denied")
        graph = self.load(receipt)
        if (
            graph.attempt.active_job_ids
            or graph.root_attempt.active_job_ids
            or self._unresolved_operations(graph)
        ):
            raise RuntimeBlocked("unresolved_job_blocks_model")
        if graph.task.state == "running":
            if not self.authorized(receipt, runnable=True):
                raise RuntimeBlocked("prior_host_execution_requires_reconciliation")
            return graph
        if (
            graph.task.state == "queued"
            and (graph.single_root or graph.root_task.state == "waiting_for_children")
            and graph.attempt.state == "running"
            and graph.attempt.lease_owner == self.execution_host(receipt.run_id)
            and graph.attempt.lease_expires_at > datetime.now(UTC)
        ):
            with self.store.transaction() as tx:
                tx.put_task(
                    graph.task.model_copy(
                        update={"state": "running", "revision": graph.task.revision + 1}
                    ),
                    graph.task.revision,
                    self.fence(graph.attempt),
                )
                tx.put_session(graph.session.model_copy(update={"state": "active"}))
            return self.load(receipt)
        if graph.task.state != "queued" or graph.root_task.state != "queued":
            raise RuntimeBlocked("runtime_not_startable")
        with self.store.transaction() as tx:
            members = [(graph.task, graph.session, graph.attempt)]
            if not graph.single_root:
                members.insert(0, (graph.root_task, graph.root_session, graph.root_attempt))
            for task, session, attempt in members:
                tx.put_attempt(
                    attempt.model_copy(
                        update={
                            "state": "running",
                            "lease_owner": self.execution_host(receipt.run_id),
                            "lease_expires_at": graph.run.wall_deadline_at,
                        }
                    ),
                    self.fence(attempt),
                )
                tx.put_session(session.model_copy(update={"state": "active"}))
                tx.put_task(
                    task.model_copy(
                        update={"state": "running", "revision": task.revision + 1}
                    ),
                    task.revision,
                    self.fence(attempt),
                )
            if not graph.single_root:
                tx.put_task(
                    graph.root_task.model_copy(
                        update={"state": "waiting_for_children", "revision": graph.root_task.revision + 2}
                    ),
                    graph.root_task.revision + 1,
                    self.fence(graph.root_attempt),
                )
                tx.put_session(graph.root_session.model_copy(update={"state": "waiting"}))
        return self.load(receipt)

    def reserve_turn(
        self, receipt: IntakeReceipt, turn_index: int, *, correction_serial: int | None = None,
        observed_requests: int = 0,
    ) -> RequestIdentity:
        if not self.authorized(receipt, runnable=True):
            raise RuntimeBlocked("runtime_authority_denied")
        graph = self.load(receipt)
        expected = (
            0
            if graph.attempt.last_durable_turn is None
            else graph.attempt.last_durable_turn + 1
        )
        if turn_index != expected:
            raise RuntimeBlocked("turn_index_mismatch")
        tokens_per_request = max(1, graph.run.budget.max_tokens // graph.run.budget.max_model_calls)
        allocation = graph.run.budget if graph.single_root else graph.allocation.reserved_maximum
        # A superseded response consumes its reservation without producing a v1
        # effect slot. Include observed requests even when the slot did not advance.
        # The frozen ledger independently enforces this limit on the actual write.
        if max(turn_index, observed_requests) >= min(allocation.max_model_calls, allocation.max_tokens // tokens_per_request):
            if not self._unresolved_work(graph):
                self.fail_child(receipt, "model_budget_exhausted")
            raise RuntimeBlocked("model_budget_exhausted")
        key = graph.attempt.attempt_id + f":turn:{turn_index}"
        if correction_serial is not None:
            # The prior request was observed and charged but its obsolete decision
            # was never committed. Never reuse its external request/reservation.
            key += f":corrected:{correction_serial}"
        reservation_id = stable_id("reservation", key)
        with self.store.transaction() as tx:
            if tx.get_reservation(reservation_id) is not None:
                raise RuntimeBlocked("request_outcome_uncertain_no_replay")
            tx.put_reservation(
                BudgetReservation(
                    reservation_id=reservation_id,
                    parent_reservation_id=None if graph.single_root else graph.allocation.reservation_id,
                    root_ledger_id=graph.run.root_ledger_id,
                    run_id=graph.run.run_id,
                    task_id=graph.task.task_id,
                    attempt_id=graph.attempt.attempt_id,
                    generation=graph.attempt.generation,
                    request_id=stable_id("request", key),
                    kind="model_request",
                    reserved_maximum=BudgetRequest(
                        max_model_calls=1,
                        max_tokens=tokens_per_request,
                    ),
                    created_at=datetime.now(UTC),
                )
            )
        return RequestIdentity(
            run_id=graph.run.run_id,
            task_id=graph.task.task_id,
            attempt_id=graph.attempt.attempt_id,
            session_id=graph.session.session_id,
            agent_id=graph.session.agent_id,
            request_id=stable_id("request", key),
            generation=graph.attempt.generation,
            budget_reservation_id=reservation_id,
        )

    def run_fake_turn(
        self,
        binding: TeammateBinding,
        projection: WorkspaceProjection,
        response: str | Exception | Sequence[str | Exception] | None,
        *,
        authorize: Callable[[], bool],
        provider: FakeProvider | None = None,
        observe: Callable[[WorkerTurn, bool], None] | None = None,
        project_request: Callable[[WorkspaceProjection, DecisionValidator], WorkspaceProjection] | None = None,
        superseded: Callable[[], bool] = lambda: False,
        correction_serial: int | None = None,
        known_resume: bool = False,
        observed_requests: int = 0,
    ) -> WorkerTurn:
        """Run the existing B worker once with durable usage/reservation records.

        Schemas are advertised only through explicit host ToolRuntimeConfig. The
        default has no executor, handlers or host fallback. This remains offline
        orchestration, not RFT-05 acceptance or a successful repair claim. An
        explicitly admitted scripted workflow may supply a fresh session-local
        provider that resolves each next response using current observations.
        A pinned transcript and a scripted provider are mutually exclusive.
        """
        if self._model_active or not authorize():
            raise RuntimeBlocked("model_slot_or_authority_unavailable")
        receipt = self._receipt_for(binding)
        graph = self.load(receipt)
        index = (
            0
            if graph.attempt.last_durable_turn is None
            else graph.attempt.last_durable_turn + 1
        )
        worker = self._workers.get(binding.session.session_id)
        if known_resume:
            # Reconstruct only the one-turn Action after a separately reconciled
            # durable boundary. Never restore a provider's private queue or replay IO.
            worker = None
        if worker is None and index and not known_resume:
            raise RuntimeBlocked("worker_restart_resume_deferred")
        if provider is not None:
            if (
                not isinstance(provider, FakeProvider)
                or not graph.run.provider_config_version.startswith("script_")
                or getattr(provider, "workflow_fingerprint", None)
                != graph.run.provider_config_version.removeprefix("script_")
                or response is not None
                or (worker is not None and worker.provider is not provider)
                or (worker is None and provider.request_count != 0)
                or any(
                    other.provider is provider and other is not worker
                    for other in self._workers.values()
                )
            ):
                raise RuntimeBlocked("scripted_provider_mismatch")
        elif worker is None and graph.run.provider_config_version != "fake_v1":
            raise RuntimeBlocked("admitted_scripted_provider_required")
        if worker is not None and response is not None:
            raise RuntimeBlocked("fake_transcript_already_pinned")
        if worker is None and response is None and provider is None:
            raise RuntimeBlocked("fake_transcript_required")
        calls: Queue[tuple[Callable[[], bool], Future]] = Queue()

        def on_owner(action: Callable[[], bool]) -> bool:
            result: Future = Future()
            calls.put((action, result))
            return result.result()

        def check(*_args: object) -> bool:
            return on_owner(
                lambda: authorize() and self.authorized(receipt, runnable=True)
            )

        self._owner_authorize = check
        candidate = self.authorized_candidate(binding, authorize=authorize)
        candidate_refs = () if candidate is None else candidate.artifact_refs
        visible_base = (
            (candidate.base_snapshot.snapshot_id,)
            if self.proposals is not None and candidate is not None
            else ()
        )
        visible_checks = frozenset(projection.observation_ids).intersection(
            observation.operation_id for observation in self.operation_observations(receipt)
        )
        refs = frozenset(
            {
                graph.root_task.task_id,
                graph.root_session.agent_id,
                *graph.handoff_target,
                graph.run.owner_id,
                *graph.grant.permitted_channels,
                *graph.grant.readable_resources,
                *graph.grant.writable_resources,
                *visible_checks,
                *(value.artifact_id for value in candidate_refs),
                *visible_base,
            }
        )
        if worker is None:
            validator = DecisionValidator(
                context=DecisionContext(
                    policy=OperationPolicy(
                        version="mvp_policy_v1",
                        enabled_operations=(
                            "spawn_subagent",
                            "send_message",
                            "wait_for",
                            "call_tool",
                            "publish_artifact",
                            "submit_handoff",
                            "report_result",
                            "ask_human",
                        ),
                    ),
                    run_policy_version="mvp_policy_v1",
                    known_profile_ids=frozenset(),
                    known_reference_ids=refs,
                    known_capabilities=frozenset(graph.grant.tool_capabilities),
                    tool_argument_models={}
                    if self.tools is None
                    else self.tools.argument_models,
                    tool_reference_validators={}
                    if self.tools is None
                    else self.tools.reference_validators,
                    authorize=lambda decision: (
                        self._owner_authorize()
                        and self._decision_allowed(decision, graph)
                    ),
                ),
                visible_reference_ids=refs,
            )
        else:
            validator = self._validators[binding.session.session_id]
            validator.context = replace(validator.context, known_reference_ids=refs)
            validator.visible_reference_ids = refs
        # Host-only projection at the actual request boundary, with this turn's
        # exact advertised schemas/refs. A failed projection spends no model slot.
        if project_request is not None:
            projection = project_request(projection, validator)
        actual_projection = projection
        identity = self.reserve_turn(receipt, index, correction_serial=correction_serial, observed_requests=observed_requests)
        if worker is None:
            responses = (
                [response] if isinstance(response, (str, Exception)) else response
            )
            worker = SingleTurnRunner(
                binding, projection,
                FakeProvider(responses) if provider is None else provider, validator,
            )
            self._workers[binding.session.session_id] = worker
            self._validators[binding.session.session_id] = validator
        else:
            # The worker's original assignment stays immutable; live authorization
            # above checks current durable revisions, leases, grants and limits.
            projection = projection.model_copy(update={"binding": worker.binding})
        self._model_active = True
        self._model_run_id = receipt.run_id
        self.max_observed_model_concurrency = max(
            self.max_observed_model_concurrency, 1
        )
        started = datetime.now(UTC)
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(
                    lambda: asyncio.run(
                        worker.run_turn(
                            projection,
                            identity,
                            turn_index=len(worker.turns),
                            authorize=check,
                        )
                    )
                )
                while not future.done():
                    poll_controls()
                    try:
                        action, pending = calls.get(timeout=0.02)
                    except Empty:
                        continue
                    try:
                        pending.set_result(action())
                    except Exception:  # noqa: BLE001 - authorization fails closed.
                        pending.set_result(False)
                outcome = future.result()
        finally:
            self._model_active = False
            self._model_run_id = None
            self._owner_authorize = lambda: False
        finished = datetime.now(UTC)
        outcome = replace(outcome, binding=binding, projection=actual_projection, turn_index=index)
        stale = superseded()
        if stale:
            outcome = replace(outcome, decision=None, error_code="input_superseded")
        record = outcome.request_record
        with self.store.transaction() as tx:
            reservation = tx.get_reservation(identity.budget_reservation_id)
            if record is not None and record.request_attempts > 0:
                tx.record_usage(
                    Usage(
                        usage_id=stable_id("usage", identity.request_id),
                        run_id=identity.run_id,
                        task_id=identity.task_id,
                        attempt_id=identity.attempt_id,
                        session_id=identity.session_id,
                        agent_id=identity.agent_id,
                        generation=identity.generation,
                        request_id=identity.request_id,
                        request_attempt_index=0,
                        reservation_id=identity.budget_reservation_id,
                        provider="fake",
                        model=record.model,
                        started_at=started,
                        finished_at=finished,
                        duration_ms=max(
                            0, int((finished - started).total_seconds() * 1000)
                        ),
                        usage_source="unavailable",
                        error_code=outcome.error_code,
                    )
                )
            tx.put_reservation(reservation.model_copy(update={"state": "uncertain"}))
        if observe is not None:
            observe(outcome, stale)
        if (
            outcome.decision is not None
            and authorize()
            and self.authorized(receipt, runnable=True)
        ):
            self.commit_worker_turn(receipt, outcome, authorize=authorize)
        elif outcome.error_code and not stale:
            self.fail_child(receipt, outcome.error_code)
        return outcome

    def _decision_allowed(
        self, decision: TurnDecision, graph: RuntimeAdmission
    ) -> bool:
        if decision.kind == "send_message":
            return (
                decision.args.channel_id in graph.grant.permitted_channels
                and decision.args.recipient_ids == (graph.run.owner_id,)
                and decision.args.message_type == "status"
                and decision.args.correlation_id is None
                and not decision.args.artifact_ids
                and decision.args.reply_to is None
            )
        if decision.kind == "call_tool":
            return (
                self.tools is not None
                and self.tools.executor is not None
                and decision.args.tool_name in self.tools.argument_models
                and decision.args.tool_name in graph.grant.tool_capabilities
            )
        if decision.kind == "publish_artifact":
            return (
                self.proposals is not None
                and decision.args.artifact_kind == "patch"
                and decision.args.relative_path is None
                and bool(decision.args.text)
                and bool(decision.args.base_revision)
                and not decision.args.requested_acl
            )
        if decision.kind == "submit_handoff":
            return (
                not graph.single_root and self.proposals is not None
                and (decision.args.target_task_id, decision.args.target_agent_id) == graph.handoff_target
                and len(decision.args.artifact_ids) == len(decision.args.check_operation_ids) == 1
            )
        return decision.kind in {"ask_human", "report_result"}

    def _receipt_for(self, binding: TeammateBinding) -> IntakeReceipt:
        # A binding carries only authoritative Run IDs; derive the existing
        # intake key from the bridge, never search private v1 tables.
        receipt = getattr(self, "_receipts", {}).get(binding.run.run_id)
        if receipt is None:
            raise RuntimeBlocked("intake_receipt_not_registered")
        return receipt

    def register(self, receipt: IntakeReceipt) -> None:
        self._receipts[receipt.run_id] = receipt
        self._policy_fingerprints.setdefault(receipt.run_id, self._policy_fingerprint())

    def _live_binding(
        self, graph: RuntimeAdmission, binding: TeammateBinding
    ) -> TeammateBinding:
        if (
            binding.run.run_id != graph.run.run_id
            or binding.task.task_id != graph.task.task_id
            or binding.session.session_id != graph.session.session_id
            or binding.grant.grant_id != graph.grant.grant_id
            or binding.attempt.attempt_id != graph.attempt.attempt_id
            or binding.attempt.generation != graph.attempt.generation
        ):
            raise EvidenceBlocked("publication_binding_scope_mismatch")
        return binding.model_copy(
            update={
                "run": graph.run,
                "task": graph.task,
                "session": graph.session,
                "grant": graph.grant,
                "attempt": graph.attempt,
            }
        )

    def authorized_candidate(
        self, binding: TeammateBinding, *, authorize: Callable[[], bool]
    ) -> CandidateEvidence | None:
        """Expose a host-verified candidate, never model-supplied reference IDs."""
        if self.evidence is None:
            return None
        try:
            receipt = self._receipt_for(binding)
            if not self._policy_unchanged(receipt) or not self.authorized(receipt):
                return None
            graph = self.load(receipt)
            binding = self._live_binding(graph, binding)
            verifier = EvidenceVerifier(self, self.evidence)
            candidate = verifier.capture(binding, authorize=authorize)
            with self.store.transaction() as tx:
                if self.evidence is not verifier.config or not self._policy_unchanged(
                    receipt
                ):
                    return None
                if self.proposals is None:
                    verifier.recheck_artifacts(tx, graph, binding, candidate, authorize=authorize)
                else:
                    # A patch base or handoff target is visible only after the
                    # current, scoped execution check has actually settled.
                    verifier.recheck(tx, graph, binding, candidate, authorize=authorize)
            return candidate
        except (EvidenceBlocked, RuntimeBlocked, ValueError):
            return None

    def authorized_candidate_refs(
        self, binding: TeammateBinding, *, authorize: Callable[[], bool]
    ) -> tuple[ArtifactRef, ...]:
        candidate = self.authorized_candidate(binding, authorize=authorize)
        return () if candidate is None else candidate.artifact_refs

    def _unresolved_work(self, graph: RuntimeAdmission) -> bool:
        """Unknown execution is not clean simply because a deadline elapsed."""
        if (
            self._model_active
            or graph.attempt.active_job_ids
            or graph.root_attempt.active_job_ids
        ):
            return True
        index = (
            0
            if graph.attempt.last_durable_turn is None
            else graph.attempt.last_durable_turn + 1
        )
        with self.store.transaction() as tx:
            reservation = tx.get_reservation(
                stable_id("reservation", graph.attempt.attempt_id + f":turn:{index}")
            )
        if reservation is not None and not self.observed_supersession(graph):
            return True
        return self._unresolved_operations(graph)

    def _unresolved_operations(self, graph: RuntimeAdmission) -> bool:
        for item in self.store.list_outbox(graph.run.run_id):
            if item.kind != "execute":
                continue
            operation = self.store.get_operation(item.operation_id)
            if operation is None or operation.state in {
                "pending",
                "running",
                "uncertain",
            }:
                return True
        return False

    def operation_observations(
        self, receipt: IntakeReceipt
    ) -> tuple[OperationObservation, ...]:
        """Discover only exact-scope, terminal, immutable executor observations."""
        graph = self.load(receipt)
        observations: dict[str, OperationObservation] = {}
        for item in self.store.list_outbox(receipt.run_id):
            if (
                item.kind != "execute"
                or item.payload.run_id != receipt.run_id
                or item.state != "delivered"
                or item.payload.fence != self.fence(graph.attempt)
                or item.payload.session_id != graph.session.session_id
                or item.payload.grant_id != graph.grant.grant_id
            ):
                continue
            operation = self.store.get_operation(item.operation_id)
            if (
                operation is not None
                and operation.fence == item.payload.fence
                and operation.identity == item.payload.identity
                and operation.state in {"completed", "failed"}
                and operation.result is not None
            ):
                observations[item.operation_id] = OperationObservation.model_validate(
                    operation.result
                )
        return tuple(observations.values())

    def committed_exports(self, receipt: IntakeReceipt) -> tuple[ExportRecord, ...]:
        return committed_exports(self, receipt)

    def committed_handoffs(self, receipt: IntakeReceipt, *, initial: bool = False) -> tuple[HandoffResult, ...]:
        """Read only exact-scope, host-committed owner handoff envelopes."""
        graph = self.load(receipt, initial=initial)
        results: dict[str, HandoffResult] = {}
        for item in self.store.list_outbox(receipt.run_id):
            if (
                item.kind != "deliver_handoff"
                or item.destination_id != graph.run.owner_id
            ):
                continue
            handoff = item.payload
            if (
                (
                    handoff.run_id,
                    handoff.task_id,
                    handoff.attempt_id,
                    handoff.generation,
                )
                != (
                    graph.run.run_id,
                    graph.task.task_id,
                    graph.attempt.attempt_id,
                    graph.attempt.generation,
                )
                or item.originating_attempt_id != graph.attempt.attempt_id
                or item.generation != graph.attempt.generation
                or item.event_id
                != stable_id("event", item.operation_id + ":coding-stage")
                or item.dispatch_id
                != stable_id("dispatch", handoff.handoff_id + item.destination_id)
                or handoff.handoff_id != stable_id("handoff", item.operation_id)
            ):
                continue
            with self.store.transaction() as tx:
                stored = tx.get_handoff(handoff.handoff_id)
                operation = tx.get_operation(item.operation_id)
            if (
                stored != handoff
                or operation is None
                or operation.fence != self.fence(graph.attempt)
                or operation.state != "completed"
                or graph.attempt.state != "ended"
                or graph.attempt.exit_reason != handoff.worker_exit_reason
            ):
                continue
            results[handoff.handoff_id] = handoff
        return tuple(results.values())

    def committed_stage_records(
        self, receipt: IntakeReceipt, *, initial: bool = False
    ) -> tuple[CodingStageRecord, ...]:
        """Discover a detailed host receipt only through its private outbox.

        The detailed record is coordinator-only. Workspace consumers must still
        enforce each requesting human's artifact ACL before exposing it.
        """
        graph = self.load(receipt, initial=initial)
        handoffs = {
            value.handoff_id: value for value in self.committed_handoffs(receipt, initial=initial)
        }
        records: dict[str, CodingStageRecord] = {}
        for item in self.store.list_outbox(receipt.run_id):
            if (
                item.kind != "deliver_message"
                or item.destination_id != graph.root_session.agent_id
            ):
                continue
            message = item.payload
            if (
                message.sender_kind != "system"
                or message.type != "system_event"
                or message.sender_id != graph.attempt.lease_owner
                or message.message_id
                != stable_id("message", item.operation_id + ":coding-stage")
                or message.recipient_ids != (graph.root_session.agent_id,)
                or message.run_id != graph.run.run_id
                or message.task_id != graph.task.task_id
                or message.channel_id not in graph.grant.permitted_channels
                or message.artifact_ids
                or item.event_id
                != stable_id("event", item.operation_id + ":coding-stage")
                or item.dispatch_id
                != stable_id("dispatch", message.message_id + item.destination_id)
                or item.originating_attempt_id != graph.attempt.attempt_id
                or item.generation != graph.attempt.generation
            ):
                continue
            try:
                record = CodingStageRecord.model_validate_json(message.body)
            except ValueError:
                continue
            handoff = handoffs.get(record.handoff_id)
            if (
                handoff is None
                or record.report_operation_id != item.operation_id
                or (record.run_id, record.task_id, record.attempt_id, record.generation)
                != (
                    handoff.run_id,
                    handoff.task_id,
                    handoff.attempt_id,
                    handoff.generation,
                )
                or set(record.artifact_refs) != set(handoff.artifact_refs)
                or set(record.required_check_ids)
                != {check.operation_id for check in handoff.checks}
                or any(
                    check.checked_snapshot != record.candidate_snapshot
                    for check in handoff.checks
                )
            ):
                continue
            records[record.report_operation_id] = record
        return tuple(records.values())

    def dispatch_tools(
        self,
        receipt: IntakeReceipt,
        *,
        authorize: Callable[[], bool],
        binding: TeammateBinding | None = None,
    ) -> tuple[JobObservation, ...]:
        """Dispatch/inspect committed tool intents; never construct a host tool."""
        if self.tools is None:
            raise RuntimeBlocked("isolated_executor_unavailable")
        self.register(receipt)
        try:
            observed = ToolDispatcher(self, self.tools).dispatch(
                self.load(receipt), authorize=authorize, binding=binding
            )
        except ToolDispatchBlocked as exc:
            raise RuntimeBlocked(str(exc)) from exc
        graph = self.load(receipt)
        if graph.task.state == "failed" and not self._unresolved_operations(graph):
            self.wake_parent(receipt)
        return observed

    def single_final_records(self, receipt: IntakeReceipt) -> tuple[RootFinalRecord, ...]:
        """Reuse the single root's immutable check, never dispatch on read/replay."""
        from macp.runtime.single_final import single_final_record

        graph = self.load(receipt)
        if not graph.single_root or graph.run.state not in {"succeeded", "failed"}:
            return ()
        stages, handoffs = self.committed_stage_records(receipt), self.committed_handoffs(receipt)
        if len(stages) != 1 or len(handoffs) != 1 or len(stages[0].required_check_ids) != 1:
            return ()
        operation = self.store.get_operation(stages[0].required_check_ids[0])
        record = single_final_record(graph, stages[0], handoffs[0], operation)
        return (record,) if record is not None and (
            (record.root_final_validation == "accepted") == (graph.run.state == "succeeded")
        ) else ()

    def sweep_deadline(self, receipt: IntakeReceipt) -> bool:
        """Fail expired work only when the external requests and jobs have stopped."""
        try:
            graph = self.load(receipt)
        except RuntimeBlocked:
            return False
        if (
            graph.run.state != "active"
            or graph.run.wall_deadline_at > datetime.now(UTC)
            or self._model_active
        ):
            return False
        members = self.execution_members(graph)
        if any(attempt.active_job_ids for _, _, _, attempt in members) or self._model_outcome_unknown(graph, members):
            return False
        self._cancel_unsubmitted_operations(graph)
        if self._unresolved_operations(graph):
            return False
        if len(members) > 2 or graph.root_attempt.state == "ended":
            # An expired run must not leave a pre-admitted Reviewer or an
            # unstarted rework child runnable. Terminal child history is immutable.
            with self.store.transaction() as tx:
                for task, session, _grant, attempt in members:
                    if task.state in {"succeeded", "failed", "cancelled"}:
                        continue
                    fence = self.fence(attempt)
                    if attempt.state != "ended":
                        tx.put_attempt(attempt.model_copy(update={
                            "state": "ended", "exit_reason": "failed",
                            "error_code": "run_deadline_expired",
                        }), fence)
                    tx.put_task(task.model_copy(update={
                        "state": "failed", "revision": task.revision + 1,
                    }), task.revision, fence)
                    if session.state != "ended":
                        tx.put_session(session.model_copy(update={"state": "ended"}))
                tx.put_run(graph.run.model_copy(update={"state": "failed"}))
            return True
        if graph.task.state == "succeeded":
            # Coding history is immutable. Expiration of the still-pending root
            # must not rewrite a successful child as a failed worker.
            with self.store.transaction() as tx:
                tx.put_attempt(
                    graph.root_attempt.model_copy(
                        update={
                            "state": "ended",
                            "exit_reason": "failed",
                            "error_code": "run_deadline_expired",
                        }
                    ),
                    self.fence(graph.root_attempt),
                )
                tx.put_task(
                    graph.root_task.model_copy(
                        update={
                            "state": "failed",
                            "revision": graph.root_task.revision + 1,
                        }
                    ),
                    graph.root_task.revision,
                    self.fence(graph.root_attempt),
                )
                tx.put_session(graph.root_session.model_copy(update={"state": "ended"}))
                tx.put_run(graph.run.model_copy(update={"state": "failed"}))
            return True
        self.fail_child(receipt, "run_deadline_expired")
        return self.load(receipt).run.state == "failed"

    def _cancel_unsubmitted_operations(self, graph: RuntimeAdmission) -> None:
        """The persisted submit-start marker distinguishes safe unsent intents."""
        with self.store.transaction() as tx:
            for item in self.store.list_outbox(graph.run.run_id):
                if item.kind != "execute":
                    continue
                operation = tx.get_operation(item.operation_id)
                if operation is not None and operation.state == "pending":
                    tx.put_operation(
                        operation.model_copy(update={"state": "cancelled"})
                    )

    def commit_worker_turn(
        self,
        receipt: IntakeReceipt,
        outcome: WorkerTurn,
        *,
        authorize: Callable[[], bool] = lambda: True,
    ) -> None:
        graph = self.load(receipt)
        decision = outcome.decision
        if decision is None or not self._decision_allowed(decision, graph):
            raise RuntimeBlocked("worker_decision_unavailable")
        fence = self.fence(graph.attempt)
        identity = OperationIdentity(
            operation_id=derive_operation_id(
                graph.attempt.attempt_id, outcome.turn_index, 0
            ),
            attempt_id=graph.attempt.attempt_id,
            turn_index=outcome.turn_index,
            command_index=0,
            arguments_hash=canonical_arguments_hash(
                decision.args if decision.kind == "call_tool" else decision
            ),
        )
        existing = self.store.get_operation(identity.operation_id)
        if existing is not None:
            if existing.identity != identity or existing.fence != fence:
                raise ConflictError(
                    "A committed worker turn cannot change its payload."
                )
            return
        if (
            not self.authorized(receipt, runnable=True)
            or not self._policy_unchanged(receipt)
            or not EvidenceVerifier._true(authorize)
        ):
            raise RuntimeBlocked("runtime_authority_denied")
        operation = OperationReceipt(
            identity=identity, fence=fence, state="pending", job_id=None, result=None
        )
        if decision.kind in {"publish_artifact", "submit_handoff"}:
            from macp.runtime.coder_proposals import commit_proposal

            try:
                commit_proposal(self, receipt, graph, outcome, operation, authorize=authorize)
            except EvidenceBlocked as exc:
                if not EvidenceVerifier._true(authorize) or not self.authorized(receipt, runnable=True):
                    raise RuntimeBlocked(str(exc)) from exc
                self.fail_child(receipt, str(exc), outcome=outcome, operation=operation)
            return
        if decision.kind == "report_result":
            if self.evidence is not None:
                try:
                    self._commit_evidence_report(
                        receipt, graph, outcome, operation, authorize=authorize
                    )
                    return
                except EvidenceBlocked as exc:
                    if not EvidenceVerifier._true(authorize) or not self.authorized(
                        receipt, runnable=True
                    ):
                        raise RuntimeBlocked(str(exc)) from exc
                    failure = str(exc)
            else:
                failure = "trusted_check_evidence_unavailable"
            self.fail_child(receipt, failure, outcome=outcome, operation=operation)
            return
        state = (
            "waiting_for_tool"
            if decision.kind == "call_tool"
            else "waiting_for_human"
            if decision.kind == "ask_human"
            else "running"
        )
        task = graph.task.model_copy(
            update={"state": state, "revision": graph.task.revision + 1}
        )
        event = DomainEvent(
            event_id=stable_id("event", identity.operation_id),
            run_id=graph.run.run_id,
            task_id=task.task_id,
            attempt_id=graph.attempt.attempt_id,
            generation=fence.generation,
            aggregate_revision=task.revision,
            sequence=100 + graph.sequence_offset + outcome.turn_index,
            event_type="workspace_worker_turn",
            created_at=datetime.now(UTC),
            safe_summary="Worker proposal committed; no repair acceptance inferred.",
        )
        if decision.kind == "call_tool":
            live_binding = outcome.binding.model_copy(
                update={
                    "run": graph.run,
                    "task": graph.task,
                    "attempt": graph.attempt,
                    "session": graph.session,
                    "grant": graph.grant,
                }
            )
            try:
                request = self.tools.request(live_binding, decision, identity)
            except ToolDispatchBlocked as exc:
                raise RuntimeBlocked(str(exc)) from exc
            item = OutboxItem(
                dispatch_id=stable_id("dispatch", identity.operation_id),
                event_id=event.event_id,
                operation_id=identity.operation_id,
                originating_attempt_id=graph.attempt.attempt_id,
                generation=fence.generation,
                destination_id=self.execution_host(receipt.run_id),
                kind="execute",
                payload=request,
            )
            with self.store.transaction() as tx:
                tx.record_turn(fence, outcome.turn_index, decision, ())
                tx.put_operation(operation)
                tx.put_task(task, graph.task.revision, fence)
                tx.append_event(event)
                tx.enqueue(item)
            return
        body = (
            decision.args.body
            if decision.kind == "send_message"
            else decision.args.question
        )
        message = Message(
            message_id=stable_id("message", identity.operation_id),
            run_id=graph.run.run_id,
            channel_id=graph.grant.permitted_channels[0],
            sender_id=graph.session.agent_id,
            recipient_ids=(graph.run.owner_id,),
            sender_kind="agent",
            type="status",
            correlation_id=None,
            reply_to=None,
            task_id=task.task_id,
            created_at=event.created_at,
            channel_sequence=100 + graph.sequence_offset + outcome.turn_index,
            body=body,
        )
        item = OutboxItem(
            dispatch_id=stable_id("dispatch", identity.operation_id),
            event_id=event.event_id,
            operation_id=identity.operation_id,
            originating_attempt_id=graph.attempt.attempt_id,
            generation=fence.generation,
            destination_id=graph.run.owner_id,
            kind="deliver_message",
            payload=message,
        )
        with self.store.transaction() as tx:
            tx.record_turn(fence, outcome.turn_index, decision, ())
            tx.put_operation(operation)
            tx.put_task(task, graph.task.revision, fence)
            tx.append_event(event)
            tx.put_message(message)
            tx.enqueue(item)

    def _commit_evidence_report(
        self,
        receipt: IntakeReceipt,
        graph: RuntimeAdmission,
        outcome: WorkerTurn,
        operation: OperationReceipt,
        *,
        authorize: Callable[[], bool],
    ) -> None:
        """Seal coding evidence. A distinct coordinator still needs its own check."""
        verifier = EvidenceVerifier(self, self.evidence)
        binding = self._live_binding(graph, outcome.binding)
        identity, fence = operation.identity, operation.fence
        prepared = verifier.prepare(
            graph,
            binding,
            outcome.decision,
            handoff_id=stable_id("handoff", identity.operation_id),
            turn_index=outcome.turn_index,
            authorize=authorize,
        )
        accepted = prepared.verdict.outcome == "accepted"
        reason = {
            "accepted": "coding_checks_passed",
            "rejected": "coding_checks_failed",
            "inconclusive": "coding_checks_incomplete",
        }[prepared.verdict.outcome]
        stage = CodingStageRecord(
            report_operation_id=identity.operation_id,
            handoff_id=prepared.handoff.handoff_id,
            run_id=graph.run.run_id,
            task_id=graph.task.task_id,
            attempt_id=graph.attempt.attempt_id,
            generation=graph.attempt.generation,
            fixture_id=prepared.candidate.fixture_id,
            candidate_snapshot=prepared.candidate.candidate_snapshot,
            artifact_refs=prepared.candidate.artifact_refs,
            required_check_ids=prepared.candidate.required_check_ids,
            check_origin=prepared.candidate.check_origin,
            source_claim_revision=prepared.candidate.source_claim_revision,
            source_input_revision=prepared.candidate.source_input_revision,
            verdict=prepared.verdict.outcome,
            reason_code=reason,
        )
        validating = graph.task.model_copy(
            update={
                "state": "validating",
                "revision": graph.task.revision + 1,
            }
        )
        final = None
        if graph.single_root:
            from macp.runtime.pilot_fixture_docker import LocalFixtureDocker
            from macp.runtime.pilot_fixture_port import FixtureExecutorPort
            from macp.runtime.single_final import single_final_record

            if len(stage.required_check_ids) == 1:
                final = single_final_record(
                    graph, stage, prepared.handoff, self.store.get_operation(stage.required_check_ids[0])
                )
            if final is not None and final.check_origin.backend == "docker" and (
                self.proposals is None or self.exports is None or self.tools is None
                or type(self.tools.executor) is not FixtureExecutorPort
                or type(self.tools.executor.sandbox) is not LocalFixtureDocker
                or self.tools.executor.sandbox.image != final.check_origin.image_id
            ):
                raise EvidenceBlocked("single_root_unverified_docker_origin")
            accepted = final is not None and final.root_final_validation == "accepted"
        completed = validating.model_copy(
            update={
                "state": "succeeded" if accepted else "failed",
                "revision": validating.revision + 1,
            }
        )
        event = DomainEvent(
            event_id=stable_id("event", identity.operation_id + ":coding-stage"),
            run_id=graph.run.run_id,
            task_id=graph.task.task_id,
            attempt_id=graph.attempt.attempt_id,
            generation=graph.attempt.generation,
            aggregate_revision=completed.revision,
            sequence=1_000_000_000 + graph.sequence_offset,
            event_type="coding_stage_recorded",
            created_at=datetime.now(UTC),
            safe_summary=reason,
        )
        common = {
            "run_id": graph.run.run_id,
            "channel_id": graph.grant.permitted_channels[0],
            "sender_id": self.execution_host(receipt.run_id),
            "sender_kind": "system",
            "type": "system_event",
            "correlation_id": None,
            "reply_to": None,
            "task_id": graph.task.task_id,
            "created_at": event.created_at,
        }
        detail = Message(
            **common,
            message_id=stable_id("message", identity.operation_id + ":coding-stage"),
            recipient_ids=(graph.root_session.agent_id,),
            channel_sequence=1_000_000_000,
            body=stage.model_dump_json(),
        )
        summary = Message(
            **common,
            message_id=stable_id("message", identity.operation_id + ":coding-status"),
            recipient_ids=(graph.run.owner_id,),
            channel_sequence=1_000_000_001,
            body=json.dumps(
                {
                    "verdict": stage.verdict,
                    "reason_code": stage.reason_code,
                    "root_final_validation": final.root_final_validation if final is not None else
                        "inconclusive" if graph.single_root else "pending",
                    "delivery_accepted": False,
                    "isolation_acceptance": "not_established",
                },
                sort_keys=True,
            ),
        )
        with self.store.transaction() as tx:
            if (
                self.evidence is not verifier.config
                or not self._policy_unchanged(receipt)
                or self.evidence.fingerprint() != prepared.config_fingerprint
            ):
                raise EvidenceBlocked("publication_policy_changed")
            artifacts, checks = verifier.recheck(
                tx, graph, binding, prepared.candidate, authorize=authorize
            )
            if artifacts != prepared.artifacts or checks != prepared.checks:
                raise EvidenceBlocked("publication_evidence_changed")
            if verifier.handoff_proposal(
                tx, graph, prepared.candidate, outcome.decision
            ) != prepared.proposal:
                raise EvidenceBlocked("publication_handoff_intent_changed")
            tx.record_turn(fence, outcome.turn_index, outcome.decision, ())
            tx.put_operation(operation)
            tx.put_task(validating, graph.task.revision, fence)
            current_attempt = tx.get_attempt(graph.attempt.attempt_id)
            tx.put_attempt(
                current_attempt.model_copy(
                    update={
                        "state": "ended",
                        "exit_reason": "completed",
                    }
                ),
                fence,
            )
            tx.put_handoff(prepared.handoff, fence)
            tx.put_operation(
                operation.model_copy(
                    update={
                        "state": "completed",
                        "result": OperationObservation(
                            operation_id=identity.operation_id,
                            ok=True,
                            error_code=None,
                            stdout=None,
                            stderr=None,
                            exit_code=None,
                            timed_out=None,
                            duration_ms=None,
                            safe_summary=(
                                "Root candidate check evaluated." if graph.single_root
                                else "Coding-stage publication committed; root validation pending."
                            ),
                        ),
                    }
                )
            )
            tx.put_task(completed, validating.revision, fence)
            tx.put_session(graph.session.model_copy(update={"state": "ended"}))
            tx.append_event(event)
            for message in (detail, summary):
                tx.put_message(message)
                destination = message.recipient_ids[0]
                tx.enqueue(
                    OutboxItem(
                        dispatch_id=stable_id(
                            "dispatch", message.message_id + destination
                        ),
                        event_id=event.event_id,
                        operation_id=identity.operation_id,
                        originating_attempt_id=graph.attempt.attempt_id,
                        generation=graph.attempt.generation,
                        destination_id=destination,
                        kind="deliver_message",
                        payload=message,
                    )
                )
            recipients = (graph.run.owner_id,) if graph.single_root else (
                graph.root_session.agent_id, graph.run.owner_id
            )
            for destination in recipients:
                tx.enqueue(
                    OutboxItem(
                        dispatch_id=stable_id(
                            "dispatch", prepared.handoff.handoff_id + destination
                        ),
                        event_id=event.event_id,
                        operation_id=identity.operation_id,
                        originating_attempt_id=graph.attempt.attempt_id,
                        generation=graph.attempt.generation,
                        destination_id=destination,
                        kind="deliver_handoff",
                        payload=prepared.handoff,
                    )
                )
            if graph.single_root:
                tx.put_run(graph.run.model_copy(update={"state": completed.state}))
        self.wake_parent(receipt)

    def fail_child(
        self,
        receipt: IntakeReceipt,
        reason: str,
        *,
        outcome: WorkerTurn | None = None,
        operation: OperationReceipt | None = None,
    ) -> RuntimeAdmission:
        """Commit child completion first; parent wake is a separate transaction."""
        graph = self.load(receipt)
        if graph.run.state in {"cancelling", "cancelled"}:
            return graph
        if graph.task.state in {"failed", "succeeded", "cancelled"}:
            return self.wake_parent(receipt)
        if (
            graph.attempt.active_job_ids
            or graph.root_attempt.active_job_ids
            or self._unresolved_operations(graph)
        ):
            raise RuntimeBlocked("cleanup_required_before_child_completion")
        with self.store.transaction() as tx:
            if outcome is not None:
                if operation is None or outcome.decision is None:
                    raise RuntimeBlocked("failure_turn_unavailable")
                tx.record_turn(
                    self.fence(graph.attempt), outcome.turn_index, outcome.decision, ()
                )
                tx.put_operation(operation)
                tx.put_operation(operation.model_copy(update={"state": "failed"}))
                graph = replace(graph, attempt=tx.get_attempt(graph.attempt.attempt_id))
            tx.put_attempt(
                graph.attempt.model_copy(
                    update={
                        "state": "ended",
                        "exit_reason": "failed",
                        "error_code": reason,
                    }
                ),
                self.fence(graph.attempt),
            )
            tx.put_task(
                graph.task.model_copy(
                    update={
                        "state": "failed",
                        "revision": graph.task.revision + 1,
                    }
                ),
                graph.task.revision,
                self.fence(graph.attempt),
            )
            tx.put_session(graph.session.model_copy(update={"state": "ended"}))
            if graph.single_root:
                tx.put_run(graph.run.model_copy(update={"state": "failed"}))
            if graph.attempt.last_durable_turn is not None:
                operation_id = derive_operation_id(
                    graph.attempt.attempt_id, graph.attempt.last_durable_turn, 0
                )
                operation = tx.get_operation(operation_id)
                if operation is not None:
                    completed = graph.task.model_copy(
                        update={"state": "failed", "revision": graph.task.revision + 1}
                    )
                    event = DomainEvent(
                        event_id=stable_id(
                            "event", graph.attempt.attempt_id + ":completion"
                        ),
                        run_id=graph.run.run_id,
                        task_id=completed.task_id,
                        attempt_id=graph.attempt.attempt_id,
                        generation=graph.attempt.generation,
                        aggregate_revision=completed.revision,
                        sequence=1_000_000_000 + graph.sequence_offset,
                        event_type="coder_failed",
                        created_at=datetime.now(UTC),
                        safe_summary=reason,
                    )
                    tx.append_event(event)
                    message = Message(
                        message_id=stable_id(
                            "message", graph.attempt.attempt_id + ":completion"
                        ),
                        run_id=graph.run.run_id,
                        channel_id=graph.grant.permitted_channels[0],
                        sender_id=graph.session.agent_id,
                        recipient_ids=(graph.run.owner_id,) if graph.single_root else
                            (graph.root_session.agent_id, graph.run.owner_id),
                        sender_kind="agent",
                        type="status",
                        correlation_id=None,
                        reply_to=None,
                        task_id=graph.task.task_id,
                        created_at=event.created_at,
                        channel_sequence=1_000_000_000,
                        body=f"Coding stopped: {reason}",
                    )
                    tx.put_message(message)
                    for recipient in message.recipient_ids:
                        tx.enqueue(
                            OutboxItem(
                                dispatch_id=stable_id(
                                    "dispatch", message.message_id + recipient
                                ),
                                event_id=event.event_id,
                                operation_id=operation_id,
                                originating_attempt_id=graph.attempt.attempt_id,
                                generation=graph.attempt.generation,
                                destination_id=recipient,
                                kind="deliver_message",
                                payload=message,
                            )
                        )
        return self.wake_parent(receipt)

    def wake_parent(self, receipt: IntakeReceipt) -> RuntimeAdmission:
        graph = self.load(receipt)
        if (
            graph.attempt.active_job_ids
            or graph.root_attempt.active_job_ids
            or self._unresolved_operations(graph)
        ):
            raise RuntimeBlocked("cleanup_required_before_parent_completion")
        if (
            graph.task.state not in {"failed", "succeeded", "cancelled"}
            or graph.attempt.state != "ended"
        ):
            raise RuntimeBlocked("child_completion_not_durable")
        if graph.single_root:
            # Failures in the worker or tool dispatcher may precede a handoff.
            if graph.task.state == "failed" and graph.run.state == "active":
                with self.store.transaction() as tx:
                    tx.put_run(graph.run.model_copy(update={"state": "failed"}))
            return self.load(receipt)
        if (
            graph.root_task.state == "waiting_for_children"
            and graph.run.state == "active"
            and graph.run.wall_deadline_at > datetime.now(UTC)
            and graph.root_grant.revocation_state == "active"
            and graph.root_grant.expires_at > datetime.now(UTC)
        ):
            with self.store.transaction() as tx:
                for item in self.notifications(receipt):
                    if (
                        item.destination_id != graph.root_session.agent_id
                        or item.kind != "deliver_message"
                    ):
                        continue
                    now = datetime.now(UTC)
                    claim = tx.claim_delivery(
                        item.dispatch_id, self.host_id, now, now + timedelta(seconds=30)
                    )
                    if claim is not None:
                        tx.record_consumption(
                            ConsumptionReceipt(
                                consumer_id=item.destination_id,
                                message_id=item.payload.message_id,
                                consumed_at=now,
                            )
                        )
                        tx.mark_delivered(claim, now)
                tx.put_task(
                    graph.root_task.model_copy(
                        update={
                            "state": "queued",
                            "revision": graph.root_task.revision + 1,
                        }
                    ),
                    graph.root_task.revision,
                    self.fence(graph.root_attempt),
                )
                tx.put_session(graph.root_session.model_copy(update={"state": "idle"}))
        graph = self.load(receipt)
        if graph.task.state == "failed" and graph.root_task.state in {
            "queued",
            "waiting_for_children",
        }:
            with self.store.transaction() as tx:
                tx.put_attempt(
                    graph.root_attempt.model_copy(
                        update={
                            "state": "ended",
                            "exit_reason": "failed",
                            "error_code": "coder_failed",
                        }
                    ),
                    self.fence(graph.root_attempt),
                )
                tx.put_task(
                    graph.root_task.model_copy(
                        update={
                            "state": "failed",
                            "revision": graph.root_task.revision + 1,
                        }
                    ),
                    graph.root_task.revision,
                    self.fence(graph.root_attempt),
                )
                tx.put_session(graph.root_session.model_copy(update={"state": "ended"}))
                tx.put_run(graph.run.model_copy(update={"state": "failed"}))
        return self.load(receipt)

    def execution_members(
        self, graph: RuntimeAdmission,
    ) -> tuple[tuple[Task, AgentSession, Grant, Attempt], ...]:
        """Exact same-run scopes, including the initial Coder after a rework switch."""
        members = [
            (graph.root_task, graph.root_session, graph.root_grant, graph.root_attempt),
            (graph.task, graph.session, graph.grant, graph.attempt),
        ]
        if self.fixed_review:
            if graph.round_index:
                initial = self.load(graph.intake, initial=True)
                members.append((initial.task, initial.session, initial.grant, initial.attempt))
            members.extend(self.review_children(graph.intake))
        unique = {}
        for task, session, grant, attempt in members:
            entry = (task, session, grant, attempt)
            if (
                task.run_id != graph.run.run_id or task.assignee != session.session_id
                or session.run_id != task.run_id or grant.run_id != task.run_id
                or task.grant_id != grant.grant_id or session.grant_id != grant.grant_id
                or attempt.task_id != task.task_id or attempt.session_id != session.session_id
                or attempt.generation != task.current_generation
                or unique.get(task.task_id, entry) != entry
            ):
                raise RuntimeBlocked("same_run_execution_fence_unavailable")
            unique[task.task_id] = entry
        return tuple(unique.values())

    def _model_outcome_unknown(self, graph, members) -> bool:
        """A host restart clears the live flag, not a durable request admission."""
        for task, session, _grant, attempt in members:
            if task.parent_task_id is None and not graph.single_root:
                # Only a distinct coordinator is guaranteed not to call a model.
                continue
            # A committed effect proves that its model invocation already returned.
            # Only the next effect slot can still contain an unobserved request.
            slot = 0 if attempt.last_durable_turn is None else attempt.last_durable_turn + 1
            key = f"{attempt.attempt_id}:turn:{slot}"
            with self.store.transaction() as tx:
                first = tx.get_reservation(stable_id("reservation", key))
            if first is None:
                continue  # A corrected request can only follow an observed ordinary one.
            receipts = self.cleanup_model_receipts(graph, attempt)
            ended = {
                (r.identity.budget_reservation_id, r.identity.request_id)
                for r in receipts
                if (r.identity.run_id, r.identity.task_id, r.identity.attempt_id,
                    r.identity.session_id, r.identity.generation)
                == (graph.run.run_id, task.task_id, attempt.attempt_id, session.session_id, attempt.generation)
                and r.model_request is not None and r.model_request.identity == r.identity
                and (r.model_request.request_attempts == 0 or r.model_request.status in {"validated", "invalid_decision"}
                     or (r.model_request.provider == "fake" and r.model_request.status == "provider_error"))
            }
            # Corrections reuse this effect slot, never its physical request ID.
            # Serial N is admitted only after N observed turns: include N itself,
            # whose receipt may never have been written. Do not scan a budget limit.
            with self.store.transaction() as tx:
                holds = [first, *(tx.get_reservation(stable_id("reservation", f"{key}:corrected:{n}"))
                                  for n in range(slot + 1, len(receipts) + 1))]
            if any(hold is not None and (hold.reservation_id, hold.request_id) not in ended for hold in holds):
                return True
        return False

    def cancel(self, receipt: IntakeReceipt) -> bool:
        """Revoke before cleanup; unknown live jobs keep cancellation pending."""
        key = self._key(receipt.project_id, receipt.owner_id, receipt.client_request_id)
        with self.store.transaction() as tx:
            child = tx.get_task(stable_id("task", key + ":coder"))
            if child is None and tx.get_attempt(stable_id("attempt", key + ":root")) is None:
                # A crash immediately after root intake cannot have dispatched.
                # No attempt exists, so v1's task-fence API cannot advance that
                # queued root. Cancelling the Run and revoking its grant is the
                # public, fail-closed stop; never manufacture a late attempt.
                run = tx.get_run(receipt.run_id)
                root = tx.get_task(receipt.root_task_id)
                if run is None or root is None:
                    raise RuntimeBlocked("cancel_intake_graph_unavailable")
                grant, session = (
                    tx.get_grant(root.grant_id),
                    tx.get_session(root.assignee),
                )
                if run.state == "active":
                    tx.put_run(run.model_copy(update={"state": "cancelling"}))
                elif run.state != "cancelling":
                    return run.state == "cancelled"
                if grant.revocation_state != "revoked":
                    tx.put_grant(
                        grant.model_copy(
                            update={
                                "revocation_state": "revoked",
                                "revoked_at": datetime.now(UTC),
                            }
                        )
                    )
                tx.put_session(session.model_copy(update={"state": "ended"}))
                tx.put_run(run.model_copy(update={"state": "cancelled"}))
                return True
        graph = self.load(receipt)
        members = self.execution_members(graph)
        model_live = self._model_active and self._model_run_id in {None, receipt.run_id}
        if graph.run.state in {"cancelled", "failed", "succeeded"}:
            return (
                not model_live and not any(attempt.active_job_ids for _, _, _, attempt in members)
                and not self._unresolved_operations(graph)
                and not self._model_outcome_unknown(graph, members)
            )
        now = datetime.now(UTC)
        with self.store.transaction() as tx:
            if graph.run.state != "cancelling":
                tx.put_run(graph.run.model_copy(update={"state": "cancelling"}))
            for task, _session, grant, attempt in members:
                if grant.revocation_state != "revoked":
                    tx.put_grant(
                        grant.model_copy(
                            update={"revocation_state": "revoked", "revoked_at": now}
                        )
                    )
                if task.state not in {"failed", "succeeded", "cancelled", "cancelling"}:
                    tx.put_task(
                        task.model_copy(
                            update={
                                "state": "cancelling",
                                "revision": task.revision + 1,
                            }
                        ),
                        task.revision,
                        self.fence(attempt),
                    )
        graph = self.load(receipt)
        members = self.execution_members(graph)
        # Pending means the durable submit-start marker was never committed, so
        # even a previously claimed pending intent has not reached the executor.
        # Running/uncertain receipts remain pending cleanup without a job ID.
        self._cancel_unsubmitted_operations(graph)
        if (
            model_live or any(attempt.active_job_ids for _, _, _, attempt in members)
            or self._unresolved_operations(graph)
            or self._model_outcome_unknown(graph, members)
        ):
            return False
        with self.store.transaction() as tx:
            for task, session, _grant, attempt in members:
                if attempt.state != "ended":
                    tx.put_attempt(
                        attempt.model_copy(
                            update={"state": "ended", "exit_reason": "cancelled"}
                        ),
                        self.fence(attempt),
                    )
                if task.state == "cancelling":
                    tx.put_task(
                        task.model_copy(
                            update={"state": "cancelled", "revision": task.revision + 1}
                        ),
                        task.revision,
                        self.fence(attempt),
                    )
                if session.state != "ended":
                    tx.put_session(session.model_copy(update={"state": "ended"}))
            tx.put_run(graph.run.model_copy(update={"state": "cancelled"}))
        return True

    def notifications(self, receipt: IntakeReceipt) -> tuple[OutboxItem, ...]:
        """Only committed public outbox envelopes are projectable/replayable."""
        return tuple(
            item
            for item in self.store.list_outbox(receipt.run_id)
            if item.kind in {"deliver_message", "deliver_handoff"}
        )

    def acknowledge(self, receipt: IntakeReceipt, item: OutboxItem) -> None:
        now = datetime.now(UTC)
        with self.store.transaction() as tx:
            claim = tx.claim_delivery(
                item.dispatch_id, self.host_id, now, now + timedelta(seconds=30)
            )
            if claim is not None:
                if item.kind == "deliver_message":
                    tx.record_consumption(
                        ConsumptionReceipt(
                            consumer_id=item.destination_id,
                            message_id=item.payload.message_id,
                            consumed_at=now,
                        )
                    )
                tx.mark_delivered(claim, now)
