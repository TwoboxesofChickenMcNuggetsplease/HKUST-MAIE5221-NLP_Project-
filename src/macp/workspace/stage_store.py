"""Recoverable stage mappings and raw, private one-turn Reviewer observations."""

from __future__ import annotations

from typing import Literal

from macp.workspace.models import ExecutionBinding
from macp.workspace.turns import TurnReceipt

STAGE_SCHEMA = (
    (
        "CREATE TABLE collab_stage_bindings (stage_order INTEGER NOT NULL, work_item_id TEXT NOT NULL "
        "REFERENCES collab_work_items(id), task_id TEXT NOT NULL UNIQUE, attempt_id TEXT NOT NULL UNIQUE, "
        "session_id TEXT NOT NULL UNIQUE, agent_id TEXT NOT NULL UNIQUE, grant_id TEXT NOT NULL UNIQUE, "
        "data TEXT NOT NULL, PRIMARY KEY(work_item_id,stage_order))"
    ),
    (
        "CREATE TABLE collab_review_turn_receipts (request_id TEXT PRIMARY KEY, "
        "attempt_id TEXT NOT NULL UNIQUE REFERENCES collab_stage_bindings(attempt_id), data TEXT NOT NULL)"
    ),
)


class StageBinding(ExecutionBinding):
    """A new assignment to a durable sibling; the original claim never moves."""

    stage: Literal["coder", "reviewer", "rework_coder", "rework_reviewer"]


class StageStoreMixin:
    def _has_stage_schema(self):
        self._check()
        return (
            self._connection.execute(
                "SELECT 1 FROM collab_schema_migrations WHERE version=6"
            ).fetchone()
            is not None
        )

    def stage_bindings(self, work_id):
        if not self._has_stage_schema():
            return ()
        return tuple(
            StageBinding.model_validate_json(row[0])
            for row in self._connection.execute(
                "SELECT data FROM collab_stage_bindings WHERE work_item_id=? ORDER BY stage_order",
                (work_id,),
            )
        )

    def remember_stages(self, original, pair, index):
        from macp.runtime.engine import stable_id
        from macp.workspace.store import WorkspaceConflictError

        if index not in (0, 1):
            raise WorkspaceConflictError("Unknown fixed review round.")
        self.enable_week3()
        with self._write():
            if self.bindings(original.work_item_id) != (original,):
                raise WorkspaceConflictError(
                    "Stage admission no longer matches the original claim."
                )
            for offset, child in enumerate((pair.coder, pair.reviewer)):
                stage = ("rework_" if index else "") + child.teammate.role
                if (
                    child.source.workspace_id,
                    child.source.work_item_id,
                    child.source.claim_revision,
                    child.run.run_id,
                    child.task.parent_task_id,
                ) != (
                    original.workspace_id,
                    original.work_item_id,
                    original.claim_revision,
                    original.run_id,
                    original.root_task_id,
                ):
                    raise WorkspaceConflictError(
                        "A stage cannot move to another assignment or root."
                    )
                order = 2 * index + offset
                values = original.model_dump(
                    exclude={
                        "binding_id",
                        "stage",
                        "teammate_id",
                        "input_revision",
                        "task_id",
                        "session_id",
                        "agent_id",
                        "grant_id",
                        "attempt_id",
                    }
                )
                record = StageBinding(
                    **values,
                    binding_id=(
                        original.binding_id
                        if order == 0
                        else stable_id("binding", child.attempt.attempt_id)
                    ),
                    stage=stage,
                    teammate_id=child.teammate.teammate_id,
                    input_revision=child.source.input_revision,
                    task_id=child.task.task_id,
                    session_id=child.session.session_id,
                    agent_id=child.session.agent_id,
                    grant_id=child.grant.grant_id,
                    attempt_id=child.attempt.attempt_id,
                )
                previous = self._connection.execute(
                    "SELECT data FROM collab_stage_bindings WHERE work_item_id=? AND stage_order=?",
                    (original.work_item_id, order),
                ).fetchone()
                if previous is not None:
                    old = StageBinding.model_validate_json(previous[0])
                    # A later correction does not rewrite the input at assignment.
                    if (
                        record.model_copy(update={"input_revision": old.input_revision})
                        != old
                    ):
                        raise WorkspaceConflictError(
                            "A durable stage binding cannot change."
                        )
                    continue
                if not self.authorize_input(
                    original.command_id, input_revision=child.source.input_revision
                ):
                    raise WorkspaceConflictError(
                        "The stage input has been superseded or cancelled."
                    )
                self._connection.execute(
                    "INSERT INTO collab_stage_bindings VALUES (?,?,?,?,?,?,?,?)",
                    (
                        order,
                        original.work_item_id,
                        record.task_id,
                        record.attempt_id,
                        record.session_id,
                        record.agent_id,
                        record.grant_id,
                        record.model_dump_json(),
                    ),
                )

    def review_turn_for(self, attempt_id):
        if not self._has_stage_schema():
            return None
        old = self._connection.execute(
            "SELECT data FROM collab_review_turn_receipts WHERE attempt_id=?",
            (attempt_id,),
        ).fetchone()
        return TurnReceipt.model_validate_json(old[0]) if old is not None else None

    def remember_review_turn(self, work_id, observed):
        from macp.workspace.store import WorkspaceConflictError

        self.enable_week3()
        req = observed.identity
        with self._write():
            bindings = [
                record
                for record in self.stage_bindings(work_id)
                if record.stage in {"reviewer", "rework_reviewer"}
                and (
                    req.run_id,
                    req.task_id,
                    req.attempt_id,
                    req.session_id,
                    req.agent_id,
                )
                == (
                    record.run_id,
                    record.task_id,
                    record.attempt_id,
                    record.session_id,
                    record.agent_id,
                )
            ]
            if len(bindings) != 1 or observed.turn_index != 0:
                raise WorkspaceConflictError(
                    "A Reviewer observation requires its admitted stage."
                )
            previous = self.review_turn_for(req.attempt_id)
            if previous is not None:
                if previous != observed:
                    raise WorkspaceConflictError(
                        "A recorded Reviewer request cannot change."
                    )
                return
            self._connection.execute(
                "INSERT INTO collab_review_turn_receipts VALUES (?,?,?)",
                (req.request_id, req.attempt_id, observed.model_dump_json()),
            )
