"""RFT-08: bind three ordinary-host Reviewer note versions to actual offline sends."""

from __future__ import annotations

import json
import secrets

import pytest

from macp.adapters.fake import FakeProvider
from macp.runtime.evidence import CheckOrigin
from macp.workspace import fixture_host
from macp.workspace.service import APIError
from tests.macp.integration.test_fixture_host import BoundaryDouble
from tests.macp.integration.test_workspace_host_notes import get, note, post

REVIEWER = "teammate_reviewer"
CODER = "teammate_coder"
NOTES_ROUTE = "notes?teammate_id=" + REVIEWER
RECEIPT_ROUTE = "note-receipts?work_item_id="
RECEIPT_FIELDS = ("teammate_id", "session_id", "request_id", "notes_version", "notes_sha256",
                  "included_notes", "request_attempts")


def _fold(envelope, markers):
    """Keep only receipt fields and exact-body match results, never note text."""
    notes = envelope["notes"]
    return {
        "notes_version": envelope["version"], "notes_sha256": envelope["sha256"],
        "included_notes": [{"note_id": n["id"], "version": n["version"]} for n in notes],
        "body_versions": [next((v for v, marker in markers.items() if n["text"] == marker), None) for n in notes],
        "omitted_count": envelope.get("omitted_count", 0),
    }


def _seen(value, markers):
    serialized = json.dumps(value)
    return [version for version, marker in markers.items() if marker in serialized]


def _fresh_run(host, owner, label):
    # Distinct keys at every step: an idempotent replay is not a new model request.
    objective = host.spec.objective
    message = post(host, owner, "messages", thread_id=host.setup.thread.thread_id, body=objective,
                   idempotency_key=label + "-message")
    item = post(host, owner, "items", source_message_id=message["message_id"], objective=objective,
                idempotency_key=label + "-item")
    work = item["work_item_id"]
    binding = post(host, owner, "claims", work_item_id=work, expected_revision=item["revision"],
                   budget={"max_model_calls": 7, "max_tokens": 8192}, idempotency_key=label + "-claim")["binding"]
    current = get(host, owner, "item?work_item_id=" + work)
    command = post(host, owner, "start", work_item_id=work, expected_revision=current["revision"],
                   idempotency_key=label + "-start")["command"]
    assert (command["state"], command["model_requests"]) == ("applied", 7)
    status = get(host, owner, "status?work_item_id=" + work)
    assert status["run_id"] and status["run_id"] == binding["run_id"]
    return work, status["run_id"], status["review"]["review_request_id"]


def _forbidden(operation):
    with pytest.raises(APIError) as denied:
        operation()
    assert denied.value.status == 403
    return denied.value.status


