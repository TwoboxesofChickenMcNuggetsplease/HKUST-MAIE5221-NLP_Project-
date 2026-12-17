"""Offline contract and end-to-end coverage for the dynamic workbench."""

from __future__ import annotations

import hashlib
import json
from http.client import HTTPConnection
from threading import Barrier, Event, Lock, Thread
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest
from live_generic_browser_fixture import (
    FEEDBACK,
    FILE,
    GUIDE,
    PLAN,
    QUESTION,
    REVISED,
    WORK,
    TactileLibraryMock,
    assignment,
    completion,
    previous,
)

from macp.workspace.live_generic import LiveGenericRuns, RunProblem
from macp.workspace.live_generic_hkgai import HKCHAT_BASE_URL
from macp.workspace.live_plan import Skill, parse_skill
from scripts.live_generic_server import LiveGenericServer


def request(server, method, path, data=None, *, origin=True, **headers):
    with_headers = dict(headers)
    if data is not None:
        with_headers["Content-Type"] = "application/json"
    if origin:
        with_headers["Origin"] = (
            f"http://127.0.0.1:{server.server_port}" if origin is True else origin
        )
    client = HTTPConnection("127.0.0.1", server.server_port, timeout=4)
    try:
        client.request(
            method,
            path,
            body=None if data is None else json.dumps(data).encode("utf-8"),
            headers=with_headers,
        )
        response = client.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        client.close()


def wait_for(check, matched):
    end = monotonic() + 6
    while monotonic() < end:
        value = check()
        if matched(value):
            return value
        sleep(0.01)
    pytest.fail("The isolated run did not reach the required state.")


def terminal(runs, run_id):
    return wait_for(
        lambda: runs.status(run_id),
        lambda s: s["status"] in {"succeeded", "blocked", "failed"},
    )


def read_events(folder):
    return [
        json.loads(line) for line in (folder / "events.jsonl").read_bytes().splitlines()
    ]


@pytest.fixture
def server_for():
    active = []

    def start(runs):
        server = LiveGenericServer(runs, port=0)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        active.append((server, thread))
        return server

    yield start
    for server, thread in active:
        server.shutdown()
        thread.join(timeout=6)
        server.server_close()


