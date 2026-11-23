"""RFT-08: use the authenticated host and the real fake-provider request boundary."""

from __future__ import annotations

import json
import secrets
from dataclasses import replace

import pytest

from macp.adapters.fake import FakeProvider
from macp.runtime import review_stages
from macp.runtime.evidence import CheckOrigin
from macp.workspace import fixture_host
from macp.workspace.driver import CoderWorkflowStep
from macp.workspace.service import APIError, WorkspaceService
from macp.workspace.store import canonical_hash
from tests.macp.integration.test_fixture_host import BoundaryDouble, submit


def post(host, token, path, **payload):
    return host.request(token, "POST", "/v1/" + path, json.dumps(payload).encode())["data"]


def get(host, token, path):
    return host.request(token, "GET", "/v1/" + path)["data"]


def note(host, token, action, version, *, text=None, teammate="teammate_coder", **extra):
    data = {"teammate_id": teammate, "note_id": "preference", "expected_version": version,
            "idempotency_key": f"{teammate}-{action}-{version}"}
    if text is not None:
        data["text"] = text
    return post(host, token, "notes/" + action, **(data | extra))


def started_item(host, token, label):
    msg = post(host, token, "messages", thread_id=host.setup.thread.thread_id,
               body="Public work request.", idempotency_key=label + "-message")
    item = post(host, token, "items", source_message_id=msg["message_id"],
                objective="Handle this public assignment.", idempotency_key=label + "-item")
    work = item["work_item_id"]
    binding = post(host, token, "claims", work_item_id=work, expected_revision=item["revision"],
                   idempotency_key=label + "-claim")["binding"]
    now = get(host, token, "item?work_item_id=" + work)
    started = post(host, token, "start", work_item_id=work, expected_revision=now["revision"],
                   idempotency_key=label + "-start")
    assert started["command"]["model_requests"] == 1
    return work, binding["session_id"]


@pytest.fixture
def sent(monkeypatch):
    # Observe only AFTER the provider accepted the request. No full prompt,
    # credential or note body is persisted in evidence or printed by this test.
    original = FakeProvider.single_generate_async
    sent = {}

    async def observed(provider, messages, **kwargs):
        result = await original(provider, messages, **kwargs)
        packet = json.loads(provider.requests[-1][-1]["content"])
        assignment = packet["context"]["assignment"]
        envelope = json.loads(assignment["objective"]).get("confirmed_teammate_notes")
        sent.setdefault(assignment["session_id"], []).append(envelope)
        return result

    monkeypatch.setattr(FakeProvider, "single_generate_async", observed)
    return sent


def matches(actual, *, version, text):
    return len(actual) == 1 and (
        actual[0]["id"], actual[0]["version"], actual[0]["text"]
    ) == ("preference", version, text)


def safe_from(value, private):
    return all(secret not in json.dumps(value) for secret in private)


def shared_surfaces(host, token, work):
    return [get(host, token, route) for route in (
        "events", "messages?thread_id=" + host.setup.thread.thread_id, "items",
        "item?work_item_id=" + work, "status?work_item_id=" + work, "export?work_item_id=" + work,
    )]


