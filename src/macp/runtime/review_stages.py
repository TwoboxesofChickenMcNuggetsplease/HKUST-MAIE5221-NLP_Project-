"""Coordinator-owned, depth-one stage admission and durable advisory review.

No new v1 decision or worker authority. A reserved Reviewer is charged even
when its outcome is lost; the same request is never re-issued on recovery.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from macp.adapters.provider_usage import RequestIdentity
from macp.contracts.domain import (
    AgentSession,
    Attempt,
    BudgetReservation,
    ContractModel,
    Grant,
    ScopeRequest,
    Task,
    Usage,
    derive_operation_id,
)
from macp.contracts.handoff import HandoffResult, OperationObservation
from macp.contracts.messages import Message
from macp.contracts.ports import (
    DomainEvent,
    OperationIdentity,
    OperationReceipt,
    OutboxItem,
)
from macp.runtime.engine import RuntimeBlocked, stable_id
from macp.runtime.evidence import CodingStageRecord
from macp.storage.sqlite_store import canonical_arguments_hash
from macp.workspace.review import ReviewReport
from macp.workspace.turns import TurnReceipt


class ReviewRecord(ContractModel):
    """Private coordinator envelope. Never project its body to a shared thread."""

    report: ReviewReport
    turn: TurnReceipt


@dataclass(frozen=True)
class SupersededCandidate:
    """Host-read old evidence, never a ReviewReport for the new human input."""

    stage: CodingStageRecord
    handoff: HandoffResult
    reviewed: ReviewRecord | None
    input_revision: int


def _key(controller, receipt, role):
    return (
        controller._key(receipt.project_id, receipt.owner_id, receipt.client_request_id)
        + ":"
        + role
    )


def _child(tx, key):
    task = tx.get_task(stable_id("task", key))
    if task is None:
        return None
    session = tx.get_session(task.assignee)
    grant = tx.get_grant(task.grant_id)
    attempt = tx.get_attempt(stable_id("attempt", key))
    if None in (session, grant, attempt):
        raise RuntimeBlocked("incomplete_stage_graph")
    return task, session, grant, attempt


def children(controller, receipt):
    if not controller.fixed_review:
        return ()
    with controller.store.transaction() as tx:
        return tuple(
            child
            for role in ("reviewer", "rework_coder", "rework_reviewer")
            if (child := _child(tx, _key(controller, receipt, role))) is not None
        )


def reviewer(controller, receipt, index):
    with controller.store.transaction() as tx:
        return _child(
            tx, _key(controller, receipt, "rework_reviewer" if index else "reviewer")
        )


def _root_current(controller, tx, graph, authorize):
    now = datetime.now(UTC)
    attempt = tx.get_attempt(graph.root_attempt.attempt_id)
    return (
        controller.fixed_review
        and authorize() is True
        and controller._policy_unchanged(graph.intake)
        and tx.get_run(graph.run.run_id) == graph.run
        and graph.run.state == "active"
        and tx.get_task(graph.root_task.task_id) == graph.root_task
        and graph.root_task.state in {"queued", "waiting_for_children"}
        and tx.get_grant(graph.root_grant.grant_id) == graph.root_grant
        and graph.root_grant.revocation_state == "active"
        and min(graph.run.wall_deadline_at, graph.root_grant.expires_at) > now
        and attempt == graph.root_attempt
        and not attempt.active_job_ids
        and (
            attempt.state == "pending"
            or (
                attempt.state == "running"
                and attempt.lease_owner == controller.execution_host(graph.run.run_id)
                and attempt.lease_expires_at is not None
                and attempt.lease_expires_at > now
            )
        )
    )


def admit_stages(
    controller, receipt, *, revision, authorize, prior=None, superseded=None
):
    """Reserve a target identity before handoff; budget Reviewer only on release."""
    graph = controller.load(receipt)
    if (
        revision not in {0, 1}
        or (
            revision == 1
            and superseded is None
            and (
                prior is None
                or prior.report.decision.args.claimed_outcome != "partial"
                or review_record(controller, receipt, 0) != prior
            )
        )
        or (superseded is not None and (revision != 1 or prior is not None))
    ):
        raise RuntimeBlocked("review_revision_not_authorized")
    roles = ("rework_coder", "rework_reviewer") if revision else ("reviewer",)
    with controller.store.transaction() as tx:
        if not _root_current(controller, tx, graph, authorize):
            raise RuntimeBlocked("stage_admission_denied")
        if superseded is not None:
            if not _supersession_idle(controller, tx, graph, superseded) or not _fits(
                controller, tx, graph, (6, 1)
            ):
                raise RuntimeBlocked("human_revision_boundary_changed")
            if superseded.reviewed is None:
                task, session, grant, attempt = _child(
                    tx, _key(controller, receipt, "reviewer")
                )
                # This Reviewer was pre-bound, but never leased, charged or run.
                retiring = _transition(controller, tx, task, attempt, "cancelling")
                _transition(controller, tx, retiring, attempt, "cancelled")
                tx.put_attempt(
                    attempt.model_copy(
                        update={
                            "state": "ended",
                            "exit_reason": "cancelled",
                            "error_code": "input_superseded_before_review",
                        }
                    ),
                    controller.fence(attempt),
                )
                tx.put_session(session.model_copy(update={"state": "ended"}))
                tx.put_grant(
                    grant.model_copy(
                        update={
                            "revocation_state": "revoked",
                            "revoked_at": datetime.now(UTC),
                        }
                    )
                )
        for role in roles:
            key = _key(controller, receipt, role)
            if _child(tx, key) is not None:
                continue
            coding = role == "rework_coder"
            if graph.root_task.state != "queued" or (
                revision and graph.task.state != "succeeded"
            ):
                raise RuntimeBlocked("stage_sibling_not_finished")
            resource = (stable_id("resource", key),) if coding else ()
            scope = ScopeRequest(
                tool_capabilities=graph.grant.tool_capabilities if coding else (),
                readable_resources=resource,
                writable_resources=resource,
                permitted_channels=(stable_id("channel", key),),
            )
            grant = Grant(
                grant_id=stable_id("grant", key),
                parent_grant_id=graph.root_grant.grant_id,
                issuer_id=graph.root_session.agent_id,
                subject_id=stable_id("agent", key),
                project_id=graph.run.project_id,
                run_id=graph.run.run_id,
                **scope.model_dump(),
                delegable_subset=ScopeRequest(),
                expires_at=graph.run.wall_deadline_at,
                policy_version=graph.run.policy_version,
            )
            profile = "coder_v1" if coding else "reviewer_v1"
            session = AgentSession(
                session_id=stable_id("session", key),
                agent_id=grant.subject_id,
                profile_id=profile,
                profile_version=profile,
                run_id=graph.run.run_id,
                parent_agent_id=graph.root_session.agent_id,
                depth=1,
                grant_id=grant.grant_id,
            )
            task = Task(
                task_id=stable_id("task", key),
                run_id=graph.run.run_id,
                parent_task_id=graph.root_task.task_id,
                objective=graph.root_task.objective,
                acceptance_criteria=graph.root_task.acceptance_criteria,
                assignee=session.session_id,
                grant_id=grant.grant_id,
            )
            attempt = Attempt(
                attempt_id=stable_id("attempt", key),
                task_id=task.task_id,
                session_id=session.session_id,
                generation=0,
            )
            tx.put_grant(grant)
            tx.put_session(session)
            tx.put_task(task, None, None)
            tx.put_attempt(attempt, controller.fence(attempt))
            if coding:
                _allocate(
                    controller,
                    tx,
                    graph,
                    key,
                    task,
                    6,
                    base_only=superseded is not None,
                )


def _allocate(controller, tx, graph, key, task, calls, *, base_only=False):
    allocation = BudgetReservation(
        reservation_id=stable_id("reservation", key),
        root_ledger_id=graph.run.root_ledger_id,
        run_id=graph.run.run_id,
        task_id=task.task_id,
        kind="child_allocation",
        reserved_maximum=(
            controller.coder_stage_budget(graph.run, 1)
            if calls == 6 and not base_only
            else controller.stage_budget(graph.run, calls)
        ),
        created_at=datetime.now(UTC),
    )
    tx.put_reservation(allocation)
    return allocation


def _fits(controller, tx, graph, calls):
    """Unknown usage remains held against this root. Include the *whole* fresh pair."""
    limit = graph.run.budget
    requested = tuple(
        controller.coder_stage_budget(graph.run, 1)
        if n == 6 and len(calls) == 1
        else controller.stage_budget(graph.run, n)
        for n in calls
    )
    if any(part.max_model_calls < n for part, n in zip(requested, calls)):
        return False
    used_calls, used_tokens = 0, 0
    for role in ("coder", "reviewer", "rework_coder", "rework_reviewer"):
        hold = tx.get_reservation(
            stable_id("reservation", _key(controller, graph.intake, role))
        )
        if hold is not None:
            max_held = hold.state in {"reserved", "uncertain"}
            used_calls += (
                hold.reserved_maximum.max_model_calls
                if max_held
                else hold.actual_model_calls
            )
            used_tokens += (
                hold.reserved_maximum.max_tokens if max_held else hold.actual_tokens
            )
    return (
        used_calls + sum(part.max_model_calls for part in requested)
        <= limit.max_model_calls
        and used_tokens + sum(part.max_tokens for part in requested) <= limit.max_tokens
    )


def allocation_available(controller, graph, calls):
    with controller.store.transaction() as tx:
        return _fits(controller, tx, graph, (calls,))


def _supersession_idle(controller, tx, graph, previous):
    now = datetime.now(UTC)
    receipt, stage = graph.intake, previous.stage
    key = _key(controller, receipt, "reviewer")
    old = _child(tx, key)
    root, worker = graph.root_attempt, graph.attempt
    op = tx.get_operation(stage.report_operation_id)
    if (
        graph.round_index != 0
        or old is None
        or (
            controller._model_active
            and controller._model_run_id in (None, graph.run.run_id)
        )
        or _child(tx, _key(controller, receipt, "rework_coder")) is not None
        or _child(tx, _key(controller, receipt, "rework_reviewer")) is not None
        or not controller._policy_unchanged(receipt)
        or graph.run.state != "active"
        or graph.root_task.state != "queued"
        or graph.root_session.state != "idle"
        or root.state != "running"
        or root.active_job_ids
        or not root.lease_owner
        or root.lease_expires_at is None
        or root.lease_expires_at <= now
        or root.generation != graph.root_task.current_generation
        or not all(
            grant.revocation_state == "active" and grant.expires_at > now
            for grant in (graph.root_grant, graph.grant, old[2])
        )
        or graph.run.wall_deadline_at <= now
        or tx.get_operation(derive_operation_id(root.attempt_id, 0, 0)) is not None
        or graph.task.state != "succeeded"
        or worker.state != "ended"
        or worker.exit_reason != "completed"
        or worker.active_job_ids
        or worker.lease_owner != root.lease_owner
        or worker.generation != graph.task.current_generation
        or stage.verdict != "accepted"
        or not 0 < stage.source_input_revision < previous.input_revision
        or len(stage.artifact_refs) != 1
        or not stage.required_check_ids
        or op is None
        or op.state != "completed"
        or op.fence != controller.fence(worker)
        or tx.get_handoff(stage.handoff_id) != previous.handoff
        or tx.get_task(graph.task.task_id) != graph.task
        or tx.get_attempt(worker.attempt_id) != worker
        or tx.get_task(graph.root_task.task_id) != graph.root_task
        or tx.get_attempt(root.attempt_id) != root
        or controller._unresolved_operations(graph)
    ):
        return False
    task, session, _, attempt = old
    if (
        task.current_generation != attempt.generation
        or attempt.active_job_ids
        or task.parent_task_id != graph.root_task.task_id
    ):
        return False
    allocation = tx.get_reservation(stable_id("reservation", key))
    req = tx.get_reservation(stable_id("reservation", attempt.attempt_id + ":turn:0"))
    effect = tx.get_operation(derive_operation_id(attempt.attempt_id, 0, 0))
    if previous.reviewed is None:
        return (
            task.state == "queued"
            and attempt.state == "pending"
            and session.state == "idle"
            and attempt.last_durable_turn is None
            and req is None
            and allocation is None
            and effect is None
        )
    record = previous.reviewed
    return (
        task.state == "succeeded"
        and attempt.state == "ended"
        and attempt.exit_reason == "completed"
        and session.state == "ended"
        and effect is not None
        and effect.state == "completed"
        and effect.fence == controller.fence(attempt)
        and allocation is not None
        and req is not None
        and req.parent_reservation_id == allocation.reservation_id
        and record.turn.identity.attempt_id == attempt.attempt_id
        and record.report.evidence.handoff == previous.handoff
        and record.report.evidence.snapshot == stage.candidate_snapshot
        and record.report.evidence.candidate == stage.artifact_refs[0]
        and record.report.evidence.required_check_ids == stage.required_check_ids
        and record.turn.input_revision == stage.source_input_revision
    )


def human_revision_boundary(controller, graph, previous):
    with controller.store.transaction() as tx:
        if not _supersession_idle(controller, tx, graph, previous):
            return "outcome_unresolved"
        return None if _fits(controller, tx, graph, (6, 1)) else "budget_insufficient"


def fail_budget(controller, graph, authorize):
    """A proven original-ledger shortfall is a terminal failure, not a retry ticket."""
    with controller.store.transaction() as tx:
        if (
            not _root_current(controller, tx, graph, authorize)
            or graph.root_task.state != "queued"
        ):
            raise RuntimeBlocked("review_budget_stop_denied")
        for role in ("reviewer", "rework_coder", "rework_reviewer"):
            child = _child(tx, _key(controller, graph.intake, role))
            if child is None or child[0].state in {"succeeded", "failed", "cancelled"}:
                continue
            task, session, _, attempt = child
            if (
                task.state != "queued"
                or attempt.state != "pending"
                or attempt.active_job_ids
            ):
                raise RuntimeBlocked("stage_budget_outcome_uncertain")
            tx.put_attempt(
                attempt.model_copy(
                    update={
                        "state": "ended",
                        "exit_reason": "failed",
                        "error_code": "root_budget_exhausted",
                    }
                ),
                controller.fence(attempt),
            )
            _transition(controller, tx, task, attempt, "failed")
            tx.put_session(session.model_copy(update={"state": "ended"}))
        tx.put_attempt(
            graph.root_attempt.model_copy(
                update={
                    "state": "ended",
                    "exit_reason": "failed",
                    "error_code": "root_budget_exhausted",
                }
            ),
            controller.fence(graph.root_attempt),
        )
        _transition(controller, tx, graph.root_task, graph.root_attempt, "failed")
        tx.put_session(graph.root_session.model_copy(update={"state": "ended"}))
        tx.put_run(graph.run.model_copy(update={"state": "failed"}))


def _transition(controller, tx, task, attempt, state):
    next_task = task.model_copy(update={"state": state, "revision": task.revision + 1})
    tx.put_task(next_task, task.revision, controller.fence(attempt))
    return next_task


def release(controller, receipt, *, evidence, authorize):
    """Atomically release and charge exactly one request for this checked stage."""
    graph = controller.load(receipt)
    key = _key(
        controller, receipt, "rework_reviewer" if graph.round_index else "reviewer"
    )
    operation_id = derive_operation_id(graph.attempt.attempt_id, 5, 0)
    with controller.store.transaction() as tx:
        child = _child(tx, key)
        if not _root_current(controller, tx, graph, authorize) or child is None:
            raise RuntimeBlocked("review_release_denied")
        task, session, grant, attempt = child
        check = tx.get_operation(operation_id)
        if (
            graph.task.state != "succeeded"
            or graph.attempt.exit_reason != "completed"
            or graph.root_task.state != "queued"
            or task.state != "queued"
            or attempt.state != "pending"
            or grant.revocation_state != "active"
            or check is None
            or check.state != "completed"
            or tx.get_handoff(evidence.handoff.handoff_id) != evidence.handoff
            or evidence.pair.reviewer.task.task_id != task.task_id
            or tx.get_reservation(stable_id("reservation", key)) is not None
        ):
            raise RuntimeBlocked("review_release_unavailable_or_already_charged")
        allocation = _allocate(controller, tx, graph, key, task, 1)
        req_key = attempt.attempt_id + ":turn:0"
        identity = RequestIdentity(
            run_id=graph.run.run_id,
            task_id=task.task_id,
            attempt_id=attempt.attempt_id,
            session_id=session.session_id,
            agent_id=session.agent_id,
            generation=attempt.generation,
            request_id=stable_id("request", req_key),
            budget_reservation_id=stable_id("reservation", req_key),
        )
        root = _transition(
            controller, tx, graph.root_task, graph.root_attempt, "running"
        )
        _transition(controller, tx, root, graph.root_attempt, "waiting_for_children")
        tx.put_session(graph.root_session.model_copy(update={"state": "waiting"}))
        tx.put_attempt(
            attempt.model_copy(
                update={
                    "state": "running",
                    "lease_owner": controller.execution_host(graph.run.run_id),
                    "lease_expires_at": graph.run.wall_deadline_at,
                }
            ),
            controller.fence(attempt),
        )
        _transition(controller, tx, task, attempt, "running")
        tx.put_session(session.model_copy(update={"state": "active"}))
        tx.put_reservation(
            BudgetReservation(
                reservation_id=identity.budget_reservation_id,
                parent_reservation_id=allocation.reservation_id,
                root_ledger_id=graph.run.root_ledger_id,
                run_id=identity.run_id,
                task_id=identity.task_id,
                attempt_id=identity.attempt_id,
                generation=identity.generation,
                request_id=identity.request_id,
                kind="model_request",
                reserved_maximum=allocation.reserved_maximum,
                created_at=datetime.now(UTC),
            )
        )
    return identity


def live_request(controller, tx, graph, binding, identity, authorize):
    now = datetime.now(UTC)
    hold = tx.get_reservation(identity.budget_reservation_id)
    return (
        _root_current(controller, tx, graph, authorize)
        and graph.root_task.state == "waiting_for_children"
        and tx.get_task(binding.task.task_id) == binding.task
        and binding.task.state == "running"
        and tx.get_session(binding.session.session_id) == binding.session
        and binding.session.state == "active"
        and tx.get_attempt(binding.attempt.attempt_id) == binding.attempt
        and binding.attempt.state == "running"
        and binding.attempt.lease_owner == controller.execution_host(graph.run.run_id)
        and binding.attempt.lease_expires_at > now
        and tx.get_grant(binding.grant.grant_id) == binding.grant
        and binding.grant.revocation_state == "active"
        and binding.grant.expires_at > now
        and hold is not None
        and (hold.task_id, hold.attempt_id, hold.generation, hold.request_id)
        == (
            identity.task_id,
            identity.attempt_id,
            identity.generation,
            identity.request_id,
        )
        and hold.state in {"reserved", "uncertain"}
    )


def account(controller, turn, started):
    req, record = turn.identity, turn.model_request
    finished = datetime.now(UTC)
    with controller.store.transaction() as tx:
        hold = tx.get_reservation(req.budget_reservation_id)
        if hold is None or hold.state != "reserved":
            raise RuntimeBlocked("review_request_accounting_unavailable")
        if record is not None and record.request_attempts > 0:
            tx.record_usage(
                Usage(
                    usage_id=stable_id("usage", req.request_id),
                    **req.model_dump(exclude={"budget_reservation_id"}),
                    request_attempt_index=0,
                    reservation_id=req.budget_reservation_id,
                    provider="fake",
                    model=record.model,
                    started_at=started,
                    finished_at=finished,
                    duration_ms=max(
                        0, int((finished - started).total_seconds() * 1000)
                    ),
                    usage_source="unavailable",
                    error_code=turn.error_code,
                )
            )
        tx.put_reservation(hold.model_copy(update={"state": "uncertain"}))


def commit(controller, receipt, record, *, authorize):
    graph = controller.load(receipt)
    report, turn = record.report, record.turn
    binding, identity = report.evidence.pair.reviewer, report.request
    if (
        turn.identity != identity
        or turn.error_code is not None
        or turn.turn_index != 0
        or turn.model_request is None
        or turn.model_request.request_attempts != 1
        or turn.input_revision != report.evidence.input_revision
    ):
        raise RuntimeBlocked("review_receipt_mismatch")
    operation_id = derive_operation_id(identity.attempt_id, 0, 0)
    operation = OperationReceipt(
        identity=OperationIdentity(
            operation_id=operation_id,
            attempt_id=identity.attempt_id,
            turn_index=0,
            command_index=0,
            arguments_hash=canonical_arguments_hash(report.decision),
        ),
        fence=controller.fence(binding.attempt),
        state="pending",
        job_id=None,
        result=None,
    )
    with controller.store.transaction() as tx:
        if not live_request(controller, tx, graph, binding, identity, authorize):
            raise RuntimeBlocked("review_commit_denied")
        tx.record_turn(operation.fence, 0, report.decision, ())
        tx.put_operation(operation)
        tx.put_operation(
            operation.model_copy(
                update={
                    "state": "completed",
                    "result": OperationObservation(
                        operation_id=operation_id,
                        ok=True,
                        error_code=None,
                        stdout=None,
                        stderr=None,
                        exit_code=None,
                        timed_out=None,
                        duration_ms=None,
                        safe_summary="Advisory review recorded for the bound candidate.",
                    ),
                }
            )
        )
        task = _transition(controller, tx, binding.task, binding.attempt, "validating")
        task = _transition(controller, tx, task, binding.attempt, "succeeded")
        tx.put_attempt(
            tx.get_attempt(identity.attempt_id).model_copy(
                update={
                    "state": "ended",
                    "exit_reason": "completed",
                }
            ),
            operation.fence,
        )
        tx.put_session(binding.session.model_copy(update={"state": "ended"}))
        now = datetime.now(UTC)
        event = DomainEvent(
            event_id=stable_id("event", operation_id + ":review"),
            run_id=identity.run_id,
            task_id=identity.task_id,
            attempt_id=identity.attempt_id,
            generation=identity.generation,
            aggregate_revision=task.revision,
            sequence=1_100_000_000 + graph.round_index,
            event_type="advisory_review_recorded",
            created_at=now,
            safe_summary="Candidate review recorded.",
        )
        message = Message(
            message_id=stable_id("message", operation_id + ":review"),
            run_id=identity.run_id,
            task_id=identity.task_id,
            channel_id=binding.grant.permitted_channels[0],
            sender_id=controller.execution_host(graph.run.run_id),
            sender_kind="system",
            type="system_event",
            recipient_ids=(graph.root_session.agent_id,),
            correlation_id=None,
            reply_to=None,
            created_at=now,
            channel_sequence=1_100_000_000,
            body=record.model_dump_json(),
        )
        tx.append_event(event)
        tx.put_message(message)
        tx.enqueue(
            OutboxItem(
                dispatch_id=stable_id(
                    "dispatch", message.message_id + graph.root_session.agent_id
                ),
                event_id=event.event_id,
                operation_id=operation_id,
                originating_attempt_id=identity.attempt_id,
                generation=identity.generation,
                destination_id=graph.root_session.agent_id,
                kind="deliver_message",
                payload=message,
            )
        )
        _transition(controller, tx, graph.root_task, graph.root_attempt, "queued")
        tx.put_session(graph.root_session.model_copy(update={"state": "idle"}))


def review_record(controller, receipt, index):
    child = reviewer(controller, receipt, index)
    if child is None:
        return None
    task, session, grant, attempt = child
    if (
        task.state != "succeeded"
        or attempt.state != "ended"
        or attempt.exit_reason != "completed"
    ):
        return None
    graph = controller.load(receipt)
    op_id = derive_operation_id(attempt.attempt_id, 0, 0)
    for item in controller.store.list_outbox(receipt.run_id):
        if (
            item.kind != "deliver_message"
            or item.operation_id != op_id
            or item.destination_id != graph.root_session.agent_id
            or item.event_id != stable_id("event", op_id + ":review")
            or item.originating_attempt_id != attempt.attempt_id
            or item.generation != attempt.generation
        ):
            continue
        msg = item.payload
        if (
            (
                msg.run_id,
                msg.task_id,
                msg.sender_kind,
                msg.type,
                msg.sender_id,
                msg.recipient_ids,
                msg.channel_id,
            )
            != (
                receipt.run_id,
                task.task_id,
                "system",
                "system_event",
                attempt.lease_owner,
                (graph.root_session.agent_id,),
                grant.permitted_channels[0],
            )
            or msg.message_id != stable_id("message", op_id + ":review")
            or item.dispatch_id
            != stable_id("dispatch", msg.message_id + graph.root_session.agent_id)
        ):
            continue
        record = ReviewRecord.model_validate_json(msg.body)
        req = record.turn.identity
        with controller.store.transaction() as tx:
            op = tx.get_operation(op_id)
            hold = tx.get_reservation(req.budget_reservation_id)
        if (
            op is not None
            and op.state == "completed"
            and op.result is not None
            and op.result.ok
            and op.fence == controller.fence(attempt)
            and op.identity.arguments_hash
            == canonical_arguments_hash(record.report.decision)
            and record.report.request == req
            and record.turn.error_code is None
            and record.turn.input_revision == record.report.evidence.input_revision
            and record.turn.model_request is not None
            and record.turn.model_request.request_attempts == 1
            and (req.task_id, req.attempt_id, req.agent_id, req.session_id)
            == (task.task_id, attempt.attempt_id, session.agent_id, session.session_id)
            and hold is not None
            and (hold.request_id, hold.attempt_id)
            == (req.request_id, attempt.attempt_id)
        ):
            return record
    return None