def test_dynamic_library_end_to_end(tmp_path, server_for):
    # Keep the pasted task unchanged. Both independent jobs must start before either can finish.
    original = (
        "  " + QUESTION.replace("\n", "\r\n") + "\r\n\tCall the entrance ‘Café wing’. "
    )
    mock = TactileLibraryMock(original)
    peers = Barrier(3, timeout=5)
    release = Event()

    def provider(req):
        if assignment(json.loads(req.content)["messages"][0]["content"]) in (
            "signs",
            "path",
        ):
            peers.wait()
            assert release.wait(5)
        return mock(req)

    runs = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(provider))
    server = server_for(runs)
    run_id = uuid4().hex
    route = f"/api/runs/{run_id}"
    body = {"run_id": run_id, "question": original}
    status, headers, page = request(server, "GET", "/")
    assert (
        status == 200
        and b"/app.js" in page
        and "default-src 'none'" in headers["Content-Security-Policy"]
    )
    assert (
        request(server, "POST", "/api/runs", body, origin="http://example.invalid")[0]
        == 403
    )
    assert request(server, "POST", "/api/runs", body, origin=False)[0] == 403
    assert request(server, "GET", "/", Host="example.invalid")[0] == 403
    assert not (tmp_path / run_id).exists()

    try:
        assert request(server, "POST", "/api/runs", body)[0] == 202
        peers.wait()
        assert request(server, "GET", route + "/download")[0] == 404
        progress = json.loads(request(server, "GET", route)[2])
        assert progress["status"] == "running" and progress["artifact"] is None
        assert [s["status"] for s in progress["stages"]] == [
            "succeeded",
            "running",
            "running",
            "pending",
        ]
        assert request(server, "POST", "/api/runs", body)[0] == 200
        for change in (
            {"question": "changed"},
            {"preview": True},
            {"run_id": uuid4().hex},
            {"skill": {"format": "markdown", "content": "Use a team."}},
        ):
            assert request(server, "POST", "/api/runs", {**body, **change})[0] == 409
    finally:
        release.set()

    snapshot = terminal(runs, run_id)
    assert snapshot["status"] == "succeeded" and snapshot["mode"] == "offline"
    assert snapshot["answer"] == GUIDE
    assert len(mock.payloads) == 6
    stages = snapshot["stages"]
    planner, signs, path, check, revision, final = stages
    assert [s["kind"] for s in stages] == [
        "planning",
        "work",
        "work",
        "work",
        "revision",
        "synthesis",
    ]
    assert (
        signs["agent_id"]
        == check["agent_id"]
        != path["agent_id"]
        == revision["agent_id"]
    )
    assert revision["replaces"] == "path" and revision["reply"]["text"] == REVISED
    assert check["read_reply_ids"] == [signs["reply"]["id"], path["reply"]["id"]]
    assert final["read_reply_ids"] == [
        s["reply"]["id"] for s in (signs, revision, check)
    ]
    assert len({s["receipt"]["request_id"] for s in stages}) == len(stages)
    assert all(
        s["receipt"]["history_count"] == len(s["read_reply_ids"]) for s in stages
    )
    assert all(s["receipt"]["request_attempts"] == 1 for s in stages)
    assert all(
        s["receipt"]["question_sha256"] == snapshot["question_sha256"] for s in stages
    )
    assert all(s["status"] == "succeeded" for s in stages)
    assert planner["reply"]["text"] == PLAN["intent"]
    handoff, second, feedback, response = snapshot["messages"]
    assert handoff["kind"] == second["kind"] == "handoff"
    assert feedback["text"] == FEEDBACK and feedback["to"] == "routes"
    assert (
        response["kind"] == "response"
        and response["in_reply_to"] == feedback["reply_id"]
    )
    assert response["to"] == "access" and response["text"] == REVISED
    assert previous(mock.payloads[-1])[1]["text"] == REVISED

    folder = tmp_path / run_id
    assert (folder / "question.txt").read_bytes() == original.encode("utf-8")
    assert [p.name for p in (folder / "artifact").iterdir()] == [FILE]
    assert len(list(folder.glob("reply_*.txt"))) == len(stages)
    events = read_events(folder)
    assignments = [entry for entry in events if entry["event"] == "step_assigned"]
    assert {e["step_id"] for e in assignments} == {s["id"] for s in stages}
    assert [e["step_id"] for e in events if e["event"] == "candidate_exported"] == [
        final["id"]
    ]
    assert snapshot["artifact"]["source_reply_id"] == final["reply"]["id"]
    assert snapshot["artifact"]["download_url"] == route + "/download"
    status, headers, content = request(server, "GET", route + "/download")
    assert status == 200 and content == GUIDE.encode("utf-8")
    assert headers["Content-Type"] == "application/octet-stream"
    assert headers["Content-Disposition"] == f'attachment; filename="{FILE}"'
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert hashlib.sha256(content).hexdigest() == snapshot["artifact"]["sha256"]
    assert request(server, "GET", route + "/artifact/" + FILE)[0] == 404
    assert request(server, "GET", route + "/question.txt")[0] == 404
    (folder / "artifact" / FILE).write_bytes(b"tampered")
    assert request(server, "GET", route + "/download")[0] == 404


SINGLE = {
    **PLAN,
    "roles": PLAN["roles"][:1],
    "steps": PLAN["steps"][:1],
}


