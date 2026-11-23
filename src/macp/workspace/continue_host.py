"""Reconcile an explicit resume against both stores, without guessing an IO outcome."""

from __future__ import annotations

import json

from macp.contracts.domain import derive_operation_id
from macp.runtime.engine import RuntimeBlocked, stable_id
from macp.workspace.driver import WorkflowStartResult
from macp.workspace.models import utc_now
from macp.workspace.resume_control import ResumePoint
from macp.workspace.store import WorkspaceConflictError


def _recorded(bridge, work_id, graph):
    """Validate model reservations and distinguish request ordinals from v1 effect slots.

    For a given effect slot there may be observed superseded requests followed
    by one applied decision. An orphan reservation, missing receipt, or attempted
    external effect with no durable observation is never a resume ticket.
    """
    attempt = graph.attempt
    receipts = bridge.workspace.coder_receipts(work_id, attempt.attempt_id)
    boundaries = bridge.workspace.coder_boundaries(work_id, attempt.attempt_id)
    if not receipts or len(receipts) != len(boundaries):
        return None
    slot = 0
    prior_stale = False
    with bridge.runtime.transaction() as tx:
        for serial, (turn, boundary) in enumerate(
            zip(receipts, boundaries, strict=True)
        ):
            request, effect, stale, due, digest = boundary
            key = (
                attempt.attempt_id
                + f":turn:{slot}"
                + (f":corrected:{serial}" if prior_stale else "")
            )
            identity = turn.identity
            if (
                (
                    turn.turn_index,
                    effect,
                    request,
                    identity.run_id,
                    identity.task_id,
                    identity.attempt_id,
                    identity.session_id,
                    identity.agent_id,
                    identity.generation,
                    identity.request_id,
                    identity.budget_reservation_id,
                )
                != (
                    serial,
                    slot,
                    stable_id("request", key),
                    graph.run.run_id,
                    graph.task.task_id,
                    attempt.attempt_id,
                    graph.session.session_id,
                    graph.session.agent_id,
                    attempt.generation,
                    request,
                    stable_id("reservation", key),
                )
                or not turn.model_request
                or not turn.model_request.request_attempts
            ):
                return None
            hold = tx.get_reservation(identity.budget_reservation_id)
            if (
                hold is None
                or hold.kind != "model_request"
                or hold.request_id != request
                or hold.root_ledger_id != graph.run.root_ledger_id
                or hold.parent_reservation_id != (None if graph.single_root else graph.allocation.reservation_id)
                or hold.attempt_id != attempt.attempt_id
                or hold.state != "uncertain"
            ):
                return None
            if stale:
                if turn.error_code != "input_superseded" or digest or due:
                    return None
            else:
                op = tx.get_operation(derive_operation_id(attempt.attempt_id, slot, 0))
                if (
                    op is None
                    or turn.error_code is not None
                    or op.fence != bridge.controller.fence(attempt)
                    or op.identity.arguments_hash != digest
                ):
                    return None
                slot += 1
            prior_stale = stale
        next_key = (
            attempt.attempt_id
            + f":turn:{slot}"
            + (f":corrected:{len(receipts)}" if prior_stale else "")
        )
        if (
            slot
            != (
                0
                if attempt.last_durable_turn is None
                else attempt.last_durable_turn + 1
            )
            or tx.get_reservation(stable_id("reservation", next_key)) is not None
            or tx.get_operation(derive_operation_id(attempt.attempt_id, slot, 0))
            is not None
        ):
            return None
    return receipts[-1], boundaries[-1], slot


def resolve(service, member, work_id, *, dispatched=None):
    bridge = service.bridge
    item = bridge.workspace.get_item(member, work_id)
    if (
        item.owner_id != member.user_id
        or not bridge.workspace.bindings(work_id)
        or item.cancel_requested
        or item.delivery_state not in {"in_progress", "in_review"}
    ):
        return None
    execution = bridge._binding(work_id)
    receipt = bridge._receipt(bridge.workspace.command(execution.command_id))
    if receipt is None or not bridge._workspace_authorized(
        execution, receipt, input_revision=item.input_revision
    ):
        return None
    engine = bridge.controller
    graph = engine.load(receipt)
    now = utc_now()
    if (
        engine._model_active
        or graph.run.state != "active"
        or graph.run.wall_deadline_at <= now
        or graph.root_attempt.state != "running"
        or not graph.root_attempt.lease_owner
        or graph.root_attempt.lease_expires_at <= now
        or graph.root_attempt.active_job_ids
        or graph.root_grant.revocation_state != "active"
        or graph.root_grant.expires_at <= now
        or graph.attempt.active_job_ids
        or engine._unresolved_operations(graph)
    ):
        return None
    if graph.task.state == "succeeded" or (
        engine.fixed_review
        and graph.round_index == 1
        and graph.task.state == graph.root_task.state == "queued"
    ):
        return bridge.review_resume_point(member, work_id, dispatched=dispatched)
    if (
        graph.root_task.state != "waiting_for_children"
        or not engine.authorized(receipt)
        or graph.attempt.state != "running"
        or graph.attempt.lease_owner != graph.root_attempt.lease_owner
        or graph.attempt.lease_expires_at <= now
        or graph.task.state not in {"waiting_for_human", "running"}
    ):
        return None
    recorded = _recorded(bridge, work_id, graph)
    if recorded is None:
        return None
    last, (_, effect, stale, due, _), slot = recorded
    if item.input_revision <= last.input_revision:
        return None
    if graph.task.state == "waiting_for_human":
        if stale or not due or due <= now:
            return None
        op_id = derive_operation_id(graph.attempt.attempt_id, effect, 0)
        envelopes = [
            o
            for o in bridge.runtime.list_outbox(receipt.run_id)
            if o.operation_id == op_id
            and o.kind == "deliver_message"
            and o.originating_attempt_id == graph.attempt.attempt_id
            and o.destination_id == member.user_id
            and o.payload.recipient_ids == (member.user_id,)
        ]
        updates = bridge.workspace.revision_inputs(member, work_id, last.input_revision)
        if len(envelopes) != 1 or not any(
            msg.sender_id == member.user_id for _, msg in updates
        ):
            # Other authorized participants may clarify, but cannot impersonate
            # the human to whom the durable question was addressed.
            return None
        kind = "human"
    elif stale:
        kind = "revised_input"
    else:
        return None
    return ResumePoint(
        kind=kind,
        run_id=receipt.run_id,
        task_id=graph.task.task_id,
        attempt_id=graph.attempt.attempt_id,
        generation=graph.attempt.generation,
        turn=slot,
        input_revision=item.input_revision,
    )


