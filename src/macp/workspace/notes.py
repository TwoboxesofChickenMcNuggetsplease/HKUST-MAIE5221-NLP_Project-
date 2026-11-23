"""Host-side, versioned human-confirmed notes; never a model write interface."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Annotated

from pydantic import Field, StringConstraints, model_validator

from macp.adapters.provider_usage import TurnFailure
from macp.contracts.domain import (
    ContractModel,
    MessageId,
    NonNegativeInt,
    PositiveInt,
    Sha256,
    UserId,
)
from macp.workspace.teammates import TeammateBinding, WorkspaceKey

MAX_ACTIVE_NOTES = 8
NoteText = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=512)]


class NoteScope(ContractModel):
    workspace_id: WorkspaceKey
    teammate_id: WorkspaceKey

    @classmethod
    def for_binding(cls, binding: TeammateBinding) -> NoteScope:
        return cls(
            workspace_id=binding.source.workspace_id,
            teammate_id=binding.source.teammate_id,
        )


class NoteReference(ContractModel):
    """Identity of the exact note version included in a projected context."""

    note_id: WorkspaceKey
    version: PositiveInt


class NoteEdit(ContractModel):
    """The host must authorize the exact text and human confirmation, not just an ID."""

    scope: NoteScope
    note_id: WorkspaceKey
    expected_version: NonNegativeInt
    confirmed_by: UserId
    source_message_id: MessageId
    text: NoteText | None  # None is an explicit withdrawal, not a deletion.

    @property
    def reference(self) -> NoteReference:
        return NoteReference(note_id=self.note_id, version=self.expected_version + 1)


class NoteSnapshot(ContractModel):
    scope: NoteScope
    version: NonNegativeInt
    notes: tuple[NoteEdit, ...] = Field(max_length=MAX_ACTIVE_NOTES)

    @model_validator(mode="after")
    def _check_snapshot(self) -> NoteSnapshot:
        ids = tuple(note.note_id for note in self.notes)
        if (
            ids != tuple(sorted(set(ids)))
            or any(note.scope != self.scope or note.text is None for note in self.notes)
            or self.version < sum(note.expected_version + 1 for note in self.notes)
        ):
            raise ValueError(
                "Note snapshots must contain unique active notes in their own scope."
            )
        return self

    @property
    def content_hash(self) -> Sha256:
        return _digest(self.model_dump_json())

    def prompt_data(self, *, max_notes: int = MAX_ACTIVE_NOTES) -> dict[str, object]:
        """Project whole entries in ID order; the hash identifies the stored snapshot."""
        selected = self.notes[:max_notes]
        data: dict[str, object] = {
            "version": self.version,
            "sha256": self.content_hash,
            "notes": [
                {
                    "id": note.note_id,
                    "version": note.reference.version,
                    "sha256": _digest(note.model_dump_json()),
                    "text": note.text,
                }
                for note in selected
            ],
        }
        if len(selected) < len(self.notes):
            data["omitted_count"] = len(self.notes) - len(selected)
        return data


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class TeammateNotes:
    """Small durable host store separate from the frozen v1 database schema.

    Use a host-owned path outside worker workspaces. The bridge supplies current
    ACL checks (including human confirmation provenance). Callbacks never run
    inside a database transaction.
    """

    def __init__(
        self,
        path: Path,
        *,
        authorize_edit: Callable[[NoteEdit], bool],
        authorize_read: Callable[[TeammateBinding, NoteScope], bool],
    ) -> None:
        self._path = path
        self._authorize_edit = authorize_edit
        self._authorize_read = authorize_read
        try:
            with closing(sqlite3.connect(path, timeout=2)) as db, db:
                db.execute(
                    """CREATE TABLE IF NOT EXISTS macp_confirmed_notes_v1 (
                       workspace_id TEXT NOT NULL, teammate_id TEXT NOT NULL,
                       note_id TEXT NOT NULL, version INTEGER NOT NULL,
                       payload TEXT NOT NULL, digest TEXT NOT NULL,
                       PRIMARY KEY (workspace_id, teammate_id, note_id, version)
                    )"""
                )
        except sqlite3.Error:
            raise TurnFailure("note_storage_unavailable") from None

    @staticmethod
    def _current(db: sqlite3.Connection, scope: NoteScope) -> tuple[NoteEdit, ...]:
        rows = db.execute(
            """SELECT note_id, MAX(version), payload, digest
               FROM macp_confirmed_notes_v1
               WHERE workspace_id = ? AND teammate_id = ?
               GROUP BY note_id ORDER BY note_id""",
            (scope.workspace_id, scope.teammate_id),
        )
        result = []
        for note_id, version, payload, digest in rows:
            if _digest(payload) != digest:
                raise TurnFailure("note_integrity_error")
            note = NoteEdit.model_validate_json(payload)
            if (note.scope, note.note_id, note.expected_version + 1) != (
                scope,
                note_id,
                version,
            ):
                raise TurnFailure("note_integrity_error")
            result.append(note)
        return tuple(result)

    def apply(self, edit: NoteEdit) -> int:
        """Append an authorized edit/withdrawal with compare-and-set versioning."""
        try:
            allowed = self._authorize_edit(edit)
        except Exception:  # noqa: BLE001 - a failed ACL must not expose host details.
            raise TurnFailure("note_authority_unavailable") from None
        if allowed is not True:
            raise TurnFailure("note_edit_unauthorized")
        if edit.text is not None and not edit.text.strip():
            raise TurnFailure("empty_note")
        version = edit.expected_version + 1
        payload = edit.model_dump_json()
        try:
            with closing(sqlite3.connect(self._path, timeout=2)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                notes = self._current(db, edit.scope)
                old = next(
                    (note for note in notes if note.note_id == edit.note_id), None
                )
                if edit.expected_version != (
                    0 if old is None else old.expected_version + 1
                ):
                    raise TurnFailure("note_version_conflict")
                if edit.text is None and (old is None or old.text is None):
                    raise TurnFailure("note_not_active")
                if (
                    edit.text is not None
                    and (old is None or old.text is None)
                    and sum(note.text is not None for note in notes) >= MAX_ACTIVE_NOTES
                ):
                    raise TurnFailure("note_limit_exceeded")
                db.execute(
                    "INSERT INTO macp_confirmed_notes_v1 VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        edit.scope.workspace_id,
                        edit.scope.teammate_id,
                        edit.note_id,
                        version,
                        payload,
                        _digest(payload),
                    ),
                )
        except (sqlite3.Error, ValueError, OverflowError):
            raise TurnFailure("note_storage_unavailable") from None
        return version

    def snapshot(
        self, binding: TeammateBinding, *, scope: NoteScope | None = None
    ) -> NoteSnapshot:
        expected = NoteScope.for_binding(binding)
        if scope is not None and scope != expected:
            raise TurnFailure("note_scope_mismatch")
        self._check_read(binding, expected)
        try:
            with closing(sqlite3.connect(self._path, timeout=2)) as db:
                notes = self._current(db, expected)
        except (sqlite3.Error, ValueError):
            raise TurnFailure("note_storage_unavailable") from None
        self._check_read(binding, expected)
        return NoteSnapshot(
            scope=expected,
            version=sum(note.expected_version + 1 for note in notes),
            notes=tuple(note for note in notes if note.text is not None),
        )

    def _check_read(self, binding: TeammateBinding, scope: NoteScope) -> None:
        try:
            allowed = self._authorize_read(binding, scope)
        except Exception:  # noqa: BLE001 - fail closed on unavailable authorization.
            raise TurnFailure("note_authority_unavailable") from None
        if allowed is not True:
            raise TurnFailure("note_read_unauthorized")