@pytest.mark.parametrize(
    "fault, code, outcome, request_sent, http_status",
    [
        ("connect", "provider_connect_error", "connect_not_sent", False, None),
        ("auth", "provider_auth_error", "http_response", True, 401),
        ("read", "provider_outcome_unknown", "send_unknown", None, None),
    ],
)
def test_transport_block_retains_completed_stages_without_retry(
    tmp_path, fault, code, outcome, request_sent, http_status
):
    calls = []

    def provider(req):
        calls.append(req)
        if len(calls) == 1:
            return completion(
                json.dumps(
                    {
                        **SINGLE,
                        "steps": [
                            {"id": "first", "role": "access", "task": "Start."},
                            {
                                "id": "next",
                                "role": "access",
                                "task": "Continue.",
                                "depends_on": ["first"],
                            },
                            {
                                "id": "last",
                                "role": "access",
                                "task": "End.",
                                "depends_on": ["next"],
                            },
                        ],
                    }
                )
            )
        if len(calls) == 2:
            return completion(json.dumps({"text": "First result"}))
        if fault == "auth":
            return httpx.Response(
                401, json={"error": "raw provider error must not be logged"}
            )
        failure = httpx.ConnectError if fault == "connect" else httpx.ReadTimeout
        raise failure("raw provider error must not be logged", request=req)

    run_id = uuid4().hex
    transport = httpx.MockTransport(provider)
    runs = LiveGenericRuns(tmp_path, transport=transport)
    runs.submit(run_id, QUESTION)
    state = terminal(runs, run_id)
    assert state["status"] == "blocked" and state["issue"]["code"] == code
    assert state["artifact"] is None and runs.download(run_id) is None
    _, first, second, *rest = state["stages"]
    assert first["reply"]["text"] == "First result" and first["status"] == "succeeded"
    assert (
        second["read_reply_ids"] == [first["reply"]["id"]]
        and second["status"] == "blocked"
    )
    assert second["receipt"]["request_sent"] is request_sent
    assert second["receipt"]["http_status"] == http_status
    assert second["receipt"]["outcome"] == outcome
    assert second["receipt"]["request_attempts"] == 1
    assert all(s["status"] == "skipped" and s["receipt"] is None for s in rest)
    recovered = LiveGenericRuns(tmp_path, transport=transport)
    assert recovered.submit(run_id, QUESTION) == (False, state)
    assert len(calls) == 3 and not (tmp_path / run_id / "artifact").exists()
    assert (
        b"raw provider error" not in (tmp_path / run_id / "events.jsonl").read_bytes()
    )


@pytest.mark.parametrize(
    "bad",
    [
        "no file envelope",
        "@@FILE ../outside.html\ntext\n@@END",
        "@@FILE NUL.html\ndata\n@@END",
        "@@FILE a.md\nx\n@@END\n@@FILE b.md\ny\n@@END",
    ],
)
def test_malformed_synthesis_artifact_is_not_a_success(tmp_path, bad):
    # All three attempts violate the envelope. No attempt may write a file.
    replies = iter((json.dumps(SINGLE), json.dumps(WORK["signs"]), bad, bad, bad))
    runs = LiveGenericRuns(
        tmp_path, transport=httpx.MockTransport(lambda _: completion(next(replies)))
    )
    run_id = uuid4().hex
    runs.submit(run_id, QUESTION)
    state = terminal(runs, run_id)
    assert state["status"] == "failed" and state["issue"]["code"] == "invalid_artifact"
    assert len(state["stages"][-1]["receipts"]) == 3
    assert not (tmp_path / run_id / "artifact").exists()
    assert (
        state["stages"][-1]["status"] == "failed"
        and state["stages"][-1]["reply"]["text"] == bad
    )
    assert state["artifact"] is None and runs.download(run_id) is None
    reply_id = state["stages"][-1]["reply"]["id"]
    assert (tmp_path / run_id / f"{reply_id}.txt").read_bytes().decode("utf-8") == bad