@pytest.mark.parametrize("action", ["ask_human", "send_message"])
def test_note_echo_never_becomes_shared_history(tmp_path, monkeypatch, week02_no_network, action):
    state = tmp_path / "echo.db"
    secret, public = (s + secrets.token_hex(12) for s in ("private-", "public-"))
    saw_notes = []
    original = FakeProvider.single_generate_async

    async def echo(provider, messages, **kwargs):
        result = await original(provider, messages, **kwargs)
        packet = json.loads(provider.requests[-1][-1]["content"])
        notes = json.loads(packet["context"]["assignment"]["objective"])["confirmed_teammate_notes"]["notes"]
        saw_notes.append(bool(notes))
        body = notes[0]["text"] if notes else public
        if action == "ask_human":
            proposal = json.loads(result)
            proposal["args"]["question"] = body
        else:
            proposal = {"kind": "send_message", "args": {
                "channel_id": next(k for k in packet["reference_ids"] if k.startswith("channel_")),
                "recipient_ids": [owner_id], "message_type": "status", "body": body,
                "correlation_id": None, "reply_to": None, "artifact_ids": [],
            }}
        return json.dumps(proposal)

    monkeypatch.setattr(FakeProvider, "single_generate_async", echo)
    with WorkspaceService(state) as host:
        owner, member = host.setup.members
        owner_id = owner.user_id
        alice, bob = (host.setup.tokens[m.user_id] for m in (owner, member))
        note(host, alice, "confirm", 0, text=secret)
        work, _ = started_item(host, alice, "echo")
        binding, = host.workspace.bindings(work)
        message, = [o for o in host.runtime.list_outbox(binding.run_id) if o.kind == "deliver_message"]
        assert message.destination_id == owner_id and message.payload.body == secret
        assert safe_from(shared_surfaces(host, bob, work), (secret,))
        actual, = [e for e in get(host, bob, "events")["events"] if e["kind"] == "runtime_message"]
        assert actual["payload"]["notification"] == "worker_update_recorded" and "message" not in actual["payload"]
        # The new writer must never persist prose in shared storage, even when
        # the GET implementation also protects historical rows on read.
        db = host.workspace._connection
        stored = db.execute("SELECT data FROM collab_events WHERE id=?", (actual["event_id"],)).fetchone()[0]
        assert safe_from(stored, (secret,))
        note(host, alice, "withdraw", 1)
        clean_work, _ = started_item(host, alice, "public")
        assert saw_notes == [True, False]
        assert public in json.dumps(get(host, bob, "events"))
        if action == "ask_human":
            # A proven-public earlier effect on the same attempt must stay
            # public after a later note arrives. Replaying it must not conflict.
            note(host, alice, "confirm", 0, text=secret, note_id="later", idempotency_key="another-note")
            item = get(host, alice, "item?work_item_id=" + clean_work)
            answered = post(host, alice, "clarifications", work_item_id=clean_work, expected_revision=item["revision"],
                            body="Continue.", idempotency_key="answer-public-question")
            resumed = post(host, alice, "resume", work_item_id=clean_work, expected_revision=answered["revision"],
                           idempotency_key="continue-with-new-note")["command"]
            assert resumed["model_requests"] == 1 and resumed["state"] == "applied" and saw_notes == [True, False, True]
            same_attempt = [e["payload"] for e in get(host, bob, "events")["events"]
                            if e["work_item_id"] == clean_work and e["kind"] == "runtime_message"]
            assert len(same_attempt) == 2 and same_attempt[0]["message"]["body"] == public
            assert safe_from(same_attempt, (secret,)) and "message" not in same_attempt[1]
            note(host, alice, "withdraw", 1, note_id="later", idempotency_key="withdraw-later-note")
        # Simulate the exact immutable shared event/receipt from an older
        # writer. No v1/v2 records, ACLs, or private-input receipts are changed.
        raw = {"run_id": binding.run_id, "task_id": message.payload.task_id,
               "message": message.payload.model_dump(mode="json")}
        old = json.loads(stored) | {"payload": raw}
        row = db.execute("SELECT data FROM collab_projection_receipts WHERE binding_id=? AND source_id=? AND kind=?",
                         (binding.binding_id, message.event_id, "runtime_message")).fetchone()
        legacy_digest = canonical_hash({"payload": raw, "outcome": None, "waiting_reason": None, "cleanup_status": None})
        with host.workspace._write():
            db.execute("UPDATE collab_events SET data=? WHERE id=?", (json.dumps(old), actual["event_id"]))
            db.execute("UPDATE collab_projection_receipts SET data=? WHERE binding_id=? AND source_id=? AND kind=?",
                       (json.dumps(json.loads(row[0]) | {"payload_hash": legacy_digest}), binding.binding_id,
                        message.event_id, "runtime_message"))

    with WorkspaceService(state) as reopened:
        assert safe_from(shared_surfaces(reopened, bob, work), (secret,))
        assert public in json.dumps(shared_surfaces(reopened, bob, clean_work))
        # Repeat the legacy outbox delivery at this crash boundary: a replay
        # must neither publish the older body nor conflict with the first write.
        monkeypatch.setattr(reopened.bridge.controller, "notifications", lambda _: (message,))
        assert reopened.bridge.project_notifications(work) == 0
        assert safe_from(get(reopened, bob, "events"), (secret,))
        # With the exact event still present, lose either an old inclusion list
        # or the extension input receipt completely. Neither loss declassifies
        # a note-enabled scope. These are synthetic tables in this test only.
        db = reopened.workspace._connection
        row = db.execute("SELECT request_id,data FROM collab_coder_turn_inputs WHERE work_item_id=?", (work,)).fetchone()
        with reopened.workspace._write():
            if action == "ask_human":
                unknown = json.loads(row[1]) | {"included_notes": None, "notes_version": None, "notes_sha256": None}
                db.execute("UPDATE collab_coder_turn_inputs SET data=? WHERE request_id=?", (json.dumps(unknown), row[0]))
            else:
                db.execute("DELETE FROM collab_coder_boundaries WHERE request_id=?", (row[0],))
                db.execute("DELETE FROM collab_coder_turn_inputs WHERE request_id=?", (row[0],))
        assert safe_from(get(reopened, bob, "events"), (secret,))
        assert public in json.dumps(get(reopened, bob, "events"))


