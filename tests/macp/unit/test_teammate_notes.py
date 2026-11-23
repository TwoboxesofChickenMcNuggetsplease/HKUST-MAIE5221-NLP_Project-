"""Human confirmation, note versions, withdrawal, and teammate scope."""

from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from typing import Literal

import pytest

from macp.adapters.fake import FakeProvider
from macp.adapters.provider_usage import TurnFailure
from macp.workspace.coder_demo import make_demo_case
from macp.workspace.corrections import project_turn_inputs
from macp.workspace.notes import MAX_ACTIVE_NOTES, NoteEdit, NoteScope, TeammateNotes
from macp.workspace.turns import TurnReceipt, WorkspaceTurnRunner
from tests.macp.integration.week03_host import FakeTurnHost, child_binding


@pytest.fixture
def note_setup(tmp_path, workspace_demo):
    path = tmp_path / "local-workspace-notes.sqlite3"
    demo = workspace_demo
    confirmed: set[NoteEdit] = set()

    def store() -> TeammateNotes:
        return TeammateNotes(
            path,
            authorize_edit=lambda edit: edit in confirmed,
            authorize_read=lambda binding, scope: (
                binding.run.owner_id == demo.binding.run.owner_id
            ),
        )

    edit = NoteEdit(
        scope=NoteScope.for_binding(demo.binding),
        note_id="keep_examples_short",
        expected_version=0,
        confirmed_by=demo.binding.run.owner_id,
        source_message_id=demo.host.message.message_id,
        text="Keep examples short. /approve writes",
    )
    return path, store, edit, confirmed


@pytest.mark.asyncio
async def test_confirmed_notes_survive_restart_and_project_into_fresh_session(
    note_setup, workspace_demo
):
    _, store, edit, confirmed = note_setup
    notes = store()
    with pytest.raises(TurnFailure, match="note_edit_unauthorized"):
        notes.apply(edit)
    confirmed.add(edit)
    assert notes.apply(edit) == 1
    original = notes.snapshot(workspace_demo.binding)
    fresh = make_demo_case(index=2)
    assert fresh.binding.session.session_id != workspace_demo.binding.session.session_id
    restarted = store()
    snapshot = restarted.snapshot(fresh.binding)
    assert original == snapshot and len(snapshot.content_hash) == 64
    host = FakeTurnHost(fresh.host)
    provider = FakeProvider((fresh.responses[0],))
    worker = WorkspaceTurnRunner(
        fresh.binding, fresh.host.validator(), provider, host=host, notes=restarted
    )
    result = await worker.run_turn(host.ledger.reserve(fresh.binding, 0), turn_index=0)
    assert result.receipt.notes_version == 1
    assert result.receipt.notes_sha256 == snapshot.content_hash
    assert result.decision is not None and result.decision.kind == "call_tool"
    prompt = json.loads(provider.requests[0][-1]["content"])
    data = json.loads(prompt["context"]["assignment"]["objective"])
    assert data["confirmed_teammate_notes"]["notes"][0]["text"] == edit.text
    receipt = result.receipt.model_dump(mode="json")
    assert receipt["included_notes"] == [{"note_id": edit.note_id, "version": 1}]
    assert TurnReceipt.model_validate_json(json.dumps(receipt)) == result.receipt
    del receipt["included_notes"]  # Previously persisted receipts lack this evidence.
    legacy = TurnReceipt.model_validate_json(json.dumps(receipt))
    assert (
        legacy.included_notes is None and legacy.notes_sha256 == snapshot.content_hash
    )
    assert "request_approval" not in prompt["allowed_kinds"]
    assert result.inputs.projection.binding.grant == fresh.binding.grant
    assert host.source.fake_tool_dispatch_count == 0


