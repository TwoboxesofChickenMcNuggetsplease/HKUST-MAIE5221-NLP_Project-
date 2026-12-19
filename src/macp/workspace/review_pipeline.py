"""Connect authorized workspace inputs to the fixed Coder/Reviewer fixture.

The runner sees a bounded patch preview, filtered observations, and authorized
human corrections. Only host records (never the reviewer's prose) select a
stage, a root validation, or a human delivery target.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from queue import Empty, Queue

from macp.adapters.fake import FakeProvider
from macp.adapters.provider_usage import TurnFailure
from macp.agents.decisions import DecisionValidator
from macp.contracts.decisions import DecisionContext, OperationPolicy
from macp.contracts.domain import derive_operation_id
from macp.contracts.messages import Message
from macp.messaging.context import ArtifactPreview
from macp.runtime import review_stages as stages
from macp.runtime.coder_proposals import read_handoff, read_patch
from macp.runtime.engine import RuntimeBlocked, stable_id
from macp.runtime.host_wait import poll_controls
from macp.workspace import review_supersession
from macp.workspace.context_adapter import ThreadMessageRef
from macp.workspace.corrections import ThreadInputs
from macp.workspace.driver import WorkflowStartResult
from macp.workspace.models import DeliveryTarget
from macp.workspace.resume_control import ResumePoint
from macp.workspace.review import (
    ReviewEvidence,
    ReviewPair,
    ReviewPlan,
    synthesize_report,
)
from macp.workspace.teammates import TeammateBinding, TeammateProfile
from macp.workspace.turns import WorkspaceTurnRunner


def _source(bridge, work_id):
    execution = bridge._binding(work_id)
    command = bridge.workspace.command(execution.command_id)
    receipt = bridge._receipt(command)
    if receipt is None or receipt.run_id != execution.run_id:
        raise RuntimeBlocked("review_intake_unavailable")
    bridge._verify_runtime_configuration(command, receipt)
    return execution, command, receipt


def _reviewer(bridge, execution, *, expected=None):
    command = bridge.workspace.command(execution.command_id)
    member = bridge.workspace.member(execution.workspace_id, command.actor_id)
    actors = bridge.workspace.roster(member, execution.workspace_id)
    matches = [actor for actor in actors if actor.role == "reviewer" and actor.enabled]
    if (
        len(matches) != 1
        or expected is not None
        and (matches[0].teammate_id, matches[0].profile_id, matches[0].profile_version)
        != (expected.teammate_id, expected.profile_id, expected.profile_version)
    ):
        raise RuntimeBlocked("reviewer_not_available")
    return matches[0]


def _pair(bridge, work_id, execution, receipt, artifact_ids=()):
    coder = bridge.teammate_binding(work_id)
    graph = bridge.controller.load(receipt)
    child = stages.reviewer(bridge.controller, receipt, graph.round_index)
    if child is None:
        raise RuntimeBlocked("review_target_not_admitted")
    target = _reviewer(bridge, execution)
    task, session, grant, attempt = child
    reviewer = TeammateBinding(
        source=coder.source.model_copy(
            update={
                "teammate_id": target.teammate_id,
                "input_artifact_ids": artifact_ids,
            }
        ),
        teammate=TeammateProfile(
            teammate_id=target.teammate_id,
            role="reviewer",
            profile_id=target.profile_id,
            profile_version=target.profile_version,
        ),
        run=coder.run,
        task=task,
        attempt=attempt,
        session=session,
        grant=grant,
    )
    return ReviewPair(coder=coder, reviewer=reviewer)


def _evidence(bridge, execution, receipt):
    graph = bridge.controller.load(receipt)
    records = bridge.controller.committed_stage_records(receipt)
    handoffs = bridge.controller.committed_handoffs(receipt)
    current = bridge.workspace.work_item(execution.work_item_id)
    if (
        len(records) != 1
        or len(handoffs) != 1
        or len(records[0].artifact_refs) != 1
        or records[0].verdict != "accepted"
        or records[0].source_input_revision != current.input_revision
        or records[0].source_claim_revision != current.claim_revision
        or graph.task.state != "succeeded"
        or graph.attempt.exit_reason != "completed"
        or not all(
            c.ok and c.exit_code == 0 and c.timed_out is False
            for c in handoffs[0].checks
        )
    ):
        raise RuntimeBlocked("review_requires_current_captured_checks")
    (candidate,) = records[0].artifact_refs
    patch = read_patch(bridge.runtime, graph)
    proposal = read_handoff(bridge.runtime, graph)
    if (
        patch is None
        or proposal is None
        or patch[0].artifact_id != candidate.artifact_id
        or patch[0].content_hash != candidate.content_hash
        or not any(
            acl.principal_id == graph.reviewer_agent_id and acl.rights == ("read",)
            for acl in patch[0].acl
        )
    ):
        raise RuntimeBlocked("review_patch_not_authorized")
    pair = _pair(
        bridge, current.work_item_id, execution, receipt, (candidate.artifact_id,)
    )
    # A fresh Reviewer gets the same bounded correction window as the Coder.
    # Older input may roll off only if it was already acknowledged on this item.
    cursor = bridge.workspace.bounded_input_cursor(
        current.work_item_id,
        after_revision=execution.input_revision,
        input_revision=current.input_revision,
    )
    reader = pair.reviewer
    pair = pair.model_copy(
        update={
            "reviewer": reader.model_copy(
                update={
                    "source": reader.source.model_copy(
                        update={"input_revision": cursor}
                    )
                }
            )
        }
    )
    return ReviewEvidence(
        pair=pair,
        input_revision=current.input_revision,
        handoff_proposal=proposal,
        handoff=handoffs[0],
        snapshot=records[0].candidate_snapshot,
        required_check_ids=records[0].required_check_ids,
    )


class _ReviewHost:
    def __init__(self, service, execution, receipt, evidence, identity):
        self.service = service
        self.bridge, self.execution, self.receipt = service.bridge, execution, receipt
        self.evidence, self.identity = evidence, identity
        self.binding = evidence.pair.reviewer
        self.refreshed = self.binding.model_copy(
            update={
                "source": self.binding.source.model_copy(
                    update={"input_revision": evidence.input_revision}
                )
            }
        )
        self.messages = {}

    def snapshot(self, binding):
        # Marshalled by _OwnerProxy: neither SQLite store may be used from
        # the asynchronous Reviewer thread.
        return self.bridge.note_host.snapshot_for_turn(binding, authorize=self.authorize_context)

    def authorized(self):
        return (
            self.bridge._workspace_authorized(
                self.execution,
                self.receipt,
                input_revision=self.evidence.input_revision,
            )
            and _reviewer(
                self.bridge, self.execution, expected=self.binding.teammate
            ).enabled
        )

    def authorize_context(self, binding):
        if binding not in (self.binding, self.refreshed) or not self.authorized():
            return False
        graph = self.bridge.controller.load(self.receipt)
        with self.bridge.runtime.transaction() as tx:
            return stages.live_request(
                self.bridge.controller,
                tx,
                graph,
                binding,
                self.identity,
                self.authorized,
            )

    def current_input_revision(self, binding):
        if binding != self.binding:
            return None
        return self.bridge.workspace.work_item(
            self.execution.work_item_id
        ).input_revision

    def load_thread_inputs(self, binding, after_revision):
        if not self.authorize_context(binding):
            return None
        ws = self.bridge.workspace
        member = ws.member(
            self.execution.workspace_id, ws.command(self.execution.command_id).actor_id
        )
        corrections = ws.revision_inputs(
            member, self.execution.work_item_id, after_revision
        )
        refs = []
        for revision, source in corrections:
            ref = ThreadMessageRef(
                workspace_message_id=source.message_id,
                input_revision=revision,
                message_id=stable_id(
                    "message", binding.attempt.attempt_id + ":" + source.message_id
                ),
            )
            msg = Message(
                message_id=ref.message_id,
                run_id=binding.run.run_id,
                task_id=binding.task.task_id,
                channel_id=binding.grant.permitted_channels[0],
                sender_id=source.sender_id,
                sender_kind="human",
                type="human_request",
                recipient_ids=(binding.session.agent_id,),
                correlation_id=None,
                reply_to=None,
                created_at=source.created_at,
                channel_sequence=revision,
                body=source.body,
            )
            with self.bridge.runtime.transaction() as tx:
                tx.put_message(msg)
            self.messages[ref] = msg
            refs.append(ref)
        return ThreadInputs(
            revision=self.current_input_revision(binding),
            messages=tuple(refs),
            corrections=tuple(refs),
        )

    def resolve_message(self, binding, ref):
        return self.messages.get(ref) if self.authorize_context(binding) else None

    def resolve_artifact(self, binding, artifact_id):
        if (
            artifact_id != self.evidence.candidate.artifact_id
            or not self.authorize_context(binding)
        ):
            return None
        graph = self.bridge.controller.load(self.receipt)
        patch = read_patch(self.bridge.runtime, graph)
        if patch is None or not any(
            e.principal_id == binding.session.agent_id and e.rights == ("read",)
            for e in patch[0].acl
        ):
            return None
        # An ACL persisted by an earlier writer is not blanket consent to share.
        # Recheck the candidate against the producer's own receipt history on read.
        if not self.service._can_share_patch(self.execution.work_item_id, graph, patch[1].args.text):
            return None
        return ArtifactPreview(
            artifact_id=artifact_id,
            sha256=patch[0].content_hash,
            preview=patch[1].args.text,
        )

    def resolve_observation(self, binding, operation_id):
        if not self.authorize_context(binding):
            return None
        return next(
            (c for c in self.evidence.handoff.checks if c.operation_id == operation_id),
            None,
        )

    def authorize_workspace_turn(self, inputs, identity, turn_index, retry, phase):
        return (
            identity == self.identity
            and turn_index == 0
            and retry is None
            and inputs.review == self.evidence
            and self.authorize_context(self.binding)
        )


class _OwnerProxy:
    """Evo runs asynchronously; both SQLite stores are owned by the outer loop."""

    def __init__(self):
        self.calls = Queue()

    def __getattr__(self, name):
        def invoke(*args):
            future = Future()
            self.calls.put((name, args, future))
            return future.result()

        return invoke


def _model_turn(controller, runner, host, proxy, identity):
    if controller._model_active:
        raise RuntimeBlocked("review_model_slot_unavailable")
    controller._model_active, controller._model_run_id = True, identity.run_id
    controller.max_observed_model_concurrency = max(
        1, controller.max_observed_model_concurrency
    )
    try:
        with ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="macp-reviewer"
        ) as executor:
            future = executor.submit(
                lambda: asyncio.run(runner.run_turn(identity, turn_index=0))
            )
            while not future.done():
                poll_controls()
                try:
                    name, args, pending = proxy.calls.get(timeout=0.01)
                except Empty:
                    continue
                try:
                    pending.set_result(getattr(host, name)(*args))
                except Exception as exc:  # noqa: BLE001 - marshal the owner callback failure to the adapter.
                    pending.set_exception(exc)
            return future.result()
    finally:
        controller._model_active, controller._model_run_id = False, None


def _review(service, execution, receipt, evidence, refresh, started_count):
    bridge = service.bridge
    controller = bridge.controller
    identity = stages.release(controller, receipt, evidence=evidence, authorize=refresh)
    # Running child snapshots are distinct from the reserved, not-runnable target.
    evidence = _evidence(bridge, execution, receipt)
    host = _ReviewHost(service, execution, receipt, evidence, identity)
    refs = frozenset((evidence.candidate.artifact_id, *evidence.required_check_ids))
    validator = DecisionValidator(
        context=DecisionContext(
            policy=OperationPolicy(
                version="mvp_policy_v1", enabled_operations=("report_result",)
            ),
            run_policy_version="mvp_policy_v1",
            known_profile_ids=frozenset(),
            known_reference_ids=refs,
            known_capabilities=frozenset(),
            tool_argument_models={},
            tool_reference_validators={},
            authorize=lambda decision: decision.kind == "report_result",
        ),
        visible_reference_ids=refs,
    )
    changes = (
        service.review_mode == "request_changes"
        and not controller.load(receipt).round_index
    )
    proposal = {
        "kind": "report_result",
        "args": {
            "artifact_ids": [evidence.candidate.artifact_id],
            "check_operation_ids": list(evidence.required_check_ids),
            "summary": "Review of the authorized patch and captured check.",
            "claimed_outcome": "partial" if changes else "completed",
            "remaining_issues": [
                "Add a short comment explaining that the last element is included."
                if service.fixture_id == "inclusive-sum" else
                "Add a short comment explaining that capitalization is preserved."
            ]
            if changes
            else [],
        },
    }
    provider = FakeProvider([json.dumps(proposal)])
    proxy = _OwnerProxy()
    runner = WorkspaceTurnRunner(
        evidence.pair.reviewer, validator, provider, host=proxy, review=evidence,
        notes=proxy if bridge.note_host is not None else None,
    )
    started = datetime.now(UTC)
    try:
        turn = _model_turn(controller, runner, host, proxy, identity)
    finally:
        started_count[0] += provider.request_count
        if runner.receipts:
            stages.account(controller, runner.receipts[-1], started)
            bridge.workspace.remember_review_turn(
                execution.work_item_id, runner.receipts[-1]
            )
    if turn.receipt.error_code is not None or not host.authorize_context(host.binding):
        raise RuntimeBlocked(turn.receipt.error_code or "review_authority_lost")
    result = stages.ReviewRecord(report=turn.review_report(), turn=turn.receipt)
    stages.commit(controller, receipt, result, authorize=host.authorized)
    return result


def _acknowledge(bridge, execution, receipt, record):
    """Recoverable extension receipt after the immutable v1 reviewer commit."""
    turn = record.turn
    req = turn.identity
    seen = turn.corrections
    member = bridge.workspace.member(
        execution.workspace_id, bridge.workspace.command(execution.command_id).actor_id
    )
    after = turn.input_revision - len(seen)
    bodies = tuple(
        hashlib.sha256(msg.body.encode("utf-8")).hexdigest()
        for rev, msg in bridge.workspace.revision_inputs(
            member, execution.work_item_id, after
        )
        if rev <= turn.input_revision
    )

    def verify(r, t, a, q):
        index = bridge.controller.load(receipt).round_index
        return (r, t, a, q) == (
            req.run_id,
            req.task_id,
            req.attempt_id,
            req.request_id,
        ) and (stages.review_record(bridge.controller, receipt, index) == record)

    bridge.workspace.acknowledge_input(
        execution.work_item_id,
        run_id=req.run_id,
        task_id=req.task_id,
        attempt_id=req.attempt_id,
        request_id=req.request_id,
        input_revision=turn.input_revision,
        after_revision=after,
        message_hashes=bodies,
        projected_message_hashes=tuple(x.message_sha256 for x in seen),
        verify_attempt=verify,
    )


def _project(bridge, execution, stage, source, revision, *, review=False):
    bridge.workspace.project(
        execution,
        source,
        "fixed_pipeline_stage",
        {"stage": stage},
        source_input_revision=revision,
        stage=stage,
        delivery_state="in_review" if review else "in_progress",
    )


def advance(service, work_id, *, resume_command=None):
    bridge = service.bridge
    controller = bridge.controller
    execution, command, receipt = _source(bridge, work_id)
    member = bridge.workspace.member(execution.workspace_id, command.actor_id)
    requests = [0]
    result = WorkflowStartResult("applied", 0, "report_result", None)
    try:
        for _ in range(2):
            poll_controls()
            current = bridge.workspace.work_item(work_id)
            revision = current.input_revision

            def authorized(revision=revision):
                return (
                    bridge._workspace_authorized(
                        execution, receipt, input_revision=revision
                    )
                    and _reviewer(bridge, execution).enabled
                )

            if not authorized():
                raise RuntimeBlocked("review_authority_denied")
            graph = controller.load(receipt)
            superseded = review_supersession.inspect(
                bridge, execution, receipt, member, dispatched=resume_command
            )
            if superseded is not None:
                if (
                    superseded.point is None
                    or resume_command is None
                    or resume_command.point != superseded.point
                    or resume_command.work_item_id != work_id
                    or resume_command.state != "dispatched"
                    or bridge.workspace.resume_command(resume_command.command_id)
                    != resume_command
                ):
                    raise RuntimeBlocked(superseded.reason)
                # Normal start/reconcile never creates a human revision. The
                # authenticated claimant already journaled this exact boundary.
                stages.admit_stages(
                    controller,
                    receipt,
                    revision=1,
                    superseded=superseded.candidate,
                    authorize=lambda: (
                        authorized()
                        and bridge.workspace.resume_command(resume_command.command_id)
                        == resume_command
                    ),
                )
                graph = controller.load(receipt)
                _project(
                    bridge, execution, "rework_coder", graph.task.task_id, revision
                )
            if not graph.reviewer_task_id:
                stages.admit_stages(
                    controller, receipt, revision=0, authorize=authorized
                )
                graph = controller.load(receipt)
            bridge.workspace.remember_stages(
                execution, _pair(bridge, work_id, execution, receipt), graph.round_index
            )
            if graph.task.state != "succeeded":
                if (
                    graph.task.state != "queued"
                    or graph.attempt.last_durable_turn is not None
                ):
                    raise RuntimeBlocked("coder_outcome_requires_reconciliation")
                result = bridge.dispatch_workflow(work_id)
                requests[0] += result.model_requests
                if (
                    result.state != "applied"
                    or result.error_code
                    or result.decision_kind != "report_result"
                ):
                    return replace(result, model_requests=requests[0])
            evidence = _evidence(bridge, execution, receipt)
            stage = "rework_reviewer" if graph.round_index else "reviewer"
            _project(
                bridge,
                execution,
                stage,
                evidence.handoff.handoff_id,
                revision,
                review=True,
            )
            recorded = stages.review_record(controller, receipt, graph.round_index)
            if recorded is None:
                if not stages.allocation_available(
                    controller, controller.load(receipt), 1
                ):
                    stages.fail_budget(controller, controller.load(receipt), authorized)
                    bridge.project_status(work_id)
                    return WorkflowStartResult(
                        "applied",
                        requests[0],
                        result.decision_kind,
                        "root_budget_exhausted",
                    )
                recorded = _review(
                    service, execution, receipt, evidence, authorized, requests
                )
            _acknowledge(bridge, execution, receipt, recorded)
            # Independent readback at this boundary: never feed the newly returned
            # object to final validation unless the private durable envelope agrees.
            if stages.review_record(controller, receipt, graph.round_index) != recorded:
                raise RuntimeBlocked("review_result_not_durable")
            synthesis = synthesize_report(
                recorded.report.evidence,
                recorded.report,
                current_input_revision=bridge.workspace.work_item(
                    work_id
                ).input_revision,
                current_candidate=evidence.candidate,
            )
            if synthesis.args.claimed_outcome == "completed":
                return service._finish_fixture(
                    work_id,
                    replace(result, model_requests=requests[0]),
                    reviewed=recorded,
                )
            if synthesis.args.claimed_outcome != "partial" or graph.round_index:
                raise RuntimeBlocked("review_revision_limit_or_failed")
            if not stages.allocation_available(controller, controller.load(receipt), 6):
                stages.fail_budget(controller, controller.load(receipt), authorized)
                bridge.project_status(work_id)
                return WorkflowStartResult(
                    "applied",
                    requests[0],
                    result.decision_kind,
                    "root_budget_exhausted",
                )
            stages.admit_stages(
                controller, receipt, revision=1, authorize=authorized, prior=recorded
            )
            pair = _pair(bridge, work_id, execution, receipt)
            ReviewPlan(initial=recorded.report.evidence.pair).with_revision(
                recorded.report,
                pair,
                current_input_revision=revision,
                current_candidate=evidence.candidate,
            )
            bridge.workspace.remember_stages(execution, pair, 1)
            _project(
                bridge, execution, "rework_coder", pair.coder.task.task_id, revision
            )
    except (RuntimeBlocked, TurnFailure) as exc:
        return WorkflowStartResult(
            "uncertain",
            requests[0],
            result.decision_kind,
            exc.code if isinstance(exc, TurnFailure) else str(exc),
        )
    except (ValueError, RuntimeError):
        # This includes a conservative v1 budget/lease refusal. No fresh root,
        # further request, or accepted delivery follows uncertain observations.
        return WorkflowStartResult(
            "uncertain", requests[0], result.decision_kind, "review_stage_unavailable"
        )
    return WorkflowStartResult(
        "uncertain", requests[0], result.decision_kind, "review_revision_limit"
    )


def rework_feedback(bridge, binding):
    execution, _, receipt = _source(bridge, binding.source.work_item_id)
    graph = bridge.controller.load(receipt)
    if not graph.round_index:
        return ()
    if (
        binding.task.task_id != graph.task.task_id
        or binding.attempt.attempt_id != graph.attempt.attempt_id
        or binding.source.claim_revision != execution.claim_revision
    ):
        raise RuntimeBlocked("rework_feedback_not_authorized")
    if review_supersession.admitted_by_human(
        bridge, execution, receipt, binding.source.input_revision
    ):
        return ()  # The real human messages are independently projected as corrections.
    recorded = stages.review_record(bridge.controller, receipt, 0)
    if (
        recorded is None
        or recorded.report.decision.args.claimed_outcome != "partial"
        or recorded.report.evidence.input_revision != binding.source.input_revision
    ):
        raise RuntimeBlocked("rework_feedback_not_authorized")
    # The prior report is private coordinator evidence. A Reviewer can quote
    # or paraphrase its private input in any finding; do not pass generated
    # prose to a different role unless the actual sent request proves it clean.
    turn = bridge.workspace.review_turn_for(recorded.turn.identity.attempt_id)
    if (turn is None or turn != recorded.turn or turn.identity != recorded.report.request
            or not turn.model_request or not turn.model_request.request_attempts or turn.included_notes != ()):
        return ("The Reviewer requested a revision; private findings are not shared.",)
    return recorded.report.decision.args.remaining_issues


def resume_point(bridge, member, work_id, *, dispatched=None):
    item = bridge.workspace.get_item(member, work_id)
    if item.cancel_requested or item.delivery_state not in {"in_progress", "in_review"}:
        return None
    execution, _, receipt = _source(bridge, work_id)
    if item.owner_id != member.user_id or not bridge._workspace_authorized(
        execution, receipt, input_revision=item.input_revision
    ):
        return None
    graph = bridge.controller.load(receipt)
    superseded = review_supersession.inspect(
        bridge, execution, receipt, member, dispatched=dispatched
    )
    if superseded is not None:
        return superseded.point
    if (
        graph.run.state != "active"
        or graph.run.wall_deadline_at <= datetime.now(UTC)
        or graph.root_task.state != "queued"
        or graph.root_attempt.active_job_ids
        or graph.attempt.active_job_ids
        or bridge.runtime.get_operation(
            derive_operation_id(graph.root_attempt.attempt_id, 0, 0)
        )
        is not None
    ):
        return None
    if (
        graph.round_index == 1
        and graph.task.state == "queued"
        and graph.attempt.state == "pending"
    ):
        record = stages.review_record(bridge.controller, receipt, 0)
        with bridge.runtime.transaction() as tx:
            hold = tx.get_reservation(
                stable_id("reservation", graph.attempt.attempt_id + ":turn:0")
            )
        if (
            hold is not None
            or graph.attempt.last_durable_turn is not None
            or not (
                review_supersession.admitted_by_human(
                    bridge, execution, receipt, item.input_revision
                )
                or record is not None
                and record.report.decision.args.claimed_outcome == "partial"
                and record.turn.input_revision == item.input_revision
            )
        ):
            return None
        return ResumePoint(
            kind="review",
            run_id=receipt.run_id,
            task_id=graph.task.task_id,
            attempt_id=graph.attempt.attempt_id,
            generation=graph.attempt.generation,
            turn=0,
            input_revision=item.input_revision,
        )
    if graph.task.state != "succeeded":
        return None
    try:
        evidence = _evidence(bridge, execution, receipt)
    except (TurnFailure, ValueError, RuntimeError):
        return None
    reviewer = evidence.pair.reviewer
    record = stages.review_record(bridge.controller, receipt, graph.round_index)
    if record is None:
        if reviewer.task.state != "queued" or reviewer.attempt.state != "pending":
            return None
    elif (
        record.report.evidence.candidate != evidence.candidate
        or record.turn.input_revision != item.input_revision
    ):
        return None
    return ResumePoint(
        kind="review",
        run_id=receipt.run_id,
        task_id=reviewer.task.task_id,
        attempt_id=reviewer.attempt.attempt_id,
        generation=reviewer.attempt.generation,
        turn=1 if record else 0,
        input_revision=item.input_revision,
    )


def delivery_target(bridge, member, work_id):
    """Do not expose any candidate/check IDs without that reader's current ACL."""
    item = bridge.workspace.get_item(member, work_id)
    if (
        item.cancel_requested
        or item.delivery_state == "closed"
        or not bridge.workspace.bindings(work_id)
    ):
        return None
    execution, _, receipt = _source(bridge, work_id)
    graph = bridge.controller.load(receipt)
    # No current root success means no target. In particular, do not even
    # dereference an old candidate's evidence after a human supersedes it.
    if graph.run.state != "succeeded":
        return None
    view = bridge.evidence_view(member, work_id)
    if (
        not view["available"]
        or view.get("run_state") != "succeeded"
        or view.get("root_task_state") != "succeeded"
        or view.get("task_state") != "succeeded"
        or len(view["coding_stages"]) != 1
        or len(view.get("root_checks", ())) != 1
    ):
        return None
    stage = view["coding_stages"][0]["stage"]
    final = view["root_checks"][0]
    record = stages.review_record(bridge.controller, receipt, graph.round_index)
    if (
        record is None
        or bridge.workspace.review_turn_for(record.turn.identity.attempt_id)
        != record.turn
        or record.report.decision.args.claimed_outcome != "completed"
        or record.turn.input_revision != item.input_revision
        or record.report.evidence.input_revision != item.input_revision
        or record.report.evidence.handoff != view["coding_stages"][0]["handoff"]
        or record.report.evidence.candidate != stage.artifact_refs[0]
        or record.report.evidence.snapshot != stage.candidate_snapshot
        or record.report.evidence.required_check_ids != stage.required_check_ids
        or stage.verdict != "accepted"
        or stage.check_origin is None
        or stage.check_origin.backend != "docker"
        or final.root_final_validation != "accepted"
        or final.verdict != "passed"
        or final.observation.exit_code != 0
        or not final.observation.ok
        or final.observation.timed_out is not False
        or final.check_origin != stage.check_origin
        or final.source_report_operation_id != stage.report_operation_id
    ):
        return None
    return DeliveryTarget(
        work_item_id=work_id,
        run_id=receipt.run_id,
        claim_revision=execution.claim_revision,
        input_revision=item.input_revision,
        candidate_sha256=stage.artifact_refs[0].content_hash,
        snapshot_sha256=stage.candidate_snapshot.content_hash,
        coder_check_operation_ids=stage.required_check_ids,
        root_check_operation_ids=(final.operation_id,),
        reviewer_task_id=record.report.request.task_id,
        reviewer_attempt_id=record.report.request.attempt_id,
        review_request_id=record.report.request.request_id,
    )