def test_real_tool_echo_excluded_after_withdrawal_on_same_attempt(tmp_path, monkeypatch, week02_no_network):
    secret = "tool-private-" + secrets.token_hex(16)
    sent = []
    original = FakeProvider.single_generate_async
    capture = fixture_host.FixtureExecutorPort._observation
    configured = fixture_host._workflow

    def wait_after_write(version, *args):
        # Use the normal admitted broker and its two bounded fs handlers, then
        # exercise an actual public human wait and resume on that same attempt.
        workflow = configured(version, *args)
        ask = CoderWorkflowStep("ask_human", "v1", "ask_human", lambda _: json.dumps({
            "kind": "ask_human", "args": {"question": "Please confirm.", "answer_contract": "A yes or no.",
                                          "deadline_seconds": 60},
        }))
        return replace(workflow, steps=(*workflow.steps[:2], ask))

    async def echo(provider, messages, **kwargs):
        response = await original(provider, messages, **kwargs)
        wire = provider.requests[-1]
        packet = json.loads(wire[-1]["content"])
        context = packet["context"]
        objective = json.loads(context["assignment"]["objective"])
        envelope = objective.pop("confirmed_teammate_notes")
        contains_raw = secret in json.dumps(wire)
        context["assignment"]["objective"] = json.dumps(objective)
        elsewhere = secret in json.dumps([wire[:-1], packet])
        sent.append((contains_raw, len(envelope["notes"]), elsewhere, context["assignment"]["session_id"]))
        proposal = json.loads(response)
        if proposal["args"].get("tool_name") == "fs.write":
            # Deliberately copy a real *sent* note into the actual tool arguments.
            proposal["args"]["arguments"]["text"] += "\n# " + envelope["notes"][0]["text"] + "\n"
            return json.dumps(proposal)
        return response

    def observed(request, job, result):
        observation = capture(request, job, result)
        if request.tool_name == "fs.write":
            quoted = request.arguments.text.splitlines()[-1]
            return observation.model_copy(update={"result": observation.result.model_copy(update={
                "safe_summary": quoted, "stdout": quoted,
            })})
        return observation

    monkeypatch.setattr(FakeProvider, "single_generate_async", echo)
    monkeypatch.setattr(fixture_host.FixtureExecutorPort, "_observation", staticmethod(observed))
    monkeypatch.setattr(fixture_host, "_workflow", wait_after_write)
    with fixture_host._FixtureWorkspaceService(
        tmp_path / "host", tmp_path / "execution", BoundaryDouble(), CheckOrigin(backend="test_double"),
    ) as host:
        alice, bob = host.setup.tokens.values()
        note(host, alice, "confirm", 0, text=secret)
        control, start, _ = submit(host, alice)
        work = start["work_item_id"]
        started = control("start", **start)["command"]
        assert (started["state"], started["model_requests"], started["decision_kind"]) == ("applied", 3, "ask_human")
        receipt = host.bridge._receipt(host.workspace.command_for_item(work))
        _, private = host.bridge.controller.operation_observations(receipt)
        assert not safe_from(private.safe_summary, (secret,)) and not safe_from(private.stdout, (secret,))
        note(host, alice, "withdraw", 1)
        before = get(host, alice, "item?work_item_id=" + work)
        answered = control("clarifications", work_item_id=work, expected_revision=before["revision"], body="Confirmed.",
                           idempotency_key="answer-after-withdraw")
        resumed = control("resume", work_item_id=work, expected_revision=answered["revision"],
                          idempotency_key="resume-withdrawn")["command"]
        assert (resumed["state"], resumed["model_requests"], resumed["error_code"]) == ("applied", 1, None)
        assert [r[:3] for r in sent] == [(True, 1, False)] * 3 + [(False, 0, False)]
        assert len({r[-1] for r in sent}) == 1
        assert safe_from(shared_surfaces(host, bob, work), (secret,))

        # Restore the real captured observation in an old raw event shape: a
        # read after withdrawal still must not show the old private tool prose.
        db = host.workspace._connection
        binding, = host.workspace.bindings(work)
        with host.workspace._write():
            row = db.execute("SELECT data FROM collab_projection_receipts WHERE binding_id=? AND source_id=? AND kind=?",
                             (binding.binding_id, private.operation_id, "runtime_tool_observation")).fetchone()
            event_id = json.loads(row[0])["event_id"]
            event = json.loads(db.execute("SELECT data FROM collab_events WHERE id=?", (event_id,)).fetchone()[0])
            event["payload"].update(operation_id=private.operation_id, safe_summary=private.safe_summary, error_code=None)
            db.execute("UPDATE collab_events SET data=? WHERE id=?", (json.dumps(event), event_id))
        assert safe_from(get(host, bob, "events"), (secret,))


