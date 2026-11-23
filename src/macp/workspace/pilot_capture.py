"""Read one authorized, run-scoped snapshot on the fixture host's owner thread."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Literal

from macp.contracts.domain import (
    AgentSession,
    Artifact,
    Attempt,
    BudgetReservation,
    ContractModel,
    Run,
    Task,
    Usage,
)
from macp.contracts.handoff import HandoffResult
from macp.contracts.ports import (
    DomainEvent,
    ExecutionRequest,
    IntakeReceipt,
    OperationReceipt,
)
from macp.runtime.evidence import CheckOrigin, CodingStageRecord
from macp.runtime.fixture_final import RootFinalRecord
from macp.runtime.review_stages import ReviewRecord, review_record
from macp.workspace.models import (
    ExecutionBinding,
    Member,
    WorkItem,
    WorkspaceCommand,
    WorkspaceEvent,
    WorkspaceStartCommand,
)
from macp.workspace.stage_store import StageBinding
from macp.workspace.store import WorkspaceAuthorizationError
from macp.workspace.turns import TurnReceipt

if TYPE_CHECKING:
    from macp.workspace.fixture_host import _FixtureWorkspaceService


class ToolFact(ContractModel):
    request: ExecutionRequest
    dispatch_state: str
    receipt: OperationReceipt | None


class HostCapture(ContractModel):
    """No credentials, private prompts or records from a different work item."""

    schema_version: Literal["pilot-host-capture/1"] = "pilot-host-capture/1"
    mode: Literal["single", "coder_reviewer"]
    fixture_id: str
    origin: CheckOrigin
    command: WorkspaceCommand
    start: WorkspaceStartCommand
    item: WorkItem
    binding: ExecutionBinding
    intake: IntakeReceipt
    stage_bindings: tuple[StageBinding, ...]
    workspace_events: tuple[WorkspaceEvent, ...]
    run: Run
    tasks: tuple[Task, ...]
    attempts: tuple[Attempt, ...]
    sessions: tuple[AgentSession, ...]
    usage: tuple[Usage, ...]
    reservations: tuple[BudgetReservation, ...]
    events: tuple[DomainEvent, ...]
    artifacts: tuple[Artifact, ...]
    tools: tuple[ToolFact, ...]
    turns: tuple[TurnReceipt, ...]
    handoffs: tuple[HandoffResult, ...]
    coding: tuple[CodingStageRecord, ...]
    reviews: tuple[ReviewRecord, ...]
    finals: tuple[RootFinalRecord, ...]

    def terminal_time(self, attempt: Attempt) -> datetime | None:
        """First host-observed terminal receipt; never substitute time of export."""
        endpoints = [
            e.created_at
            for e in self.events
            if e.attempt_id == attempt.attempt_id
            and e.event_type
            in {
                "coding_stage_recorded",
                "coder_failed",
                "advisory_review_recorded",
                "root_final_recorded",
            }
        ]
        task = next(t for t in self.tasks if t.task_id == attempt.task_id)
        for event in self.workspace_events:
            p = event.payload
            if (
                event.kind == "runtime_state"
                and p.get("run_id") == self.run.run_id
                and (
                    (
                        p.get("attempt_id") == attempt.attempt_id
                        and p.get("task_state") in {"succeeded", "failed", "cancelled"}
                    )
                    or (
                        task.parent_task_id is None
                        and p.get("run_state") in {"succeeded", "failed", "cancelled"}
                    )
                )
            ):
                endpoints.append(event.created_at)
            if (
                event.kind == "cleanup_acknowledged"
                and p.get("run_id") == self.run.run_id
                and attempt.exit_reason == "cancelled"
            ):
                endpoints.append(event.created_at)
        return min(endpoints, default=None)


def capture(
    service: _FixtureWorkspaceService, member: Member, work_id: str
) -> HostCapture:
    ws, bridge, store = service.workspace, service.bridge, service.runtime
    item = ws.get_item(member, work_id)
    command, start = ws.command_for_item(work_id), ws.start_for_item(work_id)
    if (
        command is None
        or start is None
        or item.owner_id != member.user_id
        or command.actor_id != member.user_id
        or command.claim_revision != item.claim_revision
    ):
        raise WorkspaceAuthorizationError(
            "Only the original claimant can export a started trial."
        )
    binding = bridge._binding(work_id)
    intake = bridge._receipt(command)
    if (
        intake is None
        or binding.run_id != intake.run_id
        or member.user_id != intake.owner_id
        or item.workspace_id != binding.workspace_id
        or binding.command_id != command.command_id
    ):
        raise WorkspaceAuthorizationError("Pilot binding is not current.")
    bridge._verify_runtime_configuration(command, intake)
    controller = bridge.controller
    graph = controller.load(intake)
    if graph.run.provider != "fake" or service.pilot_mode not in {
        "single",
        "coder_reviewer",
    }:
        raise ValueError("Only an explicitly admitted fixture pilot can be exported.")
    run_id = graph.run.run_id
    # Single-writer host; no provider, tool, or mutable operation during this read.
    # v1 does not expose bulk attempt/usage reads. Query by run, including superseded
    # generations, rather than assuming current graph members are the entire history.
    with store.transaction() as tx:
        db = tx._db

        def rows(model, query):
            return tuple(
                model.model_validate_json(r[0]) for r in db.execute(query, (run_id,))
            )

        tasks = rows(Task, "SELECT data FROM tasks WHERE run_id=? ORDER BY rowid")
        attempts = rows(
            Attempt,
            "SELECT a.data FROM attempts a JOIN tasks t USING(task_id) "
            "WHERE t.run_id=? ORDER BY a.rowid",
        )
        sessions = rows(
            AgentSession, "SELECT data FROM sessions WHERE run_id=? ORDER BY rowid"
        )
        usage = rows(Usage, "SELECT data FROM usage WHERE run_id=? ORDER BY rowid")
        reservations = rows(
            BudgetReservation,
            "SELECT data FROM reservations WHERE run_id=? ORDER BY rowid",
        )
        events = rows(
            DomainEvent, "SELECT data FROM events WHERE run_id=? ORDER BY sequence"
        )
        artifacts = rows(
            Artifact, "SELECT data FROM artifacts WHERE run_id=? ORDER BY rowid"
        )
        for value in artifacts:
            if value.project_id != graph.run.project_id or not any(
                entry.principal_id == member.user_id and "read" in entry.rights
                for entry in value.acl
            ):
                raise WorkspaceAuthorizationError(
                    "The claimant cannot read every referenced artifact."
                )

    tools = tuple(
        ToolFact(
            request=effect.payload,
            dispatch_state=effect.state,
            receipt=store.get_operation(effect.operation_id),
        )
        for effect in store.list_outbox(run_id)
        if effect.kind == "execute"
    )
    current_events = []
    cursor = 0
    while True:
        page = ws.list_events(member, item.workspace_id, after=cursor)
        current_events.extend(e for e in page["events"] if e.work_item_id == work_id)
        if page["next_cursor"] == cursor:
            break
        cursor = page["next_cursor"]
    turns = []
    for attempt in attempts:
        turns.extend(ws.coder_receipts(work_id, attempt.attempt_id))
        review_turn = ws.review_turn_for(attempt.attempt_id)
        if review_turn is not None:
            turns.append(review_turn)
    coding, handoffs = [], []
    for initial in (True, False) if graph.round_index else (False,):
        coding.extend(controller.committed_stage_records(intake, initial=initial))
        handoffs.extend(controller.committed_handoffs(intake, initial=initial))
    reviews = (
        tuple(
            r
            for i in range(2)
            if (r := review_record(controller, intake, i)) is not None
        )
        if controller.fixed_review
        else ()
    )
    return HostCapture(
        mode=service.pilot_mode,
        fixture_id=service.fixture_id,
        origin=service.origin,
        command=command,
        start=start,
        item=item,
        binding=binding,
        intake=intake,
        stage_bindings=ws.stage_bindings(work_id),
        workspace_events=tuple(current_events),
        run=graph.run,
        tasks=tasks,
        attempts=attempts,
        sessions=sessions,
        usage=usage,
        reservations=reservations,
        events=events,
        artifacts=artifacts,
        tools=tools,
        turns=tuple(turns),
        handoffs=tuple(handoffs),
        coding=tuple(coding),
        reviews=reviews,
        finals=bridge.root_final_records(intake),
    )