def advance(service, actor, command):
    bridge = service.bridge
    point, work_id = command.point, command.work_item_id
    if resolve(service, actor, work_id, dispatched=command) != point:
        raise WorkspaceConflictError(
            "The recorded continuation is no longer authorized."
        )
    execution = bridge._binding(work_id)
    receipt = bridge._receipt(bridge.workspace.command(execution.command_id))
    engine = bridge.controller
    graph = engine.load(receipt)
    # SQLiteStore owns the exclusive OS writer lock. We do not reassign a live
    # attempt, revive a process, or adopt this host identity on any other Run.
    # The caller persisted the one-shot resume intent before reaching this line.
    engine._continued_leases[receipt.run_id] = graph.root_attempt.lease_owner
    if point.kind == "review":
        return service._resume_review(work_id, resume_command=command)
    if point.kind == "human":
        with bridge.runtime.transaction() as tx:
            if (
                tx.get_task(point.task_id) != graph.task
                or tx.get_attempt(point.attempt_id) != graph.attempt
            ):
                raise RuntimeBlocked("resume_generation_changed")
            tx.put_task(
                graph.task.model_copy(
                    update={"state": "queued", "revision": graph.task.revision + 1}
                ),
                graph.task.revision,
                engine.fence(graph.attempt),
            )
    serial = (
        len(bridge.workspace.coder_receipts(work_id, point.attempt_id))
        if point.kind == "revised_input"
        else None
    )
    if bridge.workflow is not None and point.turn < len(bridge.workflow.steps):
        result = bridge.dispatch_workflow(
            work_id, resume_index=point.turn, correction_serial=serial
        )
        if (
            engine.fixed_review
            and result.decision_kind == "report_result"
            and not result.error_code
        ):
            follow = service._resume_review(work_id)
            return WorkflowStartResult(
                follow.state,
                result.model_requests + follow.model_requests,
                follow.decision_kind,
                follow.error_code,
            )
        if hasattr(service, "_finish_fixture") and not engine.fixed_review:
            return service._finish_fixture(work_id, result)
        return result
    # The host-owned no-executor smoke never invents a tool or an acceptance:
    # consume the actual human input, then return to a bounded wait for a human.
    binding = bridge.start(work_id)
    projection = bridge._worker_projection(binding)
    response = json.dumps(
        {
            "kind": "ask_human",
            "args": {
                "question": "Your clarification was received. No further repair step is configured.",
                "answer_contract": "Provide an authorized next requirement or cancel this work item.",
                "deadline_seconds": 60,
            },
        }
    )
    provider = None
    if bridge.workflow is not None:
        from macp.workspace.driver import ScriptedCoderProvider

        provider = ScriptedCoderProvider(bridge.workflow.fingerprint(), 1)
        provider.prepare_response(response)
    try:
        turn = bridge._run_bound_turn(
            binding,
            projection,
            response if provider is None else None,
            provider=provider,
            known_resume=True,
            correction_serial=serial,
        )
    except RuntimeBlocked as exc:
        stopped = engine.load(receipt)
        if (
            str(exc) != "model_budget_exhausted"
            or stopped.run.state != "failed"
            or stopped.attempt.error_code != "model_budget_exhausted"
        ):
            raise
        # The budget check ran before a request. This is a recorded failure, not
        # a lost external effect that should put the resume command in doubt.
        return WorkflowStartResult("applied", 0, None, stopped.attempt.error_code)
    return WorkflowStartResult(
        "applied",
        int(bool(turn.request_record and turn.request_record.request_attempts)),
        turn.decision.kind if turn.decision else None,
        turn.error_code,
    )
