"""Recoverable collaboration-to-v1 bridge; no cross-store atomicity is claimed."""

from __future__ import annotations

import json
from collections.abc import Sequence

from macp.adapters.fake import FakeProvider
from macp.agents.runner import WorkerTurn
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
from macp.workspace.driver import (
    CoderStepContext,
    CoderWorkflowConfig,
    ScriptedCoderProvider,
    WorkflowStartResult,
    WorkflowStepUnavailable,
)
from macp.workspace.models import ExecutionBinding, Member, WorkspaceCommand
from macp.workspace.store import WorkspaceAuthorizationError, WorkspaceStore
from macp.workspace.teammates import (
    TeammateBinding,
    TeammateProfile,
    WorkspaceAssignment,
)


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
        self.root_final_records = None  # Optional trusted, read-only owner receipt resolver.
        self.controller = RuntimeController(
            runtime, tools=tools, evidence=evidence, exports=exports, proposals=proposals
        )
        self._reconciled = False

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
                ):
                    self.controller.wake_parent(receipt)
                if self.workspace.authorize_command(
                    command.command_id, for_dispatch=False
                ):
                    self.project_notifications(command.work_item_id)
                    self.project_tool_observations(command.work_item_id)
                    self.project_evidence_status(command.work_item_id)
                    self.project_status(command.work_item_id)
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
        for command in self.workspace.all_commands():
            if not self.workspace.bindings(command.work_item_id):
                continue
            receipt = self._receipt(command)
            if receipt is None:
                raise RuntimeBlocked("bound_intake_unavailable")
            if self.controller.sweep_deadline(receipt):
                expired += 1
                if self.workspace.authorize_command(
                    command.command_id, for_dispatch=False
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
            if not self.workspace.authorize_command(binding.command_id):
                return False
            command = self.workspace.command(binding.command_id)
            receipt = self._receipt(command)
            if receipt is None or receipt.run_id != binding.run_id:
                return False
            self._verify_runtime_configuration(command, receipt)
            graph = self.controller.load(receipt)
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

    def _workspace_authorized(
        self, binding: ExecutionBinding, receipt: IntakeReceipt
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
                or not self.workspace.authorize_command(binding.command_id)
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
        return TeammateBinding(
            source=WorkspaceAssignment(
                workspace_id=binding.workspace_id,
                work_item_id=work_item_id,
                thread_id=item.thread_id,
                teammate_id=binding.teammate_id,
                claim_revision=binding.claim_revision,
                input_revision=binding.input_revision,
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

    def _worker_projection(self, binding: TeammateBinding) -> WorkspaceProjection:
        host = _ContextHost(self, binding)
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
    ) -> WorkerTurn:
        work_item_id = binding.source.work_item_id
        execution = self._binding(work_item_id)
        receipt = self._receipt(self.workspace.command(execution.command_id))
        if receipt is None:
            raise RuntimeBlocked("intake_receipt_unavailable")
        try:
            result = self.controller.run_fake_turn(
                binding,
                projection,
                response,
                authorize=lambda: self._workspace_authorized(execution, receipt),
                provider=provider,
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
            if self.workspace.authorize_command(
                execution.command_id, for_dispatch=False
            ):
                self.project_notifications(work_item_id)
                self.project_tool_observations(work_item_id)
                self.project_evidence_status(work_item_id)
                self.project_status(work_item_id)
        return result

    def dispatch_workflow(self, work_item_id: str) -> WorkflowStartResult:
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
            if graph.attempt.last_durable_turn is not None:
                raise RuntimeBlocked("workflow_resume_deferred")
            for index, step in enumerate(workflow.steps):
                # start repeats current scope/lease/deadline and unresolved-job
                # admission before building even a callback's bounded view.
                binding = self.start(work_item_id)
                projection = self._worker_projection(binding)
                graph = self.controller.load(receipt)
                candidate = self.controller.authorized_candidate(
                    binding, authorize=lambda: self._workspace_authorized(execution, receipt)
                )
                context = CoderStepContext(
                    turn_index=index,
                    context=projection.context,
                    owner_id=graph.run.owner_id,
                    root_task_id=graph.root_task.task_id,
                    root_agent_id=graph.root_session.agent_id,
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
                    provider=provider if index == 0 else None,
                    dispatch_tools=False,
                )
                last_kind = None if turn.decision is None else turn.decision.kind
                error_code = turn.error_code
                graph = self.controller.load(receipt)
                if (
                    graph.attempt.last_durable_turn != index
                    and graph.task.state not in {"failed", "succeeded", "cancelled"}
                ):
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
                project_allowed = self.workspace.authorize_command(
                    execution.command_id, for_dispatch=False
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
        return self.run_fake_turn(work_item_id, response)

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
        try:
            return self.controller.dispatch_tools(
                receipt, authorize=lambda: self._workspace_authorized(binding, receipt),
                binding=self.teammate_binding(work_item_id),
            )
        finally:
            if self.workspace.authorize_command(
                binding.command_id, for_dispatch=False
            ):
                self.project_tool_observations(work_item_id)
                self.project_status(work_item_id)

    def project_tool_observations(self, work_item_id: str) -> int:
        """Project immutable operation facts, never an inferred test verdict."""
        binding = self._binding(work_item_id)
        command = self.workspace.command(binding.command_id)
        if not self.workspace.authorize_command(command.command_id, for_dispatch=False):
            raise WorkspaceAuthorizationError(
                "Tool observation projection is outside current authority."
            )
        receipt = self._receipt(command)
        projected = 0
        for observed in self.controller.operation_observations(receipt):
            payload = {
                "source_kind": "durable_operation_observation",
                "run_id": binding.run_id,
                "task_id": binding.task_id,
                "attempt_id": binding.attempt_id,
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
        if not self.workspace.authorize_command(command.command_id, for_dispatch=False):
            raise WorkspaceAuthorizationError("Evidence projection is outside current authority.")
        receipt = self._receipt(command)
        if receipt is None:
            raise RuntimeBlocked("intake_receipt_unavailable")
        self._verify_runtime_configuration(command, receipt)
        projected = 0
        for stage in self.controller.committed_stage_records(receipt):
            if (
                stage.source_claim_revision != binding.claim_revision
                or stage.source_input_revision != binding.input_revision
            ):
                raise WorkspaceAuthorizationError("Evidence source has been superseded.")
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
            )
        if self.root_final_records is not None:
            for final in self.root_final_records(receipt):
                if (final.source_claim_revision != binding.claim_revision
                        or final.source_input_revision != binding.input_revision):
                    raise WorkspaceAuthorizationError("Root evidence source has been superseded.")
                projected += self.workspace.project(
                    binding, final.operation_id, "runtime_root_validation",
                    {"source_kind": "independent_root_check", "root_final_validation": final.root_final_validation,
                     "check_backend": final.check_origin.backend, "verdict": final.verdict,
                     "reason_code": final.reason_code, "delivery_accepted": False,
                     "evidence_access": "requires_current_artifact_acl"},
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
            "delivery_accepted": False,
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
                    != (binding.run_id, binding.task_id, binding.attempt_id, graph.task.current_generation)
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

    def project_status(self, work_item_id: str) -> bool:
        """Project actual public task/attempt records, not an invented v1 event.

        Provider/schema failures may have no model decision and hence no command
        outbox. Their durable failed task/attempt is still reportable. The source
        kind is explicit; it is not claimed to be a generic v1 event stream.
        """
        binding = self._binding(work_item_id)
        command = self.workspace.command(binding.command_id)
        if not self.workspace.authorize_command(command.command_id, for_dispatch=False):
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
            waiting_reason = "root_final_verification_failed"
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
                    root_status or ("pending" if graph.run.state == "active" else "not_accepted")
                ) if graph.task.state == "succeeded" else None,
                "delivery_accepted": False,
                "error_code": graph.attempt.error_code,
                "generation": graph.attempt.generation,
                "last_durable_turn": graph.attempt.last_durable_turn,
                "sandbox_verification": (
                    "fixture_check_recorded"
                    if any(
                        stage.check_origin is not None and stage.check_origin.backend == "docker"
                        for stage in self.controller.committed_stage_records(graph.intake)
                    ) else "not_run"
                ),
            },
            execution_outcome=(graph.run.state if finals and graph.run.state in {"succeeded", "failed"} else graph.task.state),
            waiting_reason=waiting_reason,
            root_stage_complete=root_status == "accepted" and graph.run.state == "succeeded",
        )

    def project_notifications(self, work_item_id: str) -> int:
        binding = self._binding(work_item_id)
        command = self.workspace.command(binding.command_id)
        if not self.workspace.authorize_command(command.command_id, for_dispatch=False):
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
            payload = {
                "run_id": binding.run_id,
                "task_id": binding.task_id,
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
            tools = self.controller.tools
            if tools is not None and tools.revoke_execution_scope is not None and self.workspace.bindings(work_item_id):
                graph = self.controller.load(receipt)
                # The workspace stop is already durable. A private data-plane
                # stop never substitutes for actual termination/cleanup.
                tools.revoke_execution_scope(receipt.run_id, self.controller.fence(graph.attempt))
        cleaned = receipt is None or self.controller.cancel(receipt)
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
    """Project a single authorized immutable source, not all private history."""

    def __init__(self, bridge: WorkspaceBridge, binding: TeammateBinding) -> None:
        self.bridge, self.binding = bridge, binding
        item = bridge.workspace.work_item(binding.source.work_item_id)
        source = bridge.workspace.message(item.source_message_id)
        if not bridge.ready(item.work_item_id, runnable=True):
            raise WorkspaceAuthorizationError("Thread input is no longer authorized.")
        self.source = ThreadMessageRef(
            workspace_message_id=source.message_id,
            input_revision=item.input_revision,
            message_id=stable_id(
                "message", binding.run.run_id + ":" + source.message_id
            ),
        )
        self.message = Message(
            message_id=self.source.message_id,
            run_id=binding.run.run_id,
            channel_id=binding.grant.permitted_channels[0],
            sender_id=source.sender_id,
            recipient_ids=(binding.session.agent_id,),
            sender_kind="human",
            type="human_request",
            correlation_id=None,
            reply_to=None,
            task_id=binding.task.task_id,
            created_at=source.created_at,
            channel_sequence=1,
            body=source.body,
        )
        with bridge.runtime.transaction() as tx:
            tx.put_message(self.message)
        execution = bridge._binding(item.work_item_id)
        receipt = bridge._receipt(bridge.workspace.command(execution.command_id))
        self.observations = {
            observed.operation_id: observed
            for observed in bridge.controller.operation_observations(receipt)
        }

    def authorize_context(self, binding: TeammateBinding) -> bool:
        return binding == self.binding and self.bridge.ready(
            binding.source.work_item_id, runnable=True
        )

    def resolve_message(
        self, binding: TeammateBinding, source: ThreadMessageRef
    ) -> Message | None:
        return (
            self.message
            if self.authorize_context(binding) and source == self.source
            else None
        )

    def resolve_artifact(self, _binding, _artifact_id):
        return None

    def resolve_observation(self, binding, operation_id):
        if not self.authorize_context(binding):
            return None
        return self.observations.get(operation_id)