def test_course_http_wiring_and_secret_guard_without_network(tmp_path, monkeypatch):
    key = "synthetic-unshared-test-token"
    monkeypatch.setenv("HKCHAT_API_KEY", key)
    monkeypatch.setenv("HKGAI_BASE_URL", "https://irrelevant.invalid")
    calls = []

    async def provider(_self, req):
        calls.append(req)
        assert str(req.url) == HKCHAT_BASE_URL + "/chat/completions"
        assert req.headers["Authorization"] == f"Bearer {key}"
        assert key.encode() not in req.content
        return completion(f"role response accidentally echoes {key}")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", provider)
    runs = LiveGenericRuns(tmp_path)
    bad_id = uuid4().hex
    with pytest.raises(RunProblem, match="question_contains_credential"):
        runs.submit(bad_id, QUESTION + key)
    assert not (tmp_path / bad_id).exists()
    run_id = uuid4().hex
    runs.submit(run_id, QUESTION)
    state = terminal(runs, run_id)
    assert state["status"] == "failed" and state["mode"] == "hkgai" and len(calls) == 1
    assert state["issue"]["code"] == "reply_contains_credential"
    assert (
        state["stages"][0]["receipt"]["transport"] == "https"
        and state["stages"][0]["reply"] is None
    )
    assert all(
        key.encode() not in p.read_bytes()
        for p in (tmp_path / run_id).rglob("*")
        if p.is_file()
    )


def test_missing_credential_is_blocked_without_an_attempt(tmp_path, monkeypatch):
    monkeypatch.delenv("HKCHAT_API_KEY", raising=False)
    monkeypatch.setenv("HKGAI_API_KEY", "historical-key-not-for-hkchat")

    async def must_not_call(*args):
        pytest.fail("No network can be attempted with a missing credential.")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", must_not_call)
    runs = LiveGenericRuns(tmp_path)
    run_id = uuid4().hex
    runs.submit(run_id, QUESTION)
    state = terminal(runs, run_id)
    assert (
        state["status"] == "blocked"
        and state["issue"]["code"] == "missing_hkgai_api_key"
    )
    assert state["stages"][0]["receipt"]["request_attempts"] == 0


def test_interrupted_run_never_replays_on_restart(tmp_path):
    run_id = uuid4().hex

    transport = httpx.MockTransport(TactileLibraryMock())
    runs = LiveGenericRuns(tmp_path, transport=transport)
    runs.submit(run_id, QUESTION)
    state = terminal(runs, run_id)
    # Re-create a persisted snapshot in which the process ended during the second call.
    initials = state["stages"]
    initials[1].update(status="running", reply=None, receipt=None)
    for stage in initials[2:]:
        stage.update(status="pending", reply=None, receipt=None)
    state.update(status="running", artifact=None, issue=None, finished_at=None)
    (tmp_path / run_id / "run.json").write_text(json.dumps(state), encoding="utf-8")

    def must_not_call(_):
        pytest.fail("An unresolved send must never be resumed automatically.")

    recovered = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(must_not_call))
    started, saved = recovered.submit(run_id, QUESTION)
    assert started is False and saved["status"] == "blocked"
    assert saved["issue"]["code"] == "run_interrupted"
    assert saved["stages"][0]["reply"] == initials[0]["reply"]
    assert (
        saved["stages"][1]["status"] == "blocked"
        and saved["stages"][2]["status"] == "skipped"
    )
    assert recovered.download(run_id) is None


def test_all_examples_use_the_same_dynamic_runner(tmp_path, server_for):
    calls = []

    def provider(req):
        system = json.loads(req.content)["messages"][0]["content"]
        calls.append(system)
        if system.startswith("Plan this task"):
            roster = json.loads(system.splitlines()[-1])["roles"]
            return completion(
                json.dumps(
                    {
                        "intent": "Check source material",
                        "deliverable": "Brief",
                        "acceptance": ["Cite work."],
                        "steps": [
                            {
                                "id": "step_" + r["id"],
                                "role": r["id"],
                                "task": "Contribute.",
                            }
                            for r in roster
                        ],
                    }
                )
            )
        if system.startswith("Synthesize"):
            return completion("@@FILE brief.md\nAn integrated answer.\n@@END")
        return completion('{"text":"Evidence."}')

    runs = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(provider))
    server = server_for(runs)
    samples = json.loads(request(server, "GET", "/api/examples")[2])["examples"]
    counts = {}
    for sample in samples:
        calls.clear()
        doc = parse_skill(sample["skill"])
        assert isinstance(doc, Skill)
        run_id = uuid4().hex
        body = {
            "run_id": run_id,
            "question": sample["question"],
            "skill": sample["skill"],
        }
        assert request(server, "POST", "/api/runs", body)[0] == 202
        state = terminal(runs, run_id)
        assert state["status"] == "succeeded" and state["source"] == "document"
        assert state["plan"]["roles"] == doc.model_dump()["roles"]
        counts[sample["id"]] = len(doc.roles)
        assert len(calls) == len(doc.roles) + 2
        for r in doc.roles:
            assert sum(r.model_dump_json() in s for s in calls[1:-1]) == 1
        assert runs.download(run_id) == ("brief.md", b"An integrated answer.")
    assert counts == {"software": 3, "newsroom": 2, "fund": 5}