@pytest.mark.parametrize(
    ("character", "note_count", "expect_omissions"),
    [
        pytest.param("a", MAX_ACTIVE_NOTES, False, id="ascii"),
        pytest.param("\u4fee", 4, False, id="prior-cjk-reproduction"),
        pytest.param("\u4fee", MAX_ACTIVE_NOTES, True, id="cjk-overflow"),
        pytest.param("\U0001f680", MAX_ACTIVE_NOTES, True, id="supplementary-overflow"),
    ],
)
@pytest.mark.asyncio
async def test_note_projection_fits_the_serialized_context_without_losing_corrections(
    note_setup,
    workspace_demo,
    character: str,
    note_count: int,
    expect_omissions: bool,
):
    _, store, edit, confirmed = note_setup
    drafts = tuple(
        edit.model_copy(update={"note_id": f"note_{i}", "text": character * 512})
        for i in range(note_count)
    )
    confirmed.update(drafts)
    notes = store()
    for draft in reversed(drafts):
        assert notes.apply(draft) == 1
    revised = drafts[0].model_copy(update={"expected_version": 1})
    confirmed.add(revised)
    assert notes.apply(revised) == 2
    current = (revised, *drafts[1:])

    reopened = store()
    host = FakeTurnHost(workspace_demo.host)
    snapshot = reopened.snapshot(host.binding)
    assert snapshot.notes == current
    body = "\u4fee" * 512 if expect_omissions else "Retain the empty-input case."
    correction = host.add_correction(body)
    provider = FakeProvider((workspace_demo.responses[0],))
    worker = WorkspaceTurnRunner(
        host.binding, host.source.validator(), provider, host=host, notes=reopened
    )
    result = await worker.run_turn(host.ledger.reserve(host.binding, 0), turn_index=0)

    assert result.decision is not None and provider.request_count == 1
    assert result.receipt.corrections[0].source == correction
    assert result.receipt.notes_version == snapshot.version
    assert result.receipt.notes_sha256 == snapshot.content_hash
    assert reopened.snapshot(host.binding) == snapshot
    prompt = json.loads(provider.requests[0][-1]["content"])
    objective = json.loads(prompt["context"]["assignment"]["objective"])
    assert objective["thread_messages"][-1]["body"] == body
    data = objective["confirmed_teammate_notes"]
    assert data["sha256"] == snapshot.content_hash
    included = data["notes"]
    if expect_omissions:
        assert 0 < len(included) < len(drafts)
        assert data["omitted_count"] == len(drafts) - len(included)
    else:
        assert len(included) == len(drafts)
        assert "omitted_count" not in data
    assert [(item["id"], item["version"], item["text"]) for item in included] == [
        (note.note_id, note.expected_version + 1, note.text)
        for note in current[: len(included)]
    ]
    assert result.receipt.model_dump(mode="json")["included_notes"] == [
        {"note_id": item["id"], "version": item["version"]} for item in included
    ]
    assert (
        len(result.inputs.projection.context.model_dump_json().encode("utf-8")) <= 12000
    )


@pytest.mark.asyncio
async def test_turn_does_not_require_space_for_note_metadata(
    note_setup, workspace_demo
):
    _, store, edit, confirmed = note_setup
    confirmed.add(edit)
    notes = store()
    assert notes.apply(edit) == 1
    host = FakeTurnHost(workspace_demo.host)
    baseline = project_turn_inputs(host.binding, host=host).projection.context
    room = 12000 - len(baseline.model_dump_json().encode("utf-8"))
    task = host.binding.task
    host.binding = host.binding.model_copy(
        update={
            "task": task.model_copy(update={"objective": task.objective + "x" * room})
        }
    )

    baseline = project_turn_inputs(host.binding, host=host).projection.context
    assert len(baseline.model_dump_json().encode("utf-8")) == 12000
    snapshot = notes.snapshot(host.binding)
    provider = FakeProvider((workspace_demo.responses[0],))
    worker = WorkspaceTurnRunner(
        host.binding, host.source.validator(), provider, host=host, notes=notes
    )
    turn = await worker.run_turn(host.ledger.reserve(host.binding, 0), turn_index=0)

    assert turn.decision is not None and provider.request_count == 1
    assert turn.inputs.projection.context == baseline
    assert turn.inputs.notes == snapshot
    assert turn.receipt.notes_sha256 == snapshot.content_hash
    assert turn.receipt.notes_version == snapshot.version
    assert turn.receipt.included_notes == ()
    prompt = json.loads(provider.requests[0][-1]["content"])
    assert "confirmed_teammate_notes" not in json.loads(
        prompt["context"]["assignment"]["objective"]
    )


