"""Durable, explicit requests to advance a known safe execution boundary.

Admission is separate from v1 storage. A lost dispatch is not permission to
retry an unknown model/tool effect. A retry with the same key is a read.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from macp.contracts.domain import (
    AttemptId,
    NonNegativeInt,
    RunId,
    Sha256,
    TaskId,
    UtcDateTime,
)
from macp.workspace.models import (
    CommandId,
    PositiveRevision,
    RequestKey,
    StartWorkItem,
    WorkItemId,
    WorkspaceRecord,
    utc_now,
)

RESUME_SCHEMA = (
    "CREATE TABLE collab_resume_commands (id TEXT PRIMARY KEY, work_item_id TEXT NOT NULL REFERENCES collab_work_items(id), boundary TEXT NOT NULL, state TEXT NOT NULL, data TEXT NOT NULL, UNIQUE(work_item_id,boundary))",
    "CREATE TABLE collab_coder_turn_inputs (request_id TEXT PRIMARY KEY, work_item_id TEXT NOT NULL REFERENCES collab_work_items(id), attempt_id TEXT NOT NULL, slot INTEGER NOT NULL, data TEXT NOT NULL, UNIQUE(attempt_id,slot))",
)

BOUNDARY_SCHEMA = (
    (
        "CREATE TABLE collab_coder_boundaries (request_id TEXT PRIMARY KEY REFERENCES "
        "collab_coder_turn_inputs(request_id), effect_turn INTEGER NOT NULL, superseded INTEGER NOT NULL, "
        "answer_by TEXT, decision_sha256 TEXT)"
    ),
)


class ResumeWorkItem(StartWorkItem):
    """No caller-supplied executor, response, grant, or run identity."""


class ResumePoint(WorkspaceRecord):
    kind: Literal["human", "review", "revised_input"]
    run_id: RunId
    task_id: TaskId
    attempt_id: AttemptId
    generation: NonNegativeInt
    turn: NonNegativeInt
    input_revision: PositiveRevision


class ResumeCommand(WorkspaceRecord):
    command_id: CommandId
    work_item_id: WorkItemId
    idempotency_key: RequestKey
    payload_hash: Sha256
    created_at: UtcDateTime
    point: ResumePoint
    state: Literal["dispatched", "applied", "uncertain"] = "dispatched"
    model_requests: NonNegativeInt | None = None
    error_code: str | None = None


class ResumeStoreMixin:
    def has_resume_schema(self):
        self._check()
        return (
            self._connection.execute(
                "SELECT 1 FROM collab_schema_migrations WHERE version=4"
            ).fetchone()
            is not None
        )

    def resume_command(self, command_id):
        return self._get("resume_commands", command_id, ResumeCommand)

    def resume_commands_for(self, work_id):
        """Private, ordered request provenance for this item, never model-supplied."""
        if not self.has_resume_schema():
            return ()
        return tuple(
            ResumeCommand.model_validate_json(row[0])
            for row in self._connection.execute(
                "SELECT data FROM collab_resume_commands WHERE work_item_id=? ORDER BY rowid",
                (work_id,),
            )
        )

    def begin_resume(self, member, request, *, resolve):
        from macp.workspace.store import (
            WorkspaceAuthorizationError,
            WorkspaceConflictError,
            canonical_hash,
            new_id,
        )

        self.enable_week3()
        # The callback inspects public v1 records; it must not run inside an
        # extension transaction. A current-authority fence is repeated at dispatch.
        actor = self._member(member)
        item = self.get_item(actor, request.work_item_id)
        if item.owner_id != actor.user_id:
            raise WorkspaceAuthorizationError(
                "Only the authenticated claimant may resume."
            )
        digest, prior = self._replay(actor, request, "resume", ResumeCommand)
        if prior is not None:
            return self.resume_command(prior.command_id), False
        point = resolve(actor, item.work_item_id)
        if point is None:
            raise WorkspaceConflictError("There is no safely resumable execution.")
        with self._write():
            item = self.get_item(actor, item.work_item_id)
            cmd = self.command_for_item(item.work_item_id)
            start = self.start_for_item(item.work_item_id)
            if (
                item.revision != request.expected_revision
                or item.input_revision != point.input_revision
                or start is None
                or start.state == "dispatched"
                or cmd is None
                or not self.authorize_input(
                    cmd.command_id, input_revision=item.input_revision
                )
                or item.cancel_requested
                or item.delivery_state in {"closed", "done"}
                or self._connection.execute(
                    "SELECT 1 FROM collab_resume_commands WHERE work_item_id=? AND state IN ('uncertain','dispatched')",
                    (item.work_item_id,),
                ).fetchone()
            ):
                raise WorkspaceConflictError(
                    "The execution changed or its outcome is unresolved."
                )
            result = ResumeCommand(
                command_id=new_id("wcmd"),
                work_item_id=item.work_item_id,
                idempotency_key=request.idempotency_key,
                payload_hash=digest,
                created_at=utc_now(),
                point=point,
            )
            self._insert(
                "resume_commands",
                result.command_id,
                result,
                work_item_id=item.work_item_id,
                boundary=canonical_hash(point),
                state=result.state,
            )
            self._event(
                self.thread(item.thread_id),
                "execution_resume_requested",
                {
                    "command_id": result.command_id,
                    "input_revision": point.input_revision,
                    "attempt_id": point.attempt_id,
                    "generation": point.generation,
                },
                item.work_item_id,
            )
            self._remember(actor, request, digest, result)
            return result, True

    def finish_resume(self, command_id, state, count, error_code):
        from macp.workspace.store import WorkspaceConflictError

        with self._write():
            old = self.resume_command(command_id)
            command = ResumeCommand.model_validate(
                {
                    **old.model_dump(),
                    "state": state,
                    "model_requests": count,
                    "error_code": error_code,
                }
            )
            if old.state != "dispatched":
                if old != command:
                    raise WorkspaceConflictError(
                        "A settled resume cannot be rewritten."
                    )
                return old
            self._update("resume_commands", command_id, command, state=command.state)
            item = self.work_item(old.work_item_id)
            self._event(
                self.thread(item.thread_id),
                "execution_resume_observed",
                {
                    "command_id": command_id,
                    "state": state,
                    "model_requests": count,
                    "error_code": error_code,
                },
                item.work_item_id,
            )
            return command

    def reconcile_resumes(self):
        if not self.has_resume_schema():
            return
        for (key,) in self._connection.execute(
            "SELECT id FROM collab_resume_commands WHERE state='dispatched'"
        ).fetchall():
            self.finish_resume(key, "uncertain", None, "resume_outcome_unknown")

    def coder_receipts(self, work_item_id, attempt_id):
        from macp.workspace.turns import TurnReceipt

        if not self.has_resume_schema():
            return ()
        return tuple(
            TurnReceipt.model_validate_json(row[0])
            for row in self._connection.execute(
                "SELECT data FROM collab_coder_turn_inputs WHERE work_item_id=? AND attempt_id=? ORDER BY slot",
                (work_item_id, attempt_id),
            )
        )

    def coder_boundaries(self, work_item_id, attempt_id):
        """Per-attempt observed request history, including discarded requests without effects."""
        if (
            not self.has_resume_schema()
            or not self._connection.execute(
                "SELECT 1 FROM collab_schema_migrations WHERE version=5"
            ).fetchone()
        ):
            return ()
        return tuple(
            (
                r[0],
                r[1],
                bool(r[2]),
                datetime.fromisoformat(r[3]) if r[3] else None,
                r[4],
            )
            for r in self._connection.execute(
                "SELECT t.request_id,b.effect_turn,b.superseded,b.answer_by,b.decision_sha256 "
                "FROM collab_coder_turn_inputs t JOIN collab_coder_boundaries b USING(request_id) "
                "WHERE t.work_item_id=? AND t.attempt_id=? ORDER BY t.slot",
                (work_item_id, attempt_id),
            )
        )

    def remember_coder_receipt(
        self,
        work_item_id,
        receipt,
        *,
        effect_turn,
        superseded,
        answer_by,
        decision_sha256,
    ):
        from macp.workspace.store import WorkspaceConflictError

        self.enable_week3()
        with self._write():
            identity = receipt.identity
            old = self._connection.execute(
                "SELECT work_item_id,data FROM collab_coder_turn_inputs WHERE request_id=?",
                (identity.request_id,),
            ).fetchone()
            boundary = (
                effect_turn,
                int(superseded),
                answer_by.isoformat() if answer_by else None,
                decision_sha256,
            )
            if old is not None:
                if tuple(old) != (work_item_id, receipt.model_dump_json()):
                    raise WorkspaceConflictError(
                        "The observed model request already has different inputs."
                    )
                stored = self._connection.execute(
                    "SELECT effect_turn,superseded,answer_by,decision_sha256 FROM collab_coder_boundaries "
                    "WHERE request_id=?",
                    (identity.request_id,),
                ).fetchone()
                if stored is None or tuple(stored) != boundary:
                    raise WorkspaceConflictError(
                        "An observed execution boundary cannot change."
                    )
                return
            self._connection.execute(
                "INSERT INTO collab_coder_turn_inputs VALUES (?,?,?,?,?)",
                (
                    identity.request_id,
                    work_item_id,
                    identity.attempt_id,
                    receipt.turn_index,
                    receipt.model_dump_json(),
                ),
            )
            self._connection.execute(
                "INSERT INTO collab_coder_boundaries VALUES (?,?,?,?,?)",
                (identity.request_id, *boundary),
            )