def test_hybrid_extensions_require_review_and_bind_the_limits(tmp_path, server_for):
    mock = TactileLibraryMock()
    runs = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(mock))
    server = server_for(runs)
    guidance = "Retain the original terminology."
    doc = {"version": 1, "roles": PLAN["roles"][:1], "guidance": guidance}
    body = {
        "run_id": uuid4().hex,
        "question": QUESTION,
        "skill": {"format": "json", "content": json.dumps(doc)},
        "hybrid": True,
        "max_roles": 2,
        "max_steps": 3,
    }
    route = f"/api/runs/{body['run_id']}"
    assert request(server, "POST", "/api/runs", body)[0] == 202
    state = wait_for(
        lambda: runs.status(body["run_id"]),
        lambda s: s["status"] == "awaiting_confirmation",
    )
    assert state["source"] == "hybrid" and len(mock.payloads) == 1
    assert state["plan"]["roles"][0] == doc["roles"][0]
    assert len(state["plan"]["roles"]) == 2
    assert "1-2 roles and 1-3 steps" in mock.payloads[0]["messages"][0]["content"]
    assert request(server, "POST", "/api/runs", body)[0] == 200
    for delta in (
        {"hybrid": False},
        {"max_roles": 3},
        {"max_steps": 4},
        {"output_extension": "html"},
    ):
        assert request(server, "POST", "/api/runs", {**body, **delta})[0] == 409
    assert len(mock.payloads) == 1
    assert request(server, "POST", route + "/confirm", {})[0] == 202
    assert terminal(runs, body["run_id"])["status"] == "succeeded"
    assert all(guidance in req["messages"][0]["content"] for req in mock.payloads)


def test_requested_format_applies_through_synthesis_and_download(tmp_path, server_for):
    calls = []

    def provider(req):
        prompt = json.loads(req.content)["messages"][0]["content"]
        step = assignment(prompt)
        calls.append(step)
        if step == "planning":
            assert '"extension":"html"' in prompt
            return completion(json.dumps(SINGLE))
        if step == "synthesis":
            assert "@@FILE answer.html" in prompt
            if calls.count(step) == 1:
                return completion("@@FILE answer.md\nSource listing.\n@@END")
            return completion(
                "@@FILE answer.html\n<html><body>Map</body></html>\n@@END"
            )
        return completion(json.dumps({"text": "Produce an indoor map."}))

    runs = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(provider))
    server = server_for(runs)
    body = {"run_id": uuid4().hex, "question": QUESTION, "output_extension": "html"}
    assert request(server, "POST", "/api/runs", body)[0] == 202
    state = terminal(runs, body["run_id"])
    assert state["status"] == "succeeded"
    assert state["planning_options"]["output_extension"] == "html"
    assert state["plan"]["output"]["extension"] == "html"
    assert calls == ["planning", SINGLE["steps"][0]["id"], "synthesis", "synthesis"]
    assert runs.download(body["run_id"]) == (
        "answer.html",
        b"<html><body>Map</body></html>",
    )
    assert request(server, "POST", "/api/runs", body)[0] == 200
    other = {**body, "output_extension": "md"}
    assert request(server, "POST", "/api/runs", other)[0] == 409
    assert len(calls) == 4