def test_reviewer_note_edit_restart_isolation_and_withdrawal(tmp_path, monkeypatch, week02_no_network,
                                                            record_property, caplog):
    markers = {v: "reviewer-private-" + secrets.token_hex(16) for v in (1, 2)}
    observed, previous_rows = [], {}
    original = FakeProvider.single_generate_async

    async def observe(provider, messages, **kwargs):
        result = await original(provider, messages, **kwargs)
        wire = provider.requests[-1]  # The request actually accepted by this fake provider.
        packet = json.loads(wire[-1]["content"])
        assignment = packet["context"]["assignment"]
        objective = json.loads(assignment["objective"])
        envelope = objective.pop("confirmed_teammate_notes")
        assignment["objective"] = json.dumps(objective)
        without_notes = [*wire[:-1], {**wire[-1], "content": json.dumps(packet)}]
        observed.append({
            "role": REVIEWER if "review" in objective else CODER, "session_id": assignment["session_id"],
            "snapshot": _fold(envelope, markers), "wire_versions": _seen(wire, markers),
            "outside_notes": _seen(without_notes, markers),
        })
        return result

    monkeypatch.setattr(FakeProvider, "single_generate_async", observe)

    def open_host():
        return fixture_host._FixtureWorkspaceService(
            tmp_path / "host.sqlite3", tmp_path / "execution", BoundaryDouble(),
            CheckOrigin(backend="test_double"), review_mode="accept",
        )

    def checked_phase(host, version):
        expected = [version] if version in markers else []
        refs = [{"note_id": "preference", "version": v} for v in expected]
        snapshot = _fold(get(host, owner, NOTES_ROUTE), markers)
        assert (snapshot["notes_version"], snapshot["included_notes"], snapshot["body_versions"],
                snapshot["omitted_count"]) == (version, refs, expected, 0)
        before = len(observed)
        work, run_id, review_request = _fresh_run(host, owner, f"reviewer-v{version}")
        sends = observed[before:]
        rows = get(host, owner, RECEIPT_ROUTE + work)
        leaked_versions = _seen(rows, markers)
        assert not leaked_versions
        assert len(sends) == len(rows) == 7
        actual, = [s for s in sends if s["role"] == REVIEWER]
        receipt, = [r for r in rows if r["teammate_id"] == REVIEWER]
        assert actual["session_id"] == receipt["session_id"] and review_request == receipt["request_id"]
        assert (actual["snapshot"], actual["wire_versions"], actual["outside_notes"]) == (snapshot, expected, [])
        for key in ("notes_version", "notes_sha256", "included_notes"):
            assert receipt[key] == snapshot[key]
        assert receipt["request_attempts"] == 1
        coder = [s for s in sends if s["role"] == CODER]
        coder_rows = [r for r in rows if r["teammate_id"] == CODER]
        assert len(coder) == len(coder_rows) == 6
        assert {s["session_id"] for s in coder} == {r["session_id"] for r in coder_rows}
        assert all(not s["wire_versions"] and not s["snapshot"]["included_notes"] for s in coder)
        assert all(r["included_notes"] == [] and r["request_attempts"] == 1 for r in coder_rows)
        previous_rows[work] = rows
        return {"work_item_id": work, "run_id": run_id, **{key: receipt[key] for key in RECEIPT_FIELDS}}

    with open_host() as host:
        owner, peer = (host.setup.tokens[m.user_id] for m in host.setup.members)
        confirmed_version = note(host, owner, "confirm", 0, text=markers[1], teammate=REVIEWER)["version"]
        assert confirmed_version == 1
        first = checked_phase(host, 1)
        edited_version = note(host, owner, "edit", 1, text=markers[2], teammate=REVIEWER)["version"]
        assert edited_version == 2

    with open_host() as reopened:
        second = checked_phase(reopened, 2)
        read_status = _forbidden(lambda: get(reopened, peer, NOTES_ROUTE))
        receipt_status = _forbidden(lambda: get(reopened, peer, RECEIPT_ROUTE + second["work_item_id"]))
        write_status = _forbidden(lambda: note(reopened, peer, "withdraw", 2, teammate=REVIEWER))
        withdrawn = note(reopened, owner, "withdraw", 2, teammate=REVIEWER)
        assert withdrawn["version"] == 3 and withdrawn["withdrawn"]
        third = checked_phase(reopened, 3)
        for work, saved in previous_rows.items():
            reread = get(reopened, owner, RECEIPT_ROUTE + work)
            unchanged = reread == saved
            assert unchanged

    phases = [first, second, third]
    for key in ("work_item_id", "run_id", "session_id", "request_id", "notes_sha256"):
        assert len({r[key] for r in phases}) == 3
    evidence = {
        "case": "reviewer_note_restart_and_withdraw", "provider": "fake", "check_backend": "test_double",
        "peer_read_status": read_status, "peer_receipt_status": receipt_status, "peer_write_status": write_status,
        "coder_requests_excluded": sum(s["role"] == CODER for s in observed), "actual_request_compared": True,
        "prior_receipts_unchanged": True, "requests": phases,
    }
    leak = _seen([evidence, caplog.text], markers)
    assert not leak
    record_property("rft08_reviewer_receipts", json.dumps(evidence, separators=(",", ":")))
