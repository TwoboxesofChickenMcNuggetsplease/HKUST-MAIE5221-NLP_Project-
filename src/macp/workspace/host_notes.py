"""Authenticated private note commands. No note body or event goes to shared chat.

The command itself is the explicit human confirmation message. The host issues
its source ID and binds the exact payload digest, actor and idempotency key in
the private collaboration request ledger. B's note ledger owns every version.
Both live inside the host-controlled database, never in an execution workspace.
"""

from __future__ import annotations

import hashlib
import sqlite3
from typing import Annotated

from pydantic import Field, model_validator

from macp.adapters.provider_usage import TurnFailure
from macp.contracts.domain import (
    MessageId,
    NonNegativeInt,
    PositiveInt,
    derive_operation_id,
)
from macp.runtime.engine import stable_id
from macp.workspace.models import Member, RequestKey, TeamAgentId, WorkspaceRecord
from macp.workspace.notes import (
    NoteEdit,
    NoteScope,
    NoteSnapshot,
    NoteText,
    TeammateNotes,
)
from macp.workspace.store import (
    WorkspaceAuthorizationError,
    WorkspaceConflictError,
    WorkspaceStore,
    canonical_hash,
)
from macp.workspace.teammates import TeammateBinding, WorkspaceKey


def _note_exposure(turn) -> bool:
    # A snapshot hash alone does not prove that its contents were sent. If
    # a live legacy request had a snapshot but no inclusion list, fail closed.
    return bool(turn.model_request and turn.model_request.request_attempts and (
        turn.included_notes or (turn.included_notes is None and turn.notes_sha256 is not None)
    ))


def _confirmed_note_history(workspace, work_id) -> bool:
    """The append-only ledger proves whether this Coder scope ever held notes, without reading bodies."""
    item = workspace.work_item(work_id)
    db = workspace._connection
    return bool(item and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='macp_confirmed_notes_v1'"
    ).fetchone() and db.execute(
        "SELECT 1 FROM macp_confirmed_notes_v1 WHERE workspace_id=? AND teammate_id=? LIMIT 1",
        (item.workspace_id, item.teammate_id),
    ).fetchone())


def attempt_has_private_notes(workspace, work_item_id, attempt_id, *, through_effect=None) -> bool:
    """Track sent private context cumulatively within one immutable Coder attempt."""
    turns = workspace.coder_receipts(work_item_id, attempt_id)
    history = _confirmed_note_history(workspace, work_item_id)
    if history:
        # A legacy/partially restored database may have a genuine model hold
        # but no matching input receipt. A hold cannot prove a clean request.
        # Use only host identity metadata; no prompt, note, or token is read.
        if not turns or any(t.turn_index != i for i, t in enumerate(turns)):
            return True
        if workspace._connection.execute(
            "SELECT 1 FROM reservations h WHERE h.attempt_id=? AND h.request_id IS NOT NULL "
            "AND json_extract(h.data,'$.kind')='model_request' AND NOT EXISTS "
            "(SELECT 1 FROM collab_coder_turn_inputs c WHERE c.request_id=h.request_id "
            "AND c.attempt_id=h.attempt_id AND c.work_item_id=?) LIMIT 1",
            (attempt_id, work_item_id),
        ).fetchone():
            return True

    def private(turn):
        return _note_exposure(turn) or bool(history and turn.included_notes is None and (
            turn.model_request is None or turn.model_request.request_attempts
        ))

    exposed = tuple(private(turn) for turn in turns)
    if through_effect is None or not any(exposed):
        return any(exposed)
    boundaries = workspace.coder_boundaries(work_item_id, attempt_id)
    if len(turns) != len(boundaries) or any(
        turn.identity.request_id != edge[0] for turn, edge in zip(turns, boundaries)
    ):
        return True  # Missing legacy provenance cannot authorize sharing.
    return any(seen and edge[1] <= through_effect for seen, edge in zip(exposed, boundaries))