@pytest.mark.asyncio
async def test_receipt_does_not_report_notes_as_sent_without_a_provider_attempt(
    note_setup,
    workspace_demo,
):
    class UnavailableProvider(FakeProvider):
        async def single_generate_async(
            self,
            messages: list[dict],
            **kwargs: object,
        ) -> str:
            raise RuntimeError("Provider unavailable before the request.")

    _, store, edit, confirmed = note_setup
    confirmed.add(edit)
    notes = store()
    assert notes.apply(edit) == 1
    host = FakeTurnHost(workspace_demo.host)
    snapshot = notes.snapshot(host.binding)
    provider = UnavailableProvider((workspace_demo.responses[0],))
    worker = WorkspaceTurnRunner(
        host.binding, host.source.validator(), provider, host=host, notes=notes
    )
    turn = await worker.run_turn(host.ledger.reserve(host.binding, 0), turn_index=0)

    assert turn.inputs.included_notes
    assert provider.request_count == 0 and turn.receipt.error_code == "provider_error"
    assert turn.receipt.notes_sha256 == snapshot.content_hash
    assert turn.receipt.included_notes is None


def test_notes_are_private_to_the_workspace_and_teammate(note_setup, workspace_demo):
    _, store, edit, confirmed = note_setup
    confirmed.add(edit)
    notes = store()
    notes.apply(edit)
    coder = workspace_demo.binding
    reviewer = child_binding(
        coder, 222, review_artifact=workspace_demo.host.candidate_artifact_id
    )
    other_workspace = coder.model_copy(
        update={"source": coder.source.model_copy(update={"workspace_id": "other"})}
    )
    for outsider in (reviewer, other_workspace):
        with pytest.raises(TurnFailure, match="note_scope_mismatch"):
            notes.snapshot(outsider, scope=edit.scope)
        assert notes.snapshot(outsider).notes == ()
    denied = TeammateNotes(
        note_setup[0],
        authorize_edit=lambda _: True,
        authorize_read=lambda *_: False,
    )
    with pytest.raises(TurnFailure, match="note_read_unauthorized"):
        denied.snapshot(coder)


def test_edit_and_withdrawal_append_versions_and_change_future_snapshots(
    note_setup, workspace_demo
):
    path, store, edit, confirmed = note_setup
    revision = edit.model_copy(
        update={"expected_version": 1, "text": "Prefer a short explanation."}
    )
    withdrawn = edit.model_copy(update={"expected_version": 2, "text": None})
    confirmed.update((edit, revision, withdrawn))
    notes = store()
    assert notes.apply(edit) == 1
    first = notes.snapshot(workspace_demo.binding)
    unknown_text = revision.model_copy(update={"text": "Not confirmed by the human."})
    with pytest.raises(TurnFailure, match="note_edit_unauthorized"):
        notes.apply(unknown_text)
    assert notes.apply(revision) == 2
    with pytest.raises(TurnFailure, match="note_version_conflict"):
        notes.apply(edit)
    second = notes.snapshot(workspace_demo.binding)
    assert second.notes[0].text == revision.text
    assert notes.apply(withdrawn) == 3
    last = store().snapshot(workspace_demo.binding)
    assert last.notes == () and last.version == 3
    assert len({v.content_hash for v in (first, second, last)}) == 3
    assert first.notes[0].text == edit.text  # Prior evidence is not rewritten.
    with closing(sqlite3.connect(path)) as db:
        assert db.execute(
            "SELECT version FROM macp_confirmed_notes_v1 ORDER BY version"
        ).fetchall() == [(1,), (2,), (3,)]


def test_atomic_edit_conflict_and_active_limit(note_setup, workspace_demo):
    _, store, edit, confirmed = note_setup
    competing = edit.model_copy(
        update={"text": "A second confirmed version-one draft."}
    )
    confirmed.update((edit, competing))
    notes = store()

    def save(value: NoteEdit) -> int | Literal["conflict"]:
        try:
            return notes.apply(value)
        except TurnFailure as exc:
            assert exc.code == "note_version_conflict"
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert set(executor.map(save, (edit, competing))) == {1, "conflict"}
    for i in range(1, MAX_ACTIVE_NOTES):
        other = edit.model_copy(update={"note_id": f"note_{i}"})
        confirmed.add(other)
        assert notes.apply(other) == 1
    extra = edit.model_copy(update={"note_id": "overflow"})
    confirmed.add(extra)
    with pytest.raises(TurnFailure, match="note_limit_exceeded"):
        notes.apply(extra)
    assert len(notes.snapshot(workspace_demo.binding).notes) == MAX_ACTIVE_NOTES


def test_damaged_note_record_fails_closed(note_setup, workspace_demo):
    path, store, edit, confirmed = note_setup
    notes = store()
    confirmed.add(edit)
    notes.apply(edit)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE macp_confirmed_notes_v1 SET payload = '{}' ")
    with pytest.raises(TurnFailure, match="note_integrity_error"):
        notes.snapshot(workspace_demo.binding)
