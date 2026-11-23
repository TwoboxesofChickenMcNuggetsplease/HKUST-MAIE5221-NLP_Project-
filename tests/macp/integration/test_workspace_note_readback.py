"""Exercise the B-to-host note adapter and print a synthetic redacted receipt."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from macp.adapters.fake import FakeProvider
from macp.adapters.provider_usage import TurnFailure
from macp.agents.runner import SingleTurnRunner
from macp.workspace.coder_demo import DemoCase, make_demo_case, request_identity
from macp.workspace.context_adapter import (
    WorkspaceProjection,
    project_workspace_context,
)
from macp.workspace.note_projection import (
    NoteSnapshotReader,
    note_receipt_fields,
    project_confirmed_notes,
)
from macp.workspace.notes import NoteEdit, NoteScope, NoteSnapshot, TeammateNotes
from macp.workspace.teammates import TeammateBinding
from macp.workspace.turn_context import action_context_budget
from macp.workspace.turns import TurnReceipt


def _base_projection(case: DemoCase) -> WorkspaceProjection:
    return project_workspace_context(
        case.binding, host=case.host, messages=(case.host.source,)
    )


async def _observe_note_turn(
    case: DemoCase, notes: NoteSnapshotReader
) -> tuple[TurnReceipt, dict[str, object]]:
    projection = _base_projection(case)
    validator = case.host.validator()
    prepared = project_confirmed_notes(
        projection, notes=notes, action_context_budget=action_context_budget(validator)
    )
    assert (
        prepared.projection.model_copy(update={"context": projection.context})
        == projection
    )
    assert prepared.projection.context.artifacts == projection.context.artifacts
    assert (
        prepared.projection.context.recent_observations
        == projection.context.recent_observations
    )
    assert prepared.notes is not None

    provider = FakeProvider((case.responses[0],))
    worker = SingleTurnRunner(case.binding, prepared.projection, provider, validator)
    turn = await worker.run_turn(
        prepared.projection,
        request_identity(case.binding, 0),
        turn_index=0,
        authorize=case.host.authorize_turn,
    )
    assert turn.error_code is None and turn.decision is not None
    assert turn.request_record is not None and turn.request_record.request_attempts == 1
    assert provider.request_count == 1 and case.host.fake_tool_dispatch_count == 0
    prompt = json.loads(provider.requests[0][-1]["content"])
    objective = json.loads(prompt["context"]["assignment"]["objective"])
    base_objective = json.loads(projection.context.assignment.objective)
    envelope = objective.pop("confirmed_teammate_notes")
    assert objective == base_objective
    receipt = TurnReceipt(
        identity=turn.identity,
        turn_index=turn.turn_index,
        input_revision=case.binding.source.input_revision,
        corrections=(),
        error_code=turn.error_code,
        model_request=turn.request_record,
        retry=None,
        **note_receipt_fields(
            turn.request_record,
            notes=prepared.notes,
            included_notes=prepared.included_notes,
        ),
    )
    assert TurnReceipt.model_validate_json(receipt.model_dump_json()) == receipt
    return receipt, envelope


@pytest.mark.asyncio
async def test_confirmed_note_readback_in_fresh_coder_session(
    tmp_path: Path, workspace_demo: DemoCase
) -> None:
    writer = workspace_demo.binding
    edit = NoteEdit(
        scope=NoteScope.for_binding(writer),
        note_id="rft08_demo_note",
        expected_version=0,
        confirmed_by=writer.run.owner_id,
        source_message_id=workspace_demo.host.message.message_id,
        text="Prefer a short summary of the change.",
    )
    withdrawal = edit.model_copy(update={"expected_version": 1, "text": None})
    path = tmp_path / "host-notes.sqlite3"

    def open_notes() -> TeammateNotes:
        return TeammateNotes(
            path,
            authorize_edit=lambda requested: requested in (edit, withdrawal),
            authorize_read=lambda binding, scope: (
                binding.run.owner_id == writer.run.owner_id and scope == edit.scope
            ),
        )

    assert open_notes().apply(edit) == 1
    before_restart = open_notes().snapshot(writer)
    fresh = make_demo_case(index=2)
    assert NoteScope.for_binding(fresh.binding) == edit.scope
    assert fresh.binding.run.run_id != writer.run.run_id
    assert fresh.binding.session.session_id != writer.session.session_id
    receipt, prompt_notes = await _observe_note_turn(fresh, open_notes())
    assert receipt.identity.run_id == fresh.binding.run.run_id
    assert receipt.identity.session_id == fresh.binding.session.session_id
    assert receipt.notes_version == before_restart.version == 1
    assert receipt.notes_sha256 == before_restart.content_hash
    assert receipt.included_notes == (edit.reference,)
    assert prompt_notes == before_restart.prompt_data()

    # An authorized withdrawal affects only later projections and receipts.
    assert open_notes().apply(withdrawal) == 2
    after, after_prompt = await _observe_note_turn(
        make_demo_case(index=3), open_notes()
    )
    assert after.notes_version == 2 and after.notes_sha256 != receipt.notes_sha256
    assert after.included_notes == () and after_prompt["notes"] == []
    assert receipt.notes_version == 1 and receipt.included_notes == (edit.reference,)

    data = receipt.model_dump(mode="json")
    print(
        json.dumps(
            {
                "run_id": receipt.identity.run_id,
                "notes_version": data["notes_version"],
                "notes_sha256": data["notes_sha256"],
                "included_notes": data["included_notes"],
            }
        )
    )


def test_projection_rejects_snapshot_from_another_scope(
    workspace_demo: DemoCase,
) -> None:
    projection = _base_projection(workspace_demo)
    scope = NoteScope.for_binding(projection.binding)

    class WrongScopeReader:
        def snapshot(self, binding: TeammateBinding) -> NoteSnapshot:
            assert binding == projection.binding
            return NoteSnapshot(
                scope=scope.model_copy(update={"teammate_id": "teammate_reviewer"}),
                version=0,
                notes=(),
            )

    with pytest.raises(TurnFailure, match="note_scope_mismatch"):
        project_confirmed_notes(
            projection,
            notes=WrongScopeReader(),
            action_context_budget=action_context_budget(
                workspace_demo.host.validator()
            ),
        )
    assert workspace_demo.worker.provider.request_count == 0