def test_invalid_planning_options_never_create_a_run(tmp_path):
    mock = TactileLibraryMock()
    runs = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(mock))
    skill = {
        "format": "json",
        "content": json.dumps({"version": 1, "roles": PLAN["roles"]}),
    }
    for options in (
        {"hybrid": True},
        {"hybrid": "false", "skill": skill},
        {"hybrid": True, "skill": {"format": "markdown", "content": "Only prose."}},
        {"max_roles": True},
        {"output_extension": ".html"},
        {"output_extension": ["html"]},
        {"max_steps": 13},
        {"max_steps": 1, "skill": skill},
        {"max_roles": 1, "skill": skill},
    ):
        with pytest.raises(RunProblem, match="invalid_planning_options"):
            runs.submit(uuid4().hex, QUESTION, **options)
    assert not mock.payloads and not list(tmp_path.iterdir())


def test_parallel_limit_and_out_of_order_dependencies(tmp_path):
    lock = Lock()
    release = Event()
    workers = []
    first_three = Event()
    steps = [{"id": f"job{n}", "role": "access", "task": "Study."} for n in range(5)]
    join = {
        "id": "merge",
        "role": "access",
        "task": "Compare.",
        "depends_on": ["job4", "job0"],
    }

    def provider(req):
        payload = json.loads(req.content)
        step = assignment(payload["messages"][0]["content"])
        if step == "planning":
            return completion(json.dumps({**SINGLE, "steps": [join, *steps]}))
        if step == "synthesis":
            return completion("@@FILE out.md\nAll five inputs.\n@@END")
        with lock:
            workers.append(step)
            if len(workers) == 3:
                first_three.set()
        assert release.wait(5)
        if step == "merge":
            assert [i["text"] for i in previous(payload)] == ["job4", "job0"]
        else:
            assert previous(payload) == []
        return completion(json.dumps({"text": step}))

    runs = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(provider))
    run_id = uuid4().hex
    runs.submit(run_id, QUESTION)
    try:
        assert first_three.wait(5)
        assert set(workers) == {"job0", "job1", "job2"}
        assert sum(s["status"] == "running" for s in runs.status(run_id)["stages"]) == 3
    finally:
        release.set()
    assert terminal(runs, run_id)["status"] == "succeeded"
    assert sorted(workers) == sorted(s["id"] for s in [join, *steps])


@pytest.mark.parametrize(
    "skill,preview",
    [
        (
            {
                "format": "markdown",
                "content": "Use an access specialist and a route designer.",
            },
            False,
        ),
        (None, True),
    ],
)
def test_review_gate_preserves_plan_and_never_duplicates(tmp_path, skill, preview):
    mock = TactileLibraryMock()
    runs = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(mock))
    run_id = uuid4().hex
    args = {"run_id": run_id, "question": QUESTION, "preview": preview, "skill": skill}
    runs.submit(**args)
    state = wait_for(
        lambda: runs.status(run_id), lambda s: s["status"] == "awaiting_confirmation"
    )
    assert state["source"] == ("extracted" if skill else "auto")
    assert runs.submit(**args) == (False, state)
    assert len(mock.payloads) == 1
    assert runs.confirm(run_id)[0] is True
    assert runs.confirm(run_id)[0] is False
    finished = terminal(runs, run_id)
    assert finished["plan"] == state["plan"]
    assert finished["status"] == "succeeded"
    assert runs.confirm(run_id) == (False, finished)
    assert len(mock.payloads) == 6


def test_restart_never_confirms_with_different_credentials(tmp_path):
    mock = TactileLibraryMock()
    runs = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(mock))
    run_id = uuid4().hex
    runs.submit(run_id, QUESTION, preview=True)
    wait_for(
        lambda: runs.status(run_id), lambda s: s["status"] == "awaiting_confirmation"
    )
    recovered = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(mock))
    started, state = recovered.confirm(run_id)
    assert not started and state["status"] == "blocked"
    assert len(mock.payloads) == 1