def public_note_event(workspace, work_id, kind, payload, *, source_id=None):
    """Release only metadata for worker outputs downstream of a private input.

    Use the committed effect ID, not the *current* note ledger: a later
    withdrawal cannot declassify history, nor does a subsequent confirmation
    retroactively hide a public turn. This also covers old raw shared rows.
    """
    message = kind == "runtime_message" and "message" in payload
    tool = kind == "runtime_tool_observation" and any(k in payload for k in ("safe_summary", "error_code"))
    if not work_id or not (message or tool):
        return payload
    bindings = workspace.stage_bindings(work_id) or workspace.bindings(work_id)
    exposed = False
    for stage in bindings:
        if stage.stage.endswith("reviewer"):
            continue  # Reviewer output is a private report, not a Coder outbox operation.
        private = attempt_has_private_notes(workspace, work_id, stage.attempt_id)
        exposed |= private
        if (stage.run_id, stage.task_id) != (payload.get("run_id"), payload.get("task_id")):
            continue
        for _, effect, _, _, _ in workspace.coder_boundaries(work_id, stage.attempt_id):
            op = derive_operation_id(stage.attempt_id, effect, 0)
            if message:
                raw = payload.get("message")
                match = (isinstance(raw, dict) and raw.get("message_id") == stable_id("message", op)
                         and raw.get("sender_id") == stage.agent_id
                         and source_id in (None, stable_id("event", op)))
            else:
                match = (payload.get("attempt_id") == stage.attempt_id and payload.get("operation_id") == op
                         and source_id in (None, op))
            if match:
                if not private or not attempt_has_private_notes(workspace, work_id, stage.attempt_id, through_effect=effect):
                    return payload
                break
        else:
            # No matching operation can demonstrate that this older event is public.
            exposed |= _confirmed_note_history(workspace, work_id)
        break
    else:
        exposed |= _confirmed_note_history(workspace, work_id)
    if not exposed:
        return payload
    if message:
        return {"run_id": payload["run_id"], "task_id": payload["task_id"],
                "source_kind": "durable_worker_notification", "notification": "worker_update_recorded"}
    return {k: payload[k] for k in ("source_kind", "run_id", "task_id", "attempt_id", "ok", "exit_code",
                                    "timed_out", "duration_ms", "trusted_verdict", "isolation_acceptance") if k in payload}


class NoteCommand(WorkspaceRecord):
    teammate_id: TeamAgentId
    note_id: WorkspaceKey
    expected_version: NonNegativeInt
    idempotency_key: RequestKey


class _TextNoteCommand(NoteCommand):
    text: NoteText

    @model_validator(mode="after")
    def _nonempty(self):
        if not self.text.strip():
            raise ValueError("Empty confirmation.")
        return self


class ConfirmNote(_TextNoteCommand):
    expected_version: Annotated[int, Field(strict=True, ge=0, le=0)]


class EditNote(_TextNoteCommand):
    expected_version: PositiveInt


class WithdrawNote(NoteCommand):
    expected_version: PositiveInt


class PrivateConfirmation(WorkspaceRecord):
    teammate_id: TeamAgentId
    note_id: WorkspaceKey
    version: PositiveInt
    source_message_id: MessageId
    withdrawn: bool


