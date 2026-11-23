"""Recoverable collaboration-to-v1 bridge; no cross-store atomicity is claimed."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import timedelta

from macp.adapters.fake import FakeProvider
from macp.agents.runner import WorkerTurn
from macp.contracts.domain import derive_operation_id
from macp.contracts.messages import Message
from macp.contracts.ports import IntakeReceipt, JobObservation
from macp.runtime.coder_proposals import CoderProposalHooks, is_proposal_message
from macp.runtime.dispatch import ToolDispatchBlocked, ToolRuntimeConfig
from macp.runtime.engine import (
    AdmissionInput,
    RuntimeBlocked,
    RuntimeController,
    stable_id,
)
from macp.runtime.evidence import EvidenceRuntimeConfig
from macp.runtime.publication import ExportRuntimeConfig
from macp.storage.sqlite_store import SQLiteStore
from macp.workspace.context_adapter import (
    ThreadMessageRef,
    WorkspaceProjection,
    project_workspace_context,
)
from macp.workspace.corrections import ThreadInputs, _project_notes, project_turn_inputs
from macp.workspace.driver import (
    CoderStepContext,
    CoderWorkflowConfig,
    ScriptedCoderProvider,
    WorkflowStartResult,
    WorkflowStepUnavailable,
)
from macp.workspace.models import ExecutionBinding, Member, WorkspaceCommand, utc_now
from macp.workspace.review_control import MAX_PENDING_CLARIFICATIONS, body_digest
from macp.workspace.store import WorkspaceAuthorizationError, WorkspaceStore
from macp.workspace.teammates import (
    TeammateBinding,
    TeammateProfile,
    WorkspaceAssignment,
)
from macp.workspace.turn_context import action_context_budget
from macp.workspace.turns import TurnReceipt


def _rev_arg(source, original):
    """Preserve Week 2 projection fingerprints for the unmodified initial input."""
    return {"source_input_revision": source} if source != original else {}


class WorkspaceBridge:
    """Run on the same synchronous owner thread as both independent stores.

    Reconciliation admits only queued records. Dispatch additionally requires
    an immutable binding, current membership/revisions, and live v1 authority.
    All extension commands are reconciled before the host enables dispatch.
    """

    def __init__(
        self,
        runtime: SQLiteStore,
        workspace: WorkspaceStore,
        *,
        tools: ToolRuntimeConfig | None = None,
        evidence: EvidenceRuntimeConfig | None = None,
        workflow: CoderWorkflowConfig | None = None,
        exports: ExportRuntimeConfig | None = None,
        proposals: CoderProposalHooks | None = None,
    ) -> None:
        if runtime.path != workspace.path:
            raise ValueError("Workspace and v1 stores must share one local database.")
        self.runtime = runtime
        self.workspace = workspace
        if workflow is not None and (
            not isinstance(workflow, CoderWorkflowConfig)
            or any(
                (step.kind == "call_tool" and (
                    tools is None or tools.executor is None
                    or step.tool_name not in tools.argument_models
                )) or (step.kind in {"publish_artifact", "submit_handoff"} and proposals is None)
                for step in workflow.steps
            )
        ):
            raise ValueError("A configured workflow requires its declared injected tools and policies.")
        self.workflow = workflow
        self.note_host = None  # Set only by a normal authenticated workspace; frozen pilots leave it unset.
        self.root_final_records = None  # Optional trusted, read-only owner receipt resolver.
        self.controller = RuntimeController(
            runtime, tools=tools, evidence=evidence, exports=exports, proposals=proposals
        )
        self.controller.observed_supersession = self._observed_supersession
        self.controller.cleanup_model_receipts = self._cleanup_model_receipts
        self._reconciled = False
        self.on_owner = None  # Optional HTTP owner's queue; no worker holds a store.

    def _work_for_intake(self, graph):
        candidates = [c for c in self.workspace.all_commands() if c.intake_key == graph.intake.client_request_id
                      and c.actor_id == graph.intake.owner_id and self._receipt(c) == graph.intake]
        return candidates[0].work_item_id if len(candidates) == 1 else None

    def _cleanup_model_receipts(self, graph, attempt):
        work_id = self._work_for_intake(graph)
        if work_id is None:
            return ()
        review = self.workspace.review_turn_for(attempt.attempt_id)
        return (review,) if review is not None else self.workspace.coder_receipts(work_id, attempt.attempt_id)

    def _observed_supersession(self, graph):
        from macp.workspace.continue_host import _recorded

        work_id = self._work_for_intake(graph)
        if work_id is None:
            return False
        checked = _recorded(self, work_id, graph)
        return bool(checked and checked[1][2])

    def _inputs(self, command: WorkspaceCommand) -> AdmissionInput:
        item = self.workspace.work_item(command.work_item_id)
        workspace = self.workspace.workspace(command.workspace_id)
        teammate = self.workspace.teammate(item.teammate_id) if item else None
        if (
            workspace is None
            or item is None
            or teammate is None
            or teammate.role != "coder"
            or self.workflow is not None and (
                teammate.profile_id != self.workflow.profile_id
                or teammate.profile_version != self.workflow.profile_version
            )
        ):
            raise RuntimeBlocked("coder_admission_unavailable")
        return AdmissionInput(
            project_id=workspace.project_id,
            owner_id=command.actor_id,
            intake_key=command.intake_key,
            request_hash=command.payload_hash,
            objective=item.objective,
            acceptance_criteria=item.acceptance_criteria,
            budget=command.budget,
            deadline_at=command.deadline_at,
            active_deadline_seconds=int(
                (command.deadline_at - command.created_at).total_seconds()
            ),
            profile_id=teammate.profile_id,
            profile_version=teammate.profile_version,
            workflow_fingerprint=None if self.workflow is None else self.workflow.fingerprint(),
        )

    def _receipt(self, command: WorkspaceCommand) -> IntakeReceipt | None:
        workspace = self.workspace.workspace(command.workspace_id)
        if workspace is None:
            raise RuntimeBlocked("workspace_unavailable")
        with self.runtime.transaction() as tx:
            return tx.find_intake(
                workspace.project_id, command.actor_id, command.intake_key
            )

    def _verify_runtime_configuration(
        self, command: WorkspaceCommand, receipt: IntakeReceipt
    ) -> None:
        """Validate the intake policy without admitting a late cancelled child."""
        if self.controller.admission_fingerprint(self._inputs(command)) != receipt.request_hash:
            raise RuntimeBlocked("runtime_configuration_mismatch")

    def reconcile(self, command_id: str) -> ExecutionBinding:
        """A crash before binding retries the exact v1 intake, never a new Run."""
        command = self.workspace.command(command_id)
        if command is None or not self.workspace.authorize_command(command_id):
            raise WorkspaceAuthorizationError(
                "The workspace command is no longer authorized."
            )
        graph = self.controller.admit(self._inputs(command))
        item = self.workspace.work_item(command.work_item_id)
        binding = ExecutionBinding(
            binding_id=stable_id("binding", command.command_id),
            workspace_id=command.workspace_id,
            work_item_id=command.work_item_id,
            command_id=command.command_id,
            teammate_id=item.teammate_id,
            claim_revision=command.claim_revision,
            input_revision=command.input_revision,
            intake_key=command.intake_key,
            run_id=graph.run.run_id,
            root_task_id=graph.root_task.task_id,
            task_id=graph.task.task_id,
            session_id=graph.session.session_id,
            agent_id=graph.session.agent_id,
            grant_id=graph.grant.grant_id,
            attempt_id=graph.attempt.attempt_id,
        )
        # This is intentionally a separate extension transaction. bind repeats
        # all source authority checks; an admitted but cancelled Run cannot start.
        return self.workspace.bind(command_id, binding)

    def reconcile_pending(self) -> tuple[ExecutionBinding, ...]:
        self._reconciled = False
        bindings = []
        for command in self.workspace.all_commands():
            item = self.workspace.work_item(command.work_item_id)
            if item.cancel_requested:
                self.cancel(item.work_item_id)
                continue
            if command.state == "pending" and self.workspace.authorize_command(
                command.command_id
            ):
                bindings.append(self.reconcile(command.command_id))
            elif command.state == "pending":
                # A stale/revoked intent stays visible, but cannot dispatch.
                receipt = self._receipt(command)
                if receipt is not None:
                    self.controller.cancel(receipt)
            elif command.state in {"applied", "reconciled"}:
                receipt = self._receipt(command)
                if receipt is None:
                    raise RuntimeBlocked("applied_intake_unavailable")
                # Revalidate the pinned host/tool configuration on restart, too.
                # An already bound intake cannot silently acquire a new policy.
                self._verify_runtime_configuration(command, receipt)
                self.controller.register(receipt)
                graph = self.controller.load(receipt)
                if (
                    graph.task.state in {"failed", "succeeded", "cancelled"}
                    and graph.attempt.state == "ended"
                    and graph.root_task.state == "waiting_for_children"
                    and not (self.controller.fixed_review and any(
                        child[0].task_id == graph.reviewer_task_id and child[3].state == "running"
                        for child in self.controller.review_children(receipt)))
                ):
                    self.controller.wake_parent(receipt)
                if self.workspace.authorize_input(
                    command.command_id, for_dispatch=False, input_revision=item.input_revision
                ):
                    self.project_notifications(command.work_item_id)
                    self.project_tool_observations(command.work_item_id)
                    self.project_evidence_status(command.work_item_id)
                    self.project_status(command.work_item_id)
                    if self.controller.fixed_review:
                        self.project_review_supersession(command.work_item_id)
        self._reconciled = True
        self.maintain_deadlines()
        return tuple(bindings)

    def maintain_deadlines(self) -> int:
        """Terminalize expired job-free work without starting any provider/tool.

        The HTTP host invokes this on its existing synchronous owner thread.
        Unresolved external outcomes remain blocked; an expired clock alone is
        never proof that a process stopped. Projection retains current ACL checks.
        """
        if not self._reconciled:
            return 0
        expired = 0
        for binding in self.workspace.deadline_candidates(utc_now()):
            command = self.workspace.command(binding.command_id)
            if command is None or command.work_item_id != binding.work_item_id:
                raise RuntimeBlocked("bound_intake_unavailable")
            receipt = self._receipt(command)
            if receipt is None or receipt.run_id != binding.run_id:
                raise RuntimeBlocked("bound_intake_unavailable")
            if self.controller.sweep_deadline(receipt):
                expired += 1
                if self.workspace.authorize_input(
                    command.command_id, for_dispatch=False,
                    input_revision=self.workspace.work_item(command.work_item_id).input_revision
                ):
                    self.project_notifications(command.work_item_id)
                    self.project_status(command.work_item_id)
        return expired

    def _binding(self, work_item_id: str) -> ExecutionBinding:
        bindings = self.workspace.bindings(work_item_id)
        if len(bindings) != 1:
            raise RuntimeBlocked("execution_binding_unavailable")
        return bindings[0]

    def ready(self, work_item_id: str, *, runnable: bool = False) -> bool:
        if not self._reconciled:
            return False
        try:
            binding = self._binding(work_item_id)
            current = self.workspace.work_item(work_item_id)
            if current is None or not self.workspace.authorize_input(binding.command_id, input_revision=current.input_revision):
                return False
            command = self.workspace.command(binding.command_id)
            receipt = self._receipt(command)
            if receipt is None or receipt.run_id != binding.run_id:
                return False
            self._verify_runtime_configuration(command, receipt)
            graph = self.controller.load(receipt, initial=True) if self.controller.fixed_review else self.controller.load(receipt)
            if (
                graph.task.task_id,
                graph.session.session_id,
                graph.session.agent_id,
                graph.grant.grant_id,
                graph.attempt.attempt_id,
            ) != (
                binding.task_id,
                binding.session_id,
                binding.agent_id,
                binding.grant_id,
                binding.attempt_id,
            ):
                return False
            return self.controller.authorized(receipt, runnable=runnable)
        except (ValueError, RuntimeError):
            return False

    def _op_revision(self, work_id, attempt, operation, default):
        """A committed effect keeps the revision consumed by that model request."""
        if operation is None or operation.fence != self.controller.fence(attempt):
            return None
        history = self.workspace.coder_receipts(work_id, attempt.attempt_id)
        if not history:
            return default  # Original Week 2 receipts had no correction protocol.
        boundaries = self.workspace.coder_boundaries(work_id, attempt.attempt_id)
        for turn, (request, effect, stale, _, digest) in zip(history, boundaries, strict=True):
            if (not stale and turn.identity.request_id == request and effect == operation.identity.turn_index
                    and operation.identity.arguments_hash == digest
                    and operation.identity.operation_id == derive_operation_id(attempt.attempt_id, effect, 0)):
                return turn.input_revision
        return None

    def start(self, work_item_id: str) -> TeammateBinding:
        if not self._reconciled:
            self.reconcile_pending()
        if not self.ready(work_item_id):
            raise RuntimeBlocked("workspace_dispatch_denied")
        binding = self._binding(work_item_id)
        receipt = self._receipt(self.workspace.command(binding.command_id))
        self.controller.register(receipt)
        self.controller.start(receipt)
        return self.teammate_binding(work_item_id)

    def _superseded_tool_state(self, binding, graph, current_input):
        """Read the last issued tool's own input, not its eventual result."""
        slot = graph.attempt.last_durable_turn
        if slot is None or current_input <= binding.input_revision:
            return None
        op_id = derive_operation_id(graph.attempt.attempt_id, slot, 0)
        if not any(entry.kind == "execute" and entry.operation_id == op_id
                   and entry.payload.fence == self.controller.fence(graph.attempt)
                   for entry in self.runtime.list_outbox(graph.run.run_id)):
            return None
        operation = self.runtime.get_operation(op_id)
        revision = self._op_revision(binding.work_item_id, graph.attempt, operation, binding.input_revision)
        return operation.state if revision is not None and revision < current_input else None

    def _workspace_authorized(
        self, binding: ExecutionBinding, receipt: IntakeReceipt, *, input_revision: int | None = None
    ) -> bool:
        """A cheap current source check, safe inside the v1 commit transaction.

        The runtime separately rechecks its task, attempt, grant and lease in
        that transaction. Calling ready() here would open a nested v1 unit of
        work and obscure the publication's atomic authority check.
        """
        try:
            if (
                self.workspace.bindings(binding.work_item_id) != (binding,)
                or receipt.run_id != binding.run_id
                or not self.workspace.authorize_input(binding.command_id, input_revision=input_revision)
            ):
                return False
            command = self.workspace.command(binding.command_id)
            self._verify_runtime_configuration(command, receipt)
            return True
        except (ValueError, RuntimeError):
            return False

    def teammate_binding(self, work_item_id: str) -> TeammateBinding:
        binding = self._binding(work_item_id)
        receipt = self._receipt(self.workspace.command(binding.command_id))
        if receipt is None:
            raise RuntimeBlocked("intake_receipt_unavailable")
        graph = self.controller.load(receipt)
        teammate = self.workspace.teammate(binding.teammate_id)
        item = self.workspace.work_item(work_item_id)
        binding_type = TeammateBinding
        if graph.single_root:
            from macp.workspace.single_root import SingleRootBinding

            binding_type = SingleRootBinding
        return binding_type(
            source=WorkspaceAssignment(
                workspace_id=binding.workspace_id,
                work_item_id=work_item_id,
                thread_id=item.thread_id,
                teammate_id=binding.teammate_id,
                claim_revision=binding.claim_revision,
                input_revision=item.input_revision,
            ),
            teammate=TeammateProfile(
                teammate_id=teammate.teammate_id,
                role=teammate.role,
                profile_id=teammate.profile_id,
                profile_version=teammate.profile_version,
            ),
            run=graph.run,
            task=graph.task,
            attempt=graph.attempt,
            session=graph.session,
            grant=graph.grant,
        )

    def run_fake_turn(
        self,
        work_item_id: str,
        response: str | Exception | Sequence[str | Exception] | None = None,
        *,
        provider: FakeProvider | None = None,
    ) -> WorkerTurn:
        binding = self.start(work_item_id)
        projection = self._worker_projection(binding)
        return self._run_bound_turn(binding, projection, response, provider=provider)

    def _coder_input_cursor(
        self,
        work_item_id: str,
        initial_revision: int,
        input_revision: int,
        history: tuple[TurnReceipt, ...],
    ) -> int:
        after_revision = max(
            (
                turn.input_revision
                for turn in history
                if turn.model_request and turn.model_request.request_attempts
            ),
            default=initial_revision,
        )
        return self.workspace.bounded_input_cursor(
            work_item_id, after_revision=after_revision, input_revision=input_revision
        )

    def _worker_projection(self, binding: TeammateBinding) -> WorkspaceProjection:
        host = _ContextHost(self, binding)
        if self.controller.single_root:
            from macp.workspace.single_root import SingleRootBinding, project_single

            if not isinstance(binding, SingleRootBinding):
                raise RuntimeBlocked("single_root_worker_binding_required")
            return project_single(binding, host=host, source=host.source, observation_ids=tuple(host.observations))
        if binding.source.input_revision > host.source.input_revision or self.controller.fixed_review:
            previous = self.workspace.coder_receipts(binding.source.work_item_id, binding.attempt.attempt_id)
            cursor = self._coder_input_cursor(
                binding.source.work_item_id,
                host.source.input_revision,
                binding.source.input_revision,
                previous,
            )
            original = binding.model_copy(update={"source": binding.source.model_copy(
                update={"input_revision": host.source.input_revision})})
            projected = project_turn_inputs(original, host=host, after_revision=cursor).projection
            feedback = self.rework_feedback(binding) if self.controller.fixed_review else ()
            if feedback:
                from macp.workspace.turn_context import project_turn_context

                selected = host.load_thread_inputs(original, cursor)
                projected = project_turn_context(
                    projected.binding, host=host, messages=selected.messages,
                    observation_ids=selected.observation_ids,
                    objective_fields={"review_feedback_for_revision": {"findings": tuple(feedback)}},
                )
            return projected
        return project_workspace_context(
            binding,
            host=host,
            messages=(host.source,),
            observation_ids=tuple(host.observations),
        )

    def _run_bound_turn(
        self,
        binding: TeammateBinding,
        projection: WorkspaceProjection,
        response: str | Exception | Sequence[str | Exception] | None,
        *,
        provider: FakeProvider | None = None,
        dispatch_tools: bool = True,
        known_resume: bool = False,
        correction_serial: int | None = None,
    ) -> WorkerTurn:
        work_item_id = binding.source.work_item_id
        execution = self._binding(work_item_id)
        receipt = self._receipt(self.workspace.command(execution.command_id))
        if receipt is None:
            raise RuntimeBlocked("intake_receipt_unavailable")
        revision = projection.binding.source.input_revision
        history = self.workspace.coder_receipts(work_item_id, binding.attempt.attempt_id)
        cursor = self._coder_input_cursor(
            work_item_id, execution.input_revision, revision, history
        )
        messages = tuple(m for m in projection.messages if m.source.input_revision > cursor)
        if (tuple(m.source.input_revision for m in messages) != tuple(range(cursor + 1, revision + 1))
                or any(not m.included or m.truncated for m in messages)):
            raise RuntimeBlocked("incomplete_human_corrections")
        owner = self.workspace.member(execution.workspace_id, binding.run.owner_id)
        digests = tuple(body_digest(self.workspace._visible_message(owner, m.source.workspace_message_id).body)
                        for m in messages)

        def authorized():
            return self._workspace_authorized(execution, receipt, input_revision=revision)

        snapshot = None
        sent_notes = ()

        def project_request(current, validator):
            nonlocal snapshot, sent_notes
            snapshot = self.note_host.snapshot_for_turn(
                current.binding,
                authorize=lambda b: b == binding and authorized()
                and self.controller.authorized(receipt, runnable=True),
            )
            context, sent_notes = _project_notes(
                current.context, snapshot, action_context_budget(validator)
            )
            return current.model_copy(update={"context": context})

        def superseded():
            item = self.workspace.work_item(work_item_id)
            return item.input_revision > revision and self._workspace_authorized(
                execution, receipt, input_revision=item.input_revision)

        def observe(turn, stale):
            record = turn.request_record
            observed = bool(record and record.request_attempts)
            decision = turn.decision
            due = None
            if decision and decision.kind == "ask_human":
                seconds = min(decision.args.deadline_seconds, binding.run.active_deadline_seconds)
                due = min(binding.run.wall_deadline_at, utc_now() + timedelta(seconds=seconds))
            from macp.storage.sqlite_store import canonical_arguments_hash

            self.workspace.remember_coder_receipt(
                work_item_id, TurnReceipt(
                    identity=turn.identity, turn_index=len(history), input_revision=revision,
                    corrections=messages, notes_version=snapshot.version if snapshot else None,
                    notes_sha256=snapshot.content_hash if snapshot else None,
                    error_code=turn.error_code, model_request=record, retry=None,
                    included_notes=sent_notes if observed else None,
                ), effect_turn=turn.turn_index, superseded=stale and observed, answer_by=due,
                decision_sha256=canonical_arguments_hash(
                    decision.args if decision.kind == "call_tool" else decision
                ) if decision else None,
            )
            if observed and (revision > execution.input_revision or self.controller.fixed_review) and (authorized() or stale):
                self.workspace.acknowledge_input(
                    work_item_id, run_id=turn.identity.run_id, task_id=turn.identity.task_id,
                    attempt_id=turn.identity.attempt_id, request_id=turn.identity.request_id,
                    input_revision=revision, after_revision=cursor, message_hashes=digests,
                    projected_message_hashes=tuple(m.message_sha256 for m in messages),
                    verify_attempt=lambda run, task, attempt, req: (run, task, attempt, req) == (
                        binding.run.run_id, binding.task.task_id, binding.attempt.attempt_id, turn.identity.request_id),
                )
        try:
            result = self.controller.run_fake_turn(
                projection.binding,
                projection,
                response,
                authorize=authorized, observe=observe, superseded=superseded, provider=provider,
                project_request=project_request if self.note_host is not None else None,
                known_resume=known_resume, correction_serial=correction_serial, observed_requests=len(history),
            )
            if (
                dispatch_tools and result.decision is not None
                and result.decision.kind == "call_tool"
            ):
                self.dispatch_tools(work_item_id)
        finally:
            # An exhausted reservation may terminalize the child and raise before
            # returning a WorkerTurn. Publish that durable state too, but never
            # bypass a membership change to make the failure visible.
            execution = self._binding(work_item_id)
            if self.workspace.authorize_input(
                execution.command_id, for_dispatch=False, input_revision=revision
            ):
                self.project_notifications(work_item_id)
                self.project_tool_observations(work_item_id)
                self.project_evidence_status(work_item_id)
                self.project_status(work_item_id)
        return result

    def dispatch_workflow(self, work_item_id: str, *, resume_index: int | None = None,
                          correction_serial: int | None = None) -> WorkflowStartResult:
        """Run one explicitly started, intake-pinned host script without retries.

Only the next response is prepared. After a tool proposal the committed effect
is dispatched once; a live/unknown job or an unacknowledged submission stops the
start. Repeating the HTTP start reads its receipt, never calls this method again.
        """
        workflow = self.workflow
        if workflow is None:
            raise RuntimeBlocked("workflow_unconfigured")
        provider = ScriptedCoderProvider(workflow.fingerprint(), len(workflow.steps))
        last_kind = None
        error_code = None
        state = "applied"
        execution = self._binding(work_item_id)
        command = self.workspace.command(execution.command_id)
        receipt = self._receipt(command)
        if receipt is None:
            raise RuntimeBlocked("intake_receipt_unavailable")
        try:
            self._verify_runtime_configuration(command, receipt)
            graph = self.controller.load(receipt)
            first = 0 if resume_index is None else resume_index
            expected = 0 if graph.attempt.last_durable_turn is None else graph.attempt.last_durable_turn + 1
            if first != expected or not 0 <= first < len(workflow.steps):
                raise RuntimeBlocked("workflow_resume_deferred")
            for index, step in enumerate(workflow.steps[first:], first):
                # start repeats current scope/lease/deadline and unresolved-job
                # admission before building even a callback's bounded view.
                binding = self.start(work_item_id)
                projection = self._worker_projection(binding)
                graph = self.controller.load(receipt)
                candidate = self.controller.authorized_candidate(
                    binding, authorize=lambda rev=projection.binding.source.input_revision: self._workspace_authorized(
                        execution, receipt, input_revision=rev)
                )
                context = CoderStepContext(
                    turn_index=index,
                    context=projection.context,
                    revision_round=graph.round_index,
                    owner_id=graph.run.owner_id,
                    root_task_id=graph.handoff_target[0],
                    root_agent_id=graph.handoff_target[1],
                    channel_ids=graph.grant.permitted_channels,
                    readable_resources=graph.grant.readable_resources,
                    writable_resources=graph.grant.writable_resources,
                    confirmed_operation_ids=projection.observation_ids,
                    confirmed_check_ids=tuple(
                        entry.operation_id for entry in self.runtime.list_outbox(receipt.run_id)
                        if entry.kind == "execute" and entry.state == "delivered"
                        and entry.payload.tool_name == "python.exec"
                        and entry.payload.fence == self.controller.fence(graph.attempt)
                        and entry.payload.session_id == binding.session.session_id
                        and entry.payload.grant_id == binding.grant.grant_id
                        and entry.operation_id in projection.observation_ids
                    ),
                    artifact_refs=() if candidate is None else candidate.artifact_refs,
                    base_snapshot_id=(
                        candidate.base_snapshot.snapshot_id
                        if candidate is not None and self.controller.proposals is not None
                        else None
                    ),
                )
                if not self.ready(work_item_id, runnable=True):
                    raise RuntimeBlocked("workflow_authority_denied")
                response = step.response(context)
                # A callback is not an authority check; repeat after it returns.
                if self.workflow is not workflow or not self.ready(work_item_id, runnable=True):
                    raise RuntimeBlocked("workflow_authority_denied")
                provider.prepare_response(response)
                turn = self._run_bound_turn(
                    binding, projection, None,
                    provider=provider if index == first else None,
                    dispatch_tools=False,
                    known_resume=resume_index is not None and index == first,
                    correction_serial=correction_serial if index == first else None,
                )
                last_kind = None if turn.decision is None else turn.decision.kind
                error_code = turn.error_code
                graph = self.controller.load(receipt)
                if (
                    graph.attempt.last_durable_turn != index
                    and graph.task.state not in {"failed", "succeeded", "cancelled"}
                ):
                    if turn.error_code == "input_superseded":
                        error_code = turn.error_code
                    else:
                        state, error_code = "uncertain", "workflow_turn_uncommitted"
                    break
                if last_kind == "call_tool":
                    try:
                        self.dispatch_tools(work_item_id)
                    except (ToolDispatchBlocked, RuntimeBlocked):
                        # The runtime has retained the exact unknown operation.
                        # No inspect loop, second submit, or new model request.
                        error_code = "executor_outcome_uncertain"
                        break
                self.controller.sweep_deadline(receipt)
                graph = self.controller.load(receipt)
                if graph.task.state not in {"queued", "running"}:
                    if graph.task.state == "waiting_for_tool":
                        error_code = "workflow_waiting_for_tool"
                    elif graph.task.state == "failed":
                        error_code = graph.attempt.error_code or error_code
                        if not error_code and self._superseded_tool_state(execution, graph,
                                self.workspace.work_item(work_item_id).input_revision) == "cancelled":
                            error_code = "corrected_workflow_requires_new_item"
                    break
                if turn.error_code is not None or not self.ready(work_item_id):
                    error_code = turn.error_code or "workflow_authority_denied"
                    break
            else:
                # A final report/ask may be rejected by authority during commit.
                # Do not label the still-runnable child as a completed workflow.
                graph = self.controller.load(receipt)
                if graph.task.state in {"queued", "running"}:
                    error_code = "workflow_did_not_reach_control_boundary"
                    state = "uncertain"
        except WorkflowStepUnavailable:
            error_code = "workflow_step_unavailable"
            if self.ready(work_item_id, runnable=True):
                graph = self.controller.load(receipt)
                current = self.workspace.work_item(work_item_id).input_revision
                if current > execution.input_revision and any(
                    (revision := self._op_revision(work_item_id, graph.attempt,
                        self.runtime.get_operation(obs.operation_id), execution.input_revision)) is not None
                    and revision < current for obs in self.controller.operation_observations(receipt)
                ):
                    # The fixed script needs a current artifact/check that no
                    # longer exists. Do not relabel an earlier result or charge
                    # an unissued request. A terminal failure permits a linked item.
                    error_code = "corrected_workflow_requires_new_item"
                try:
                    self.controller.fail_child(receipt, error_code)
                except Exception:  # noqa: BLE001 - retain a conservative observed count.
                    state = "uncertain"
        except RuntimeBlocked:
            # Budget/deadline rejection may already have durably failed the
            # child. Preserve that known outcome instead of inventing uncertainty.
            try:
                self._verify_runtime_configuration(command, receipt)
                self.controller.sweep_deadline(receipt)
                graph = self.controller.load(receipt)
                if graph.task.state in {"failed", "succeeded", "cancelled"}:
                    error_code = graph.attempt.error_code or "workflow_stopped"
                else:
                    state, error_code = "uncertain", "workflow_outcome_uncertain"
            except Exception:  # noqa: BLE001 - unknown persistence or authority remains uncertain.
                state, error_code = "uncertain", "workflow_outcome_uncertain"
        except Exception:  # noqa: BLE001 - safe summary; never retry a partially observed start.
            state = "uncertain"
            error_code = "workflow_outcome_uncertain"
        finally:
            try:
                self._verify_runtime_configuration(command, receipt)
                project_allowed = self.workspace.authorize_input(
                    execution.command_id, for_dispatch=False,
                    input_revision=self.workspace.work_item(work_item_id).input_revision,
                )
            except RuntimeBlocked:
                project_allowed = False
            if project_allowed:
                self.project_notifications(work_item_id)
                self.project_tool_observations(work_item_id)
                self.project_evidence_status(work_item_id)
                self.project_status(work_item_id)
        return WorkflowStartResult(state, provider.request_count, last_kind, error_code)

    def dispatch_fake(self, work_item_id: str) -> WorkerTurn:
        """Run the host-owned offline start fixture through the real B worker.

        The authenticated service records a non-replayable start intent first.
        Neither an HTTP client nor a discussion message can choose this response
        or enable tools. This explicit control proves dispatch, not repair.
        """
        response = json.dumps(
            {
                "kind": "ask_human",
                "args": {
                    "question": (
                        "The isolated repair executor is not configured. "
                        "Provide the reviewed C integration before repair execution."
                    ),
                    "answer_contract": "An approved isolated-executor integration.",
                    "deadline_seconds": 60,
                },
            }
        )
        def execute():
            return self.run_fake_turn(work_item_id, response)

        return execute() if self.on_owner is None else self.on_owner(execute)

    def dispatch_tools(self, work_item_id: str) -> tuple[JobObservation, ...]:
        """Use an explicitly injected execution port, never a host-tool fallback.

        Current authority is checked before submit and after every observation.
        Inspection may establish termination after revocation, but cannot publish
        a late result or restart a worker. This does not verify Docker isolation.
        """
        if not self._reconciled:
            self.reconcile_pending()
        binding = self._binding(work_item_id)
        receipt = self._receipt(self.workspace.command(binding.command_id))
        if receipt is None:
            raise RuntimeBlocked("intake_receipt_unavailable")
        graph = self.controller.load(receipt)
        op_id = (derive_operation_id(graph.attempt.attempt_id, graph.attempt.last_durable_turn, 0)
                 if graph.attempt.last_durable_turn is not None else None)
        revision = self._op_revision(work_item_id, graph.attempt,
            self.runtime.get_operation(op_id) if op_id else None, binding.input_revision)
        try:
            return self.controller.dispatch_tools(
                receipt, authorize=lambda: revision is not None and self._workspace_authorized(
                    binding, receipt, input_revision=revision),
                binding=self.teammate_binding(work_item_id),
            )
        finally:
            if self.workspace.authorize_input(
                binding.command_id, for_dispatch=False,
                input_revision=self.workspace.work_item(work_item_id).input_revision,
            ):
                self.project_tool_observations(work_item_id)
                self.project_status(work_item_id)

    def project_tool_observations(self, work_item_id: str) -> int:
        """Project immutable operation facts, never an inferred test verdict."""
        binding = self._binding(work_item_id)
        command = self.workspace.command(binding.command_id)
        current = self.workspace.work_item(work_item_id).input_revision
        if not self.workspace.authorize_input(command.command_id, for_dispatch=False, input_revision=current):
            raise WorkspaceAuthorizationError(
                "Tool observation projection is outside current authority."
            )
        receipt = self._receipt(command)
        projected = 0
        graph = self.controller.load(receipt)
        for observed in self.controller.operation_observations(receipt):
            if self._op_revision(work_item_id, graph.attempt, self.runtime.get_operation(observed.operation_id),
                                 binding.input_revision) != current:
                continue
            payload = {
                "source_kind": "durable_operation_observation",
                "run_id": binding.run_id,
                "task_id": graph.task.task_id,
                "attempt_id": graph.attempt.attempt_id,
                "ok": observed.ok,
                "exit_code": observed.exit_code,
                "timed_out": observed.timed_out,
                "duration_ms": observed.duration_ms,
                "trusted_verdict": None,
                "isolation_acceptance": "not_established",
            }
            if self.controller.evidence is None and self.controller.tools is None:
                payload.update({
                    "operation_id": observed.operation_id,
                    "error_code": observed.error_code,
                    "safe_summary": observed.safe_summary,
                })
            projected += self.workspace.project(
                binding,
                observed.operation_id,
                "runtime_tool_observation",
                payload,
                **_rev_arg(current, binding.input_revision),
            )
        return projected

    def run_fake_transcript(
        self, work_item_id: str, responses: Sequence[str | Exception]
    ) -> tuple[WorkerTurn, ...]:
        """Pin a bounded fake transcript; every turn re-reserves and reauthorizes."""
        if isinstance(responses, (str, bytes)) or not 1 <= len(responses) <= 32:
            raise ValueError("Provide 1..32 explicit fake transcript responses.")
        outcomes = [self.run_fake_turn(work_item_id, responses)]
        while (
            len(outcomes) < len(responses)
            and self.ready(work_item_id)
            and self.runtime.get_task(self._binding(work_item_id).task_id).state
            in {"queued", "running"}
        ):
            outcomes.append(self.run_fake_turn(work_item_id))
        return tuple(outcomes)

    def project_evidence_status(self, work_item_id: str) -> int:
        """Publish only stage facts to the shared thread, never evidence details.

        An actor-authorized handoff is not necessarily readable by another
        human who can see the source discussion. Detail access belongs to the
        independently authorized evidence read, not the shared event stream.
        """
        binding = self._binding(work_item_id)
        command = self.workspace.command(binding.command_id)
        current = self.workspace.work_item(work_item_id).input_revision
        if not self.workspace.authorize_input(command.command_id, for_dispatch=False, input_revision=current):
            raise WorkspaceAuthorizationError("Evidence projection is outside current authority.")
        receipt = self._receipt(command)
        if receipt is None:
            raise RuntimeBlocked("intake_receipt_unavailable")
        self._verify_runtime_configuration(command, receipt)
        projected = 0
        for stage in self.controller.committed_stage_records(receipt):
            if (
                stage.source_claim_revision != binding.claim_revision
                or stage.source_input_revision != current
            ):
                continue
            projected += self.workspace.project(
                binding, stage.report_operation_id, "runtime_coding_stage",
                {
                    "source_kind": "durable_coding_stage",
                    "verdict": stage.verdict,
                    "reason_code": stage.reason_code,
                    **({"check_backend": stage.check_origin.backend} if stage.check_origin is not None else {}),
                    "root_final_validation": "pending",
                    "delivery_accepted": False,
                    "isolation_acceptance": "not_established",
                    "evidence_access": "requires_current_artifact_acl",
                },
                **_rev_arg(stage.source_input_revision, binding.input_revision),
            )
        if self.root_final_records is not None:
            for final in self.root_final_records(receipt):
                if (final.source_claim_revision != binding.claim_revision
                        or final.source_input_revision != current):
                    continue
                projected += self.workspace.project(
                    binding, final.operation_id, "runtime_root_validation",
                    {"source_kind": "independent_root_check", "root_final_validation": final.root_final_validation,
                     "check_backend": final.check_origin.backend, "verdict": final.verdict,
                     "reason_code": final.reason_code, "delivery_accepted": False,
                     "evidence_access": "requires_current_artifact_acl"},
                    **_rev_arg(final.source_input_revision, binding.input_revision),
                )
        return projected

    def evidence_view(self, member: Member, work_item_id: str) -> dict[str, object]:
        """Read captured evidence only after per-reader, current scope checks.

        This endpoint resolves existing public durable records. It does not
        capture snapshots, re-run checks, score new claims, or grant artifact
        access through workspace membership. A missing or mismatching record
        yields no partially authorized IDs, hashes, paths, or captured output.
        """
        item = self.workspace.get_item(member, work_item_id)
        result: dict[str, object] = {
            "work_item_id": item.work_item_id,
            "available": False,
            "coding_stages": (),
            "execution_outcome": item.execution_outcome,
            "delivery_state": item.delivery_state,
            "delivery_accepted": item.delivery_accepted,
            "isolation_acceptance": "not_established",
        }
        bindings = self.workspace.bindings(work_item_id)
        if not bindings:
            return result
        binding = self._binding(work_item_id)
        command = self.workspace.command(binding.command_id)
        if command is None:
            raise WorkspaceAuthorizationError("Evidence is unavailable.")
        receipt = self._receipt(command)
        if receipt is None:
            raise WorkspaceAuthorizationError("Evidence is unavailable.")
        self._verify_runtime_configuration(command, receipt)
        graph = self.controller.load(receipt)
        result.update({
            "run_state": graph.run.state,
            "task_state": graph.task.state,
            "root_task_state": graph.root_task.state,
        })
        stages = self.controller.committed_stage_records(receipt)
        details = []
        with self.runtime.transaction() as tx:
            for stage in stages:
                handoff = tx.get_handoff(stage.handoff_id)
                if (
                    handoff is None
                    or stage.source_claim_revision != item.claim_revision
                    or stage.source_input_revision != item.input_revision
                    or (stage.run_id, stage.task_id, stage.attempt_id, stage.generation)
                    != (binding.run_id, graph.task.task_id, graph.attempt.attempt_id, graph.task.current_generation)
                    or (handoff.run_id, handoff.task_id, handoff.attempt_id, handoff.generation)
                    != (stage.run_id, stage.task_id, stage.attempt_id, stage.generation)
                    or {ref.artifact_id: ref.content_hash for ref in handoff.artifact_refs}
                    != {ref.artifact_id: ref.content_hash for ref in stage.artifact_refs}
                    or {check.operation_id for check in handoff.checks} != set(stage.required_check_ids)
                    or not handoff.artifact_refs
                    or not handoff.checks
                    or graph.attempt.state != "ended"
                    or handoff.worker_exit_reason != graph.attempt.exit_reason
                ):
                    raise WorkspaceAuthorizationError("Evidence is unavailable.")
                for reference in handoff.artifact_refs:
                    artifact = tx.get_artifact(reference.artifact_id)
                    if (
                        artifact is None
                        or (
                            artifact.run_id, artifact.project_id, artifact.creation_attempt_id,
                            artifact.generation, artifact.content_hash, artifact.base_revision,
                        ) != (
                            graph.run.run_id, graph.run.project_id, graph.attempt.attempt_id,
                            graph.attempt.generation, reference.content_hash, handoff.base_snapshot,
                        )
                        or not any(
                            entry.principal_id == member.user_id and "read" in entry.rights
                            for entry in artifact.acl
                        )
                    ):
                        raise WorkspaceAuthorizationError("Evidence is unavailable.")
                for check in handoff.checks:
                    operation = tx.get_operation(check.operation_id)
                    if (
                        operation is None
                        or operation.state not in {"completed", "failed"}
                        or operation.result is None
                        or operation.fence != self.controller.fence(graph.attempt)
                        or check.checked_snapshot != stage.candidate_snapshot
                        or any(
                            getattr(operation.result, name) != getattr(check, name)
                            for name in type(operation.result).model_fields
                        )
                    ):
                        raise WorkspaceAuthorizationError("Evidence is unavailable.")
                details.append({"stage": stage, "handoff": handoff})
        # Recheck the member/history boundary before returning the complete view.
        self.workspace.get_item(member, work_item_id)
        result.update({"available": bool(details), "coding_stages": tuple(details)})
        if self.controller.fixed_review and len(details) == 1:
            from macp.runtime.review_stages import review_record

            observed = review_record(self.controller, receipt, graph.round_index)
            if observed is not None:
                stage = details[0]["stage"]
                reviewed, req = observed.report.evidence, observed.report.request
                if (reviewed.handoff != details[0]["handoff"] or reviewed.input_revision != item.input_revision
                        or reviewed.candidate != stage.artifact_refs[0] or reviewed.snapshot != stage.candidate_snapshot
                        or self.workspace.review_turn_for(req.attempt_id) != observed.turn):
                    raise WorkspaceAuthorizationError("The current advisory review is unavailable.")
                result["review"] = {
                    "stage": "rework_reviewer" if graph.round_index else "reviewer",
                    "reviewer_task_id": req.task_id, "reviewer_attempt_id": req.attempt_id,
                    "review_request_id": req.request_id, "candidate_sha256": reviewed.candidate.content_hash,
                    "snapshot_sha256": reviewed.snapshot.content_hash, "input_revision": reviewed.input_revision,
                    "claimed_outcome": observed.report.decision.args.claimed_outcome,
                }
        if self.root_final_records is not None and details and member.user_id == graph.run.owner_id:
            # The root check operates on exactly the artifact set whose current
            # ACL was verified above. Never expose raw results by thread membership.
            finals = self.root_final_records(receipt)
            for final in finals:
                if not any(
                    final.source_report_operation_id == value["stage"].report_operation_id
                    and final.handoff_id == value["stage"].handoff_id
                    and final.candidate_snapshot == value["stage"].candidate_snapshot
                    and final.artifact_refs == value["stage"].artifact_refs
                    and final.source_claim_revision == item.claim_revision
                    and final.source_input_revision == item.input_revision for value in details
                ):
                    raise WorkspaceAuthorizationError("Root evidence is unavailable.")
            result["root_checks"] = finals
        return result

    def delivery_target(self, member: Member, work_item_id: str):
        """An authorized human read; never launches a job or trusts a displayed stage."""
        if not self.controller.fixed_review:
            self.workspace.get_item(member, work_item_id)
            return None
        from macp.workspace.review_pipeline import delivery_target

        return delivery_target(self, member, work_item_id)

    def rework_feedback(self, binding: TeammateBinding) -> tuple[str, ...]:
        if not self.controller.fixed_review:
            return ()
        from macp.workspace.review_pipeline import rework_feedback

        return rework_feedback(self, binding)

    def review_resume_point(self, member: Member, work_item_id: str, *, dispatched=None):
        if not self.controller.fixed_review:
            return None
        from macp.workspace.review_pipeline import resume_point

        return resume_point(self, member, work_item_id, dispatched=dispatched)

    def project_review_supersession(self, work_item_id: str) -> bool:
        """Publish only current stale-stage guidance; cancelling/terminal wins."""
        item = self.workspace.work_item(work_item_id)
        if (not self.controller.fixed_review or item is None or item.cancel_requested
            or item.input_revision <= 1 or item.delivery_state not in {"in_progress", "in_review"}
            or not self.workspace.bindings(work_item_id)):
            return False
        binding = self._binding(work_item_id)
        command = self.workspace.command(binding.command_id)
        from macp.workspace.review_supersession import inspect

        if not self.workspace.authorize_input(binding.command_id, for_dispatch=False,
                                              input_revision=item.input_revision):
            return False  # A readable discussion is not authority to project the owner's execution.
        stale = inspect(self, binding, self._receipt(command),
                        self.workspace.member(binding.workspace_id, command.actor_id))
        return self.project_status(work_item_id) if stale else False

    def project_status(self, work_item_id: str) -> bool:
        """Project actual public task/attempt records, not an invented v1 event.

        Provider/schema failures may have no model decision and hence no command
        outbox. Their durable failed task/attempt is still reportable. The source
        kind is explicit; it is not claimed to be a generic v1 event stream.
        """
        binding = self._binding(work_item_id)
        command = self.workspace.command(binding.command_id)
        current = self.workspace.work_item(work_item_id).input_revision
        if not self.workspace.authorize_input(command.command_id, for_dispatch=False, input_revision=current):
            raise WorkspaceAuthorizationError(
                "Status projection is outside current authority."
            )
        graph = self.controller.load(self._receipt(command))
        waiting_reason = (
            graph.task.state
            if graph.task.state.startswith("waiting_")
            else graph.attempt.error_code
        )
        source = (
            f"{graph.attempt.attempt_id}:revision:{graph.task.revision}"
            f":root:{graph.root_task.revision}"
        )
        if current != binding.input_revision:
            source += f":input:{current}"
        if graph.task.state in {"waiting_for_tool", "failed"}:
            obsolete = self._superseded_tool_state(binding, graph, current)
            if obsolete and graph.task.state == "waiting_for_tool":
                waiting_reason = "superseded_tool_requires_reconciliation"
            elif obsolete == "cancelled" and not waiting_reason:
                waiting_reason = "corrected_workflow_requires_new_item"
        if graph.task.state == "queued":
            start = self.workspace.start_for_item(work_item_id)
            waiting_reason = (
                "explicit_start_required"
                if start is None
                else {
                    "dispatched": "dispatch_pending",
                    "uncertain": "dispatch_outcome_unknown",
                    "applied": "next_turn_ready",
                }[start.state]
            )
            # This is a state snapshot, not a new v1 event. A changed durable
            # start state has a distinct receipt even before the task advances.
            source += f":queued:{waiting_reason}"
        finals = self.root_final_records(graph.intake) if self.root_final_records is not None else ()
        finals = tuple(f for f in finals if f.source_input_revision == current)
        root_status = finals[-1].root_final_validation if finals else None
        if finals:
            source = stable_id("state", source + ":root-check:" + finals[-1].operation_id)
        if root_status == "accepted" and graph.run.state == "succeeded":
            waiting_reason = None
        elif root_status in {"inconclusive", "not_accepted"}:
            waiting_reason = "root_final_verification_not_established"
        elif graph.task.state == "succeeded" and graph.root_attempt.active_job_ids:
            waiting_reason = "root_final_verification_outcome_unknown"
        elif graph.task.state == "succeeded" and graph.run.state == "active":
            waiting_reason = "root_final_verification_pending"
        elif graph.task.state == "succeeded" and graph.run.state == "failed":
            # A later stage can exhaust the original budget after a successful
            # Coder handoff, before any final check exists. Keep the real cause.
            waiting_reason = graph.root_attempt.error_code or "root_final_verification_failed"
        terminal_root = graph.run.state in {"failed", "succeeded", "cancelled"}
        superseded = None
        if self.controller.fixed_review and current > 1 and not terminal_root and graph.task.state == "succeeded":
            from macp.workspace.review_supersession import inspect

            superseded = inspect(self, binding, graph.intake, self.workspace.member(binding.workspace_id, command.actor_id))
            if superseded:
                waiting_reason = superseded.reason
                source = stable_id("state", source + ":" + waiting_reason)
        root_error = graph.root_attempt.error_code if terminal_root and graph.task.state == "succeeded" else None
        if root_error or (terminal_root and not finals and graph.run.state != graph.task.state):
            # Preserve the identity of older, already-projected Week 2 snapshots.
            source += ":terminal-root"
        return self.workspace.project(
            binding,
            source,
            "runtime_state",
            {
                "source_kind": "durable_task_attempt",
                "run_id": graph.run.run_id,
                "task_id": graph.task.task_id,
                "attempt_id": graph.attempt.attempt_id,
                "run_state": graph.run.state,
                "task_state": graph.task.state,
                "root_task_state": graph.root_task.state,
                "root_final_validation": (
                    root_status or ("pending" if graph.run.state == "active" and not superseded else "not_accepted")
                ) if graph.task.state == "succeeded" else None,
                "delivery_accepted": False,
                "error_code": root_error or graph.attempt.error_code,
                "generation": graph.attempt.generation,
                "last_durable_turn": graph.attempt.last_durable_turn,
                "sandbox_verification": (
                    "fixture_check_recorded"
                    if any(
                        stage.check_origin is not None and stage.check_origin.backend == "docker"
                        and stage.source_input_revision == current
                        for stage in self.controller.committed_stage_records(graph.intake)
                    ) else "not_run"
                ),
            },
            execution_outcome=graph.run.state if terminal_root else graph.task.state,
            waiting_reason=waiting_reason,
            root_stage_complete=root_status == "accepted" and graph.run.state == "succeeded",
            **_rev_arg(current, binding.input_revision),
        )

    def project_notifications(self, work_item_id: str) -> int:
        binding = self._binding(work_item_id)
        command = self.workspace.command(binding.command_id)
        current = self.workspace.work_item(work_item_id).input_revision
        if not self.workspace.authorize_input(command.command_id, for_dispatch=False, input_revision=current):
            raise WorkspaceAuthorizationError(
                "Projection is outside current authority."
            )
        receipt = self._receipt(command)
        graph = self.controller.load(receipt) if self.controller.proposals is not None else None
        projected = 0
        for item in self.controller.notifications(receipt):
            # Only durable public outbox envelopes are available through v1.
            # No fabricated generic event feed or private SQLite read is used.
            if (
                item.kind != "deliver_message"
                or item.destination_id != command.actor_id
                or command.actor_id not in item.payload.recipient_ids
                or graph is not None and is_proposal_message(item, graph)
            ):
                continue
            attempt = self.runtime.get_attempt(item.originating_attempt_id)
            revision = (self._op_revision(work_item_id, attempt, self.runtime.get_operation(item.operation_id),
                                          binding.input_revision) if attempt else None)
            if (revision is not None and revision != current) or (revision is None and current != binding.input_revision):
                continue
            payload = {
                "run_id": binding.run_id,
                "task_id": item.payload.task_id or (attempt.task_id if attempt else binding.task_id),
            }
            if self.controller.evidence is None and self.controller.tools is None:
                payload["message"] = item.payload.model_dump(mode="json")
            else:
                # A model that saw an owner-only artifact can quote its ID or
                # content in ordinary prose. Shared source-thread access must
                # not launder that private evidence into a broader audience.
                payload.update({
                    "source_kind": "durable_worker_notification",
                    "notification": "worker_update_recorded",
                    "evidence_access": "requires_current_artifact_acl",
                })
            projected += self.workspace.project(
                binding,
                item.event_id,
                "runtime_message",
                payload,
                # A message projection is immutable even if execution advances
                # before reconnect. Current status has its own revision receipt.
                **_rev_arg(current, binding.input_revision),
            )
            self.controller.acknowledge(receipt, item)
        return projected

    def cancel(self, work_item_id: str) -> bool:
        item = self.workspace.work_item(work_item_id)
        if item is None or not item.cancel_requested:
            raise WorkspaceAuthorizationError("Cancellation must be committed first.")
        command = self.workspace.command_for_item(work_item_id)
        receipt = self._receipt(command) if command is not None else None
        if receipt is not None:
            self._verify_runtime_configuration(command, receipt)
        cleaned = receipt is None or self.controller.cancel(receipt)
        if receipt is not None:
            tools = self.controller.tools
            if tools is not None and tools.revoke_execution_scope is not None and self.workspace.bindings(work_item_id):
                graph = self.controller.load(receipt)
                # Revoke every admitted scope after the v1 stop was committed.
                # This also reaches in-flight submissions without a v1 job ID.
                # A stop request alone is not evidence the external work ended.
                for _task, _session, _grant, attempt in self.controller.execution_members(graph):
                    tools.revoke_execution_scope(receipt.run_id, self.controller.fence(attempt))
        if not cleaned and self.controller.tools is not None:
            try:
                # Revocation was committed above. This may only observe/cancel
                # already known work; it cannot submit a new tool or publish a
                # result after cancellation. Unknown no-job submissions stay held.
                self.controller.dispatch_tools(receipt, authorize=lambda: False)
                cleaned = self.controller.cancel(receipt)
            except RuntimeBlocked:
                cleaned = False
        if cleaned:
            outcome = "cancelled"
            if receipt is not None:
                with self.runtime.transaction() as tx:
                    observed_run = tx.get_run(receipt.run_id)
                if observed_run is None:
                    raise RuntimeBlocked("cancelled_run_unavailable")
                outcome = observed_run.state
            self.workspace.acknowledge_cleanup(
                work_item_id,
                run_id=receipt.run_id
                if self.workspace.bindings(work_item_id)
                else None,
                execution_outcome=outcome,
            )
        return cleaned