def test_oversize_synthesis_preserves_all_work_without_sending_a_partial_prompt(
    tmp_path,
):
    calls = []
    steps = [
        {"id": f"item{n}", "role": "access", "task": "Research."} for n in range(12)
    ]

    def provider(req):
        system = json.loads(req.content)["messages"][0]["content"]
        step = assignment(system)
        calls.append(step)
        if step == "planning":
            return completion(json.dumps({**SINGLE, "steps": steps}))
        assert "UTF-8 bytes of work" in system
        return completion(json.dumps({"text": "x" * 6000}))

    runs = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(provider))
    runs.configure(
        {
            "base_url": "https://test-new-api.hkchat.app/v1",
            "model": "test-model",
            "api_key": "offline-only-placeholder",
            "max_request_bytes": 65536,
        }
    )
    run_id = uuid4().hex
    runs.submit(run_id, QUESTION)
    state = terminal(runs, run_id)
    assert state["issue"]["code"] == "request_too_large"
    assert all(len(s["reply"]["text"]) == 6000 for s in state["stages"][1:-1])
    final = state["stages"][-1]
    assert final["kind"] == "synthesis" and len(final["read_reply_ids"]) == len(steps)
    assert final["receipt"]["request_attempts"] == 0
    assert not state["answer"] and runs.download(run_id) is None
    assert runs.submit(run_id, QUESTION) == (False, state)
    assert len(calls) == 13 and "synthesis" not in calls


@pytest.mark.parametrize("target", ["signs", "unknown"])
def test_invalid_peer_target_is_quarantined_without_losing_work(tmp_path, target):
    message = {"kind": "question", "target_step": target, "text": "What is missing?"}
    replies = iter(
        (
            json.dumps(SINGLE),
            json.dumps({"text": "Draft", "messages": [message]}),
            "@@FILE answer.md\nUsable draft.\n@@END",
        )
    )
    runs = LiveGenericRuns(
        tmp_path,
        transport=httpx.MockTransport(lambda _: completion(next(replies))),
    )
    run_id = uuid4().hex
    runs.submit(run_id, QUESTION)
    state = terminal(runs, run_id)
    assert state["status"] == "succeeded" and not state["messages"]
    assert [s["kind"] for s in state["stages"]] == ["planning", "work", "synthesis"]
    product = state["stages"][1]
    assert product["reply"]["text"] == "Draft"
    assert product["diagnostics"][0]["code"] == "message_rejected"
    assert "target_step" in product["diagnostics"][0]["message"]
    assert state["stages"][-1]["read_reply_ids"] == [product["reply"]["id"]]


def test_question_and_revision_coalesce_into_one_targeted_response(tmp_path):
    questions = [
        {
            "kind": "question",
            "target_step": "path",
            "text": "Where does the route start?",
        },
        {"kind": "revision", "target_step": "path", "text": "Add the entrance."},
    ]

    def provider(req):
        data = json.loads(req.content)
        system = data["messages"][0]["content"]
        step = assignment(system)
        if step == "planning":
            return completion(json.dumps({**PLAN, "steps": PLAN["steps"][:2]}))
        if step == "signs":
            return completion(json.dumps({**WORK[step], "messages": questions}))
        if step == "path":
            return completion(json.dumps(WORK[step]))
        if step.startswith("revision_"):
            assert all(q["text"] in system for q in questions)
            assert [s["step_id"] for s in previous(data)] == ["path", "signs"]
            return completion(REVISED)
        assert step == "synthesis"
        assert [s["text"] for s in previous(data)] == [WORK["signs"]["text"], REVISED]
        return completion("@@FILE answer.md\n" + REVISED + "\n@@END")

    runs = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(provider))
    run_id = uuid4().hex
    runs.submit(run_id, QUESTION)
    state = terminal(runs, run_id)
    assert state["status"] == "succeeded" and state["answer"] == REVISED
    assert [s["kind"] for s in state["stages"]].count("revision") == 1
    assert {m["kind"] for m in state["messages"]} == {
        "question",
        "revision",
        "response",
    }
    assert [m["text"] for m in state["messages"] if m["kind"] == "response"] == [
        REVISED
    ]