@pytest.mark.parametrize("has_note", [True, False])
def test_reviewer_echo_not_in_other_roles_complete_model_request(tmp_path, monkeypatch, week02_no_network, has_note):
    marker = "review-finding-" + secrets.token_hex(16)
    sent = {}
    original = FakeProvider.single_generate_async

    async def echo(provider, messages, **kwargs):
        result = await original(provider, messages, **kwargs)
        wire = provider.requests[-1]
        assignment = json.loads(wire[-1]["content"])["context"]["assignment"]
        objective = json.loads(assignment["objective"])
        sent.setdefault(assignment["session_id"], []).append(marker in json.dumps(wire))
        proposal = json.loads(result)
        if "review" in objective and proposal["args"].get("claimed_outcome") == "partial":
            envelope = objective.get("confirmed_teammate_notes")
            # Read exactly what the Reviewer was sent and deliberately quote it.
            finding = envelope["notes"][0]["text"] if has_note else marker
            proposal["args"]["remaining_issues"] = [finding]
            return json.dumps(proposal)
        return result

    monkeypatch.setattr(FakeProvider, "single_generate_async", echo)
    with fixture_host._FixtureWorkspaceService(
        tmp_path / "host", tmp_path / "execution", BoundaryDouble(),
        CheckOrigin(backend="test_double"), review_mode="request_changes",
    ) as host:
        alice, bob = host.setup.tokens.values()
        if has_note:
            note(host, alice, "confirm", 0, text=marker, teammate="teammate_reviewer")
        control, start, _ = submit(host, alice, model_budget=14)
        work = start["work_item_id"]
        result = control("start", **start)["command"]
        assert (result["state"], result["model_requests"]) == ("applied", 14)
        receipt = host.bridge._receipt(host.workspace.command_for_item(work))
        first = review_stages.review_record(host.bridge.controller, receipt, 0)
        assert first.report.decision.args.remaining_issues == (marker,)
        stages = {s.stage: sent[s.session_id] for s in host.workspace.stage_bindings(work)}
        assert stages["coder"] == [False] * 6
        assert stages["reviewer"] == stages["rework_reviewer"] == [has_note]
        assert stages["rework_coder"] == [not has_note] * 6
        assert safe_from(shared_surfaces(host, bob, work), (marker,))


def test_authenticated_edit_restart_isolation_and_withdrawal(tmp_path, sent, week02_no_network,
                                                              record_property, caplog):
    state = tmp_path / "private-rft08.sqlite3"
    v1, v2 = ("private-" + secrets.token_hex(16) for _ in range(2))
    with WorkspaceService(state) as host:
        owner, member = host.setup.members
        alice, bob = (host.setup.tokens[p.user_id] for p in (owner, member))
        confirm = note(host, alice, "confirm", 0, text=v1)
        assert confirm["version"] == 1 and safe_from(confirm, (v1,))
        first_id, first_session = started_item(host, alice, "before")
        assert matches(sent[first_session][0]["notes"], version=1, text=v1)
        first = get(host, alice, "note-receipts?work_item_id=" + first_id)[0]
        edit = note(host, alice, "edit", 1, text=v2)
        assert edit["version"] == 2 and edit["source_message_id"] != confirm["source_message_id"]
        with pytest.raises(APIError) as conflict:
            note(host, alice, "edit", 1, text=v1, idempotency_key="stale")
        assert conflict.value.status == 409

    with WorkspaceService(state) as host:
        snapshot = get(host, alice, "notes?teammate_id=teammate_coder")
        work_id, session_id = started_item(host, alice, "reopened")
        second = get(host, alice, "note-receipts?work_item_id=" + work_id)[0]
        assert session_id != first_session and second["session_id"] == session_id
        assert matches(sent[session_id][0]["notes"], version=2, text=v2)
        assert (snapshot["sha256"], snapshot["version"]) == (second["notes_sha256"], 2)
        assert second["notes_sha256"] == sent[session_id][0]["sha256"] != first["notes_sha256"]
        assert second["notes_version"] == 2 and second["request_attempts"] == 1
        assert second["included_notes"] == [{"note_id": "preference", "version": 2}]
        for route in ("notes?teammate_id=teammate_coder", "note-receipts?work_item_id=" + work_id):
            with pytest.raises(APIError) as denied:
                get(host, bob, route)
            assert denied.value.status == 403
        with pytest.raises(APIError) as denied:
            note(host, bob, "withdraw", 2)
        assert denied.value.status == 403
        # A legitimate task owned by another human still runs, without seeing
        # the project owner's private note even on the same stable Coder.
        _, foreign_session = started_item(host, bob, "foreign")
        assert sent[foreign_session] == [None]
        withdrawn = note(host, alice, "withdraw", 2)
        assert withdrawn["withdrawn"] and withdrawn["version"] == 3
        assert note(host, alice, "confirm", 0, text=v1) == confirm  # historical replay, not reactivation
        third_id, third_session = started_item(host, alice, "withdrawn")
        third = get(host, alice, "note-receipts?work_item_id=" + third_id)[0]
        actual = sent[third_session][0]
        assert actual["notes"] == [] and snapshot["sha256"] != actual["sha256"] == third["notes_sha256"]
        assert (third["notes_version"], third["request_attempts"], third["included_notes"]) == (3, 1, [])
        assert len({r["session_id"] for r in (first, second, third)}) == 3
        assert get(host, alice, "note-receipts?work_item_id=" + work_id) == [second]
        shared = [
            get(host, bob, "events"), get(host, bob, "messages?thread_id=" + host.setup.thread.thread_id),
            get(host, bob, "status?work_item_id=" + work_id), get(host, bob, "export?work_item_id=" + work_id),
        ]
        assert safe_from([shared, first, second, third, caplog.text], (v1, v2))
        evidence = {"case": "host_restart_and_withdraw", "provider": "fake", "other_member_http": 403,
                    "other_member_request_excluded": True, "actual_request_compared": True,
                    "requests": [first, second, third]}
        record_property("rft08_receipts", json.dumps(evidence, separators=(",", ":")))