class _ContextHost:
    """Seal only the original task message and eligible, authenticated corrections."""

    def __init__(self, bridge: WorkspaceBridge, binding: TeammateBinding) -> None:
        self.bridge, self.binding = bridge, binding
        item = bridge.workspace.work_item(binding.source.work_item_id)
        if not bridge.ready(item.work_item_id, runnable=True):
            raise WorkspaceAuthorizationError("Thread input is no longer authorized.")
        execution = bridge._binding(item.work_item_id)
        self.owner = bridge.workspace.member(item.workspace_id, binding.run.owner_id)
        source = bridge.workspace._visible_message(self.owner, item.source_message_id)
        self.rework = binding.task.task_id != execution.task_id
        self.messages: dict[ThreadMessageRef, Message] = {}
        self.source = self._seal(source, execution.input_revision, original=True)
        self.message = self.messages[self.source]
        receipt = bridge._receipt(bridge.workspace.command(execution.command_id))
        self.observations = {
            observed.operation_id: observed
            for observed in bridge.controller.operation_observations(receipt)
            if bridge._op_revision(item.work_item_id, binding.attempt,
                                   bridge.runtime.get_operation(observed.operation_id), execution.input_revision)
            == binding.source.input_revision
        }

    def _seal(self, source, revision, *, original=False):
        b = self.binding
        if source.sender_kind != "human" or source.thread_id != b.source.thread_id:
            raise WorkspaceAuthorizationError("The bound thread input is unavailable.")
        scope = b.run.run_id if original and not self.rework else b.attempt.attempt_id
        message_id = stable_id("message", scope + ":" + source.message_id)
        ref = ThreadMessageRef(workspace_message_id=source.message_id, input_revision=revision, message_id=message_id)
        message = Message(
            message_id=message_id, run_id=b.run.run_id, channel_id=b.grant.permitted_channels[0],
            sender_id=source.sender_id, recipient_ids=(b.session.agent_id,), sender_kind="human",
            type="human_request", correlation_id=None, reply_to=None, task_id=b.task.task_id,
            created_at=source.created_at, channel_sequence=(50_000 if self.rework else 1) if original
            else 1_000_000 + revision * 2 + int(self.rework), body=source.body,
        )
        with self.bridge.runtime.transaction() as tx:
            tx.put_message(message)
        self.messages[ref] = message
        return ref

    def current_input_revision(self, binding):
        if binding.task.task_id != self.binding.task.task_id:
            return None
        return self.bridge.workspace.get_item(self.owner, binding.source.work_item_id).input_revision

    def load_thread_inputs(self, binding, after_revision):
        revision = self.current_input_revision(binding)
        if revision is None or not self.authorize_context(binding):
            return None
        # Bound retained context independently of lifetime history. All pending
        # corrections must fit; project_turn_inputs rejects gaps/truncation.
        rows = self.bridge.workspace.revision_inputs(
            self.owner,
            binding.source.work_item_id,
            max(self.source.input_revision, revision - MAX_PENDING_CLARIFICATIONS),
        )
        corrections = tuple(self._seal(msg, rev) for rev, msg in rows)
        return ThreadInputs(revision=revision, messages=(self.source, *corrections),
                            corrections=corrections, observation_ids=tuple(self.observations))

    def authorize_context(self, binding: TeammateBinding) -> bool:
        expected = self.binding.model_copy(update={"source": self.binding.source.model_copy(
            update={"input_revision": binding.source.input_revision})})
        return binding == expected and self.bridge.ready(
            binding.source.work_item_id, runnable=True
        )

    def resolve_message(
        self, binding: TeammateBinding, source: ThreadMessageRef
    ) -> Message | None:
        return self.messages.get(source) if self.authorize_context(binding) else None

    def resolve_artifact(self, _binding, _artifact_id):
        return None

    def resolve_observation(self, binding, operation_id):
        if not self.authorize_context(binding):
            return None
        observed = self.observations.get(operation_id)
        if observed is None:
            return None
        from macp.workspace.host_notes import attempt_has_private_notes

        op = self.bridge.runtime.get_operation(operation_id)
        if attempt_has_private_notes(
            self.bridge.workspace, binding.source.work_item_id, binding.attempt.attempt_id,
            through_effect=op.identity.turn_index if op is not None else None,
        ):
            # A tool may echo earlier private model input. A withdrawal/edit
            # applies to the whole next prompt, including derived observations.
            return observed.model_copy(update={
                "safe_summary": "Tool observation recorded; private details are not shared.",
                "error_code": None, "stdout": None, "stderr": None, "artifact_ids": (),
            })
        return observed