def test_provider_keys_are_not_task_or_skill_data(tmp_path):
    mock = TactileLibraryMock()
    runs = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(mock))
    unrelated = "sk-" + "x" * 32
    with pytest.raises(RunProblem, match="question_contains_credential"):
        runs.submit(uuid4().hex, QUESTION + "\n" + unrelated)
    with pytest.raises(RunProblem, match="skill_contains_credential"):
        runs.submit(
            uuid4().hex, QUESTION, skill={"format": "markdown", "content": unrelated}
        )
    assert not mock.payloads and not list(tmp_path.iterdir())


def test_document_override_cannot_start_workers(tmp_path):
    mock = TactileLibraryMock()
    runs = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(mock))
    run_id = uuid4().hex
    roles = [{"id": "guide", "name": "Guide", "responsibility": "Write directions."}]
    skill = {"format": "json", "content": json.dumps({"version": 1, "roles": roles})}
    runs.submit(run_id, QUESTION, skill=skill)
    state = terminal(runs, run_id)
    assert state["issue"]["code"] == "invalid_plan"
    assert state["plan"] is None and len(mock.payloads) == 1
    assert state["answer"] is None and not state["messages"]


def test_parallel_failure_keeps_in_flight_results_and_blocks_new_work(tmp_path):
    calls = []
    release = Event()
    steps = [
        {"id": s, "role": "access", "task": "Study."}
        for s in ("invalid", "slow", "uncertain", "next")
    ]

    def provider(req):
        step = assignment(json.loads(req.content)["messages"][0]["content"])
        calls.append(step)
        if step == "planning":
            return completion(json.dumps({**SINGLE, "steps": steps}))
        if step == "invalid":
            return completion("invalid product")
        assert release.wait(5)
        if step == "uncertain":
            raise httpx.ReadTimeout("Simulated lost acknowledgment", request=req)
        return completion('{"text":"Complete."}')

    runs = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(provider))
    run_id = uuid4().hex
    runs.submit(run_id, QUESTION)
    try:
        wait_for(
            lambda: runs.status(run_id),
            lambda s: len(s["stages"]) > 1 and s["stages"][1]["status"] == "failed",
        )
    finally:
        release.set()
    state = terminal(runs, run_id)
    assert (
        state["status"] == "blocked"
        and state["issue"]["code"] == "provider_outcome_unknown"
    )
    assert [s["status"] for s in state["stages"][1:]] == [
        "failed",
        "succeeded",
        "blocked",
        "skipped",
    ]
    assert state["stages"][2]["reply"]["text"] == "Complete."
    assert set(calls) == {"planning", "invalid", "slow", "uncertain"}
    assert not state["answer"] and runs.download(run_id) is None


def test_modified_preview_cannot_authorize_a_different_plan(tmp_path):
    mock = TactileLibraryMock()
    runs = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(mock))
    run_id = uuid4().hex
    runs.submit(run_id, QUESTION, preview=True)
    saved = wait_for(
        lambda: runs.status(run_id), lambda s: s["status"] == "awaiting_confirmation"
    )
    saved["plan"]["steps"][0]["task"] = "A different task."
    (tmp_path / run_id / "run.json").write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(RunProblem, match="plan_changed"):
        runs.confirm(run_id)
    assert runs.status(run_id)["status"] == "blocked" and len(mock.payloads) == 1


def test_stale_provider_revision_blocks_before_storage_or_dispatch(tmp_path):
    mock = TactileLibraryMock()
    runs = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(mock))
    old = runs.configuration()["revision"]
    runs.configure(
        {"base_url": HKCHAT_BASE_URL, "model": "changed", "api_key": "only-a-mock"}
    )
    with pytest.raises(RunProblem, match="provider_changed"):
        runs.submit(uuid4().hex, QUESTION, provider_revision=old)
    assert not mock.payloads and not list(tmp_path.iterdir())