def test_reviewer_gets_its_own_notes_and_no_coder_body(tmp_path, sent, week02_no_network):
    secrets_by_role = {r: secrets.token_hex(16) for r in ("coder", "reviewer")}
    with fixture_host._FixtureWorkspaceService(
        tmp_path / "host", tmp_path / "execution", BoundaryDouble(),
        CheckOrigin(backend="test_double"), review_mode="accept",
    ) as host:
        alice = next(iter(host.setup.tokens.values()))
        for role, body in secrets_by_role.items():
            note(host, alice, "confirm", 0, text=body, teammate="teammate_" + role)
        control, start, _ = submit(host, alice, model_budget=7)
        assert control("start", **start)["command"]["model_requests"] == 7
        rows = get(host, alice, "note-receipts?work_item_id=" + start["work_item_id"])
        assert len(rows) == 7 and len(sent) == 2
        for stage in host.workspace.stage_bindings(start["work_item_id"]):
            role = stage.stage
            calls = sent[stage.session_id]
            receipts = [r for r in rows if r["session_id"] == stage.session_id]
            assert len(calls) == len(receipts) == (6 if role == "coder" else 1)
            for call, row in zip(calls, receipts, strict=True):
                assert matches(call["notes"], version=1, text=secrets_by_role[role])
                assert row["notes_sha256"] == call["sha256"] and row["notes_version"] == 1
                assert row["included_notes"] == [{"note_id": "preference", "version": 1}]


def test_note_authority_and_frozen_pilot_are_not_client_selectable(tmp_path):
    state = tmp_path / "state"
    with WorkspaceService(state) as host:
        owner, other = host.setup.members
        alice, bob = (host.setup.tokens[p.user_id] for p in (owner, other))
        for forged in ({"confirmed_by": owner.user_id}, {"source_message_id": "made-up"},
                       {"workspace_id": owner.workspace_id}, {"expected_version": 1}):
            with pytest.raises(APIError) as invalid:
                note(host, alice, "confirm", 0, text="private test entry", **forged)
            assert invalid.value.status == 400
        host.workspace.set_member_enabled(owner, other.user_id, False)
        with pytest.raises(APIError) as disabled:
            get(host, bob, "notes?teammate_id=teammate_coder")
        assert disabled.value.status == 401
        note(host, alice, "confirm", 0, text="private test entry")
        with pytest.raises(APIError) as different:
            note(host, alice, "confirm", 0, text="different")
        assert different.value.status == 409
    with WorkspaceService(state, frozen_empty_notes=True) as frozen:
        with pytest.raises(APIError) as blocked:
            note(frozen, alice, "withdraw", 1)
        assert blocked.value.code == "pilot_notes_frozen_empty" and frozen.bridge.note_host is None
