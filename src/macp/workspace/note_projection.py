"""Project confirmed notes onto an admitted turn and record its use."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Protocol, TypedDict

from macp.adapters.provider_usage import ModelRequestRecord, TurnFailure
from macp.contracts.domain import NonNegativeInt, Sha256
from macp.messaging.context import project_context
from macp.workspace.context_adapter import WorkspaceProjection
from macp.workspace.notes import NoteReference, NoteScope, NoteSnapshot
from macp.workspace.teammates import TeammateBinding
from macp.workspace.turn_context import encode_turn_data, require_action_context_fit


class NoteSnapshotReader(Protocol):
    """Return the current scoped snapshot after checking host read authority."""

    def snapshot(self, binding: TeammateBinding) -> NoteSnapshot: ...


@dataclass(frozen=True, slots=True)
class NoteProjection:
    projection: WorkspaceProjection
    notes: NoteSnapshot | None
    included_notes: tuple[NoteReference, ...]


def project_confirmed_notes(
    projection: WorkspaceProjection,
    *,
    notes: NoteSnapshotReader | None,
    action_context_budget: int | None,
) -> NoteProjection:
    """Add bounded notes to a note-free workspace projection, not to its grant.

    Pass the budget for the validator that will build the actual request. This
    is a read-only adapter, not a claim, ACL, or request authorization check.
    """
    context = projection.context
    binding = projection.binding
    if context.assignment.session_id != binding.session.session_id:
        raise TurnFailure("projection_binding_mismatch")
    require_action_context_fit(context, action_context_budget)
    try:
        objective = json.loads(context.assignment.objective)
    except ValueError:
        raise TurnFailure("invalid_note_projection_context") from None
    if not isinstance(objective, dict) or "confirmed_teammate_notes" in objective:
        raise TurnFailure("invalid_note_projection_context")
    if notes is None:
        return NoteProjection(projection, None, ())
    try:
        snapshot = notes.snapshot(binding)
    except TurnFailure:
        raise
    except Exception:  # noqa: BLE001 - keep reader outages out of public receipts.
        raise TurnFailure("note_snapshot_unavailable") from None
    scope = NoteScope.for_binding(binding)
    if not isinstance(snapshot, NoteSnapshot) or snapshot.scope != scope:
        raise TurnFailure("note_scope_mismatch")

    artifacts = {artifact.artifact_id: artifact for artifact in context.artifacts}
    # The required context already fits. Drop only whole optional notes; even
    # the empty envelope may not fit at the exact context boundary.
    for count in range(len(snapshot.notes), -1, -1):
        objective["confirmed_teammate_notes"] = snapshot.prompt_data(max_notes=count)
        try:
            assignment = context.assignment.model_copy(
                update={"objective": encode_turn_data(objective)}
            )
        except ValueError:
            continue
        try:
            bounded = project_context(
                assignment, artifacts, context.recent_observations
            )
            require_action_context_fit(bounded, action_context_budget)
        except TurnFailure as exc:
            if exc.code not in {"context_limit_exceeded", "prompt_limit_exceeded"}:
                raise
        else:
            return NoteProjection(
                projection.model_copy(update={"context": bounded}),
                snapshot,
                tuple(note.reference for note in snapshot.notes[:count]),
            )
    return NoteProjection(projection, snapshot, ())


class NoteReceiptFields(TypedDict):
    notes_version: NonNegativeInt | None
    notes_sha256: Sha256 | None
    included_notes: tuple[NoteReference, ...] | None


def note_receipt_fields(
    model_request: ModelRequestRecord | None,
    *,
    notes: NoteSnapshot | None,
    included_notes: tuple[NoteReference, ...],
) -> NoteReceiptFields:
    """Use the projection handed to the Action, not a second store read."""
    return {
        "notes_version": notes.version if notes is not None else None,
        "notes_sha256": notes.content_hash if notes is not None else None,
        "included_notes": (
            included_notes
            if model_request is not None and model_request.request_attempts > 0
            else None
        ),
    }