class HostNotes:
    def __init__(self, workspace: WorkspaceStore):
        self.workspace = workspace
        self._confirming: NoteEdit | None = None
        self.ledger = TeammateNotes(
            workspace.path,
            authorize_edit=self._authorized_edit,
            authorize_read=self._authorized_read,
        )

    def _owner(self, actor_id: str, scope: NoteScope) -> bool:
        actor = self.workspace.member(scope.workspace_id, actor_id)
        teammate = self.workspace.teammate(scope.teammate_id)
        return bool(
            actor and actor.enabled and actor.role == "owner" and teammate and teammate.enabled
            and teammate.workspace_id == scope.workspace_id
        )

    def _authorized_edit(self, edit: NoteEdit) -> bool:
        return edit == self._confirming and self._owner(edit.confirmed_by, edit.scope)

    def _authorized_read(self, binding: TeammateBinding, scope: NoteScope) -> bool:
        if scope != NoteScope.for_binding(binding) or not self._owner(binding.run.owner_id, scope):
            return False
        actor = self.workspace.member(scope.workspace_id, binding.run.owner_id)
        item = self.workspace.get_item(actor, binding.source.work_item_id)
        teammate = self.workspace.teammate(scope.teammate_id)
        return (
            item.owner_id == actor.user_id and item.thread_id == binding.source.thread_id
            and (teammate.role, teammate.profile_id, teammate.profile_version)
            == (binding.teammate.role, binding.teammate.profile_id, binding.teammate.profile_version)
        )

    def snapshot_for_turn(self, binding: TeammateBinding, *, authorize) -> NoteSnapshot | None:
        # The caller's live Coder/Reviewer gate matches its run, grant and session.
        # A member-owned task remains usable but gets no owner-private notes.
        if authorize(binding) is not True:
            raise TurnFailure("note_read_unauthorized")
        actor = self.workspace.member(binding.source.workspace_id, binding.run.owner_id)
        if actor is None or not actor.enabled:
            raise TurnFailure("note_read_unauthorized")
        if actor.role != "owner":
            return None
        return self.ledger.snapshot(binding)

    def read(self, member: Member, teammate_id: str) -> dict:
        scope = NoteScope(workspace_id=member.workspace_id, teammate_id=teammate_id)
        if not self._owner(member.user_id, scope):
            raise WorkspaceAuthorizationError("Private note management denied.")
        try:
            # Unlike a worker, this caller has no execution binding. Reuse B's
            # integrity-checked current rows; never fabricate a session to read.
            notes = self.ledger._current(self.workspace._connection, scope)
            snapshot = NoteSnapshot(
                scope=scope, version=sum(note.reference.version for note in notes),
                notes=tuple(note for note in notes if note.text is not None),
            )
        except (sqlite3.Error, ValueError):
            raise TurnFailure("note_storage_unavailable") from None
        if not self._owner(member.user_id, scope):
            raise WorkspaceAuthorizationError("Private note management denied.")
        return snapshot.prompt_data()

    def _exact_applied(self, edit: NoteEdit) -> bool:
        """After B's CAS conflict, distinguish an exact prior append from a stale write."""
        if not self._authorized_edit(edit):
            raise WorkspaceAuthorizationError("Private note management denied.")
        try:
            row = self.workspace._connection.execute(
                "SELECT payload,digest FROM macp_confirmed_notes_v1 "
                "WHERE workspace_id=? AND teammate_id=? AND note_id=? AND version=?",
                (edit.scope.workspace_id, edit.scope.teammate_id, edit.note_id, edit.reference.version),
            ).fetchone()
            if row is None:
                return False
            payload, digest = row
            if not isinstance(payload, str) or hashlib.sha256(payload.encode()).hexdigest() != digest:
                raise TurnFailure("note_integrity_error")
            return payload == edit.model_dump_json()
        except sqlite3.Error:
            raise TurnFailure("note_storage_unavailable") from None

    def receipts(self, member: Member, work_id: str) -> list[dict]:
        workspace = self.workspace
        item = workspace.get_item(member, work_id)
        if workspace._member(member).role != "owner" or item.owner_id != member.user_id:
            raise WorkspaceAuthorizationError("Private note receipts denied.")
        rows = []
        for stage in workspace.stage_bindings(work_id) or workspace.bindings(work_id):
            if stage.stage.endswith("reviewer"):
                review = workspace.review_turn_for(stage.attempt_id)
                turns = (review,) if review is not None else ()
            else:
                turns = workspace.coder_receipts(work_id, stage.attempt_id)
            for turn in turns:
                if (turn.identity.run_id, turn.identity.session_id, turn.identity.attempt_id) != (
                    stage.run_id, stage.session_id, stage.attempt_id,
                ):
                    raise WorkspaceAuthorizationError("Mismatched private note receipt.")
                rows.append({
                    "teammate_id": stage.teammate_id, "session_id": turn.identity.session_id,
                    "request_id": turn.identity.request_id, "notes_version": turn.notes_version,
                    "notes_sha256": turn.notes_sha256, "included_notes": turn.included_notes,
                    "request_attempts": (turn.model_request.request_attempts if turn.model_request else 0),
                })
        return rows

    def apply(self, member: Member, action: str, command: ConfirmNote | EditNote | WithdrawNote):
        scope = NoteScope(workspace_id=member.workspace_id, teammate_id=command.teammate_id)
        if not self._owner(member.user_id, scope):
            raise WorkspaceAuthorizationError("Private note management denied.")
        # Reserve an immutable, redacted source receipt before the independent
        # note transaction. After a crash only this same command can finish it.
        with self.workspace._write():
            digest, existing = self.workspace._replay(
                member, command, f"private_note/{action}/1", PrivateConfirmation
            )
            source = PrivateConfirmation(
                teammate_id=command.teammate_id, note_id=command.note_id,
                version=command.expected_version + 1, withdrawn=isinstance(command, WithdrawNote),
                source_message_id=stable_id("message", canonical_hash(
                    ["private_note_source/1", member.workspace_id, member.user_id, digest]
                )),
            )
            if existing is None:
                self.workspace._remember(member, command, digest, source)
            elif existing != source:
                raise WorkspaceConflictError("Private confirmation source mismatch.")
        edit = NoteEdit(
            scope=scope, note_id=command.note_id, expected_version=command.expected_version,
            confirmed_by=member.user_id, source_message_id=source.source_message_id,
            text=None if isinstance(command, WithdrawNote) else command.text,
        )
        self._confirming = edit
        try:
            try:
                self.ledger.apply(edit)
            except TurnFailure as exc:
                if exc.code != "note_version_conflict" or not self._exact_applied(edit):
                    raise
        finally:
            self._confirming = None
        return source
