"""Offline coverage for the independent classroom entry point."""

from __future__ import annotations

import hashlib
import json
from http.client import HTTPConnection
from threading import Event, Thread
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest
from live_generic_browser_fixture import (
    FILE,
    GUIDE,
    QUESTION,
    REPLIES,
    TactileLibraryMock,
    completion,
)

from macp.workspace.live_generic import ROLE_ORDER, LiveGenericRuns, RunProblem
from macp.workspace.midtest_b_adapter import COURSE_BASE_URL
from macp.workspace.midtest_live import _windows_key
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


def test_tactile_library_end_to_end(tmp_path):
    # CRLF, trailing whitespace, Unicode, and tabs all survive the local API and provider request.
    original = (
        "  " + QUESTION.replace("\n", "\r\n") + "\r\n\tCall the entrance ‘Café wing’. "
    )
    mock = TactileLibraryMock(original)
    producer_started, release_producer = Event(), Event()

    def provider(req):
        if len(mock.payloads) == 1:
            producer_started.set()
            assert release_producer.wait(6)
        return mock(req)

    runs = LiveGenericRuns(tmp_path, transport=httpx.MockTransport(provider))
    run_id = uuid4().hex
    route = f"/api/runs/{run_id}"
    body = {"run_id": run_id, "question": original}
    with LiveGenericServer(runs, port=0) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            status, headers, page = request(server, "GET", "/")
            assert (
                status == 200
                and b"/app.js" in page
                and "default-src 'none'" in headers["Content-Security-Policy"]
            )
            assert (
                request(
                    server, "POST", "/api/runs", body, origin="http://example.invalid"
                )[0]
                == 403
            )
            assert request(server, "POST", "/api/runs", body, origin=False)[0] == 403
            assert request(server, "GET", "/", Host="example.invalid")[0] == 403
            assert not (tmp_path / run_id).exists()

            assert request(server, "POST", "/api/runs", body)[0] == 202
            assert producer_started.wait(6)
            assert request(server, "GET", route + "/download")[0] == 404
            _, _, data = request(server, "GET", route)
            in_progress = json.loads(data)
            assert (
                in_progress["status"] == "running" and in_progress["artifact"] is None
            )
            assert [s["status"] for s in in_progress["stages"]] == [
                "succeeded",
                "running",
                "pending",
                "pending",
            ]
            assert (
                request(server, "POST", "/api/runs", body)[0] == 200
            )  # same run, never a resubmission
            assert (
                request(server, "POST", "/api/runs", {**body, "question": "changed"})[0]
                == 409
            )
            assert (
                request(server, "POST", "/api/runs", {**body, "run_id": uuid4().hex})[0]
                == 409
            )

            release_producer.set()
            snapshot = terminal(runs, run_id)
            assert snapshot["status"] == "succeeded" and snapshot["mode"] == "offline"
            assert len(mock.payloads) == 4
            stages = snapshot["stages"]
            assert [stage["role"] for stage in stages] == list(ROLE_ORDER)
            assert all(stage["status"] == "succeeded" for stage in stages)
            assert [stage["reply"]["text"] for stage in stages] == list(REPLIES)
            reply_ids = [stage["reply"]["id"] for stage in stages]
            folder = tmp_path / run_id
            assert (folder / "question.txt").read_bytes() == original.encode("utf-8")
            assert [p.name for p in (folder / "artifact").iterdir()] == [FILE]
            events = read_events(folder)
            assignments = [
                entry for entry in events if entry["event"] == "role_assigned"
            ]
            assert len(assignments) == 4
            for index, stage in enumerate(stages):
                assert stage["read_reply_ids"] == reply_ids[:index]
                assert assignments[index]["context"] == [
                    {"role": item["role"], "reply_id": item["reply"]["id"]}
                    for item in stages[:index]
                ]
                assert stage["receipt"]["transport"] == "httpx_mock"
                assert stage["receipt"]["request_attempts"] == 1
                assert stage["receipt"]["history_count"] == index
                assert stage["receipt"]["http_status"] == 200
                assert (
                    stage["receipt"]["question_sha256"] == snapshot["question_sha256"]
                )
                if index:
                    sent = json.loads(
                        mock.payloads[index]["messages"][1]["content"].partition("\n")[
                            2
                        ]
                    )
                    assert [
                        x["reply_id"] for x in sent["authorized_group_history"]
                    ] == reply_ids[:index]
            assert len({s["receipt"]["request_id"] for s in stages}) == 4
            assert [
                e["role"] for e in events if e["event"] == "candidate_exported"
            ] == ["integrator"]

            assert snapshot["artifact"]["source_reply_id"] == reply_ids[-1]
            assert snapshot["artifact"]["filename"] == FILE
            assert snapshot["artifact"]["download_url"] == route + "/download"
            status, headers, content = request(server, "GET", route + "/download")
            assert status == 200 and content == GUIDE.encode("utf-8")
            assert headers["Content-Type"] == "application/octet-stream"
            assert headers["Content-Disposition"] == f'attachment; filename="{FILE}"'
            assert headers["X-Content-Type-Options"] == "nosniff"
            assert hashlib.sha256(content).hexdigest() == snapshot["artifact"]["sha256"]
            assert request(server, "GET", route + "/artifact/" + FILE)[0] == 404
            assert request(server, "GET", route + "/producer-reply.txt")[0] == 404
        finally:
            release_producer.set()
            server.shutdown()
            thread.join(timeout=6)


@pytest.mark.parametrize(
    "fault, code, outcome, request_sent, http_status",
    [
        ("connect", "provider_connect_error", "connect_not_sent", False, None),
        ("auth", "provider_auth_error", "http_response", True, 401),
        ("read", "hkgai_outcome_unknown", "send_unknown", None, None),
    ],
)
def test_transport_block_retains_completed_stages_without_retry(
    tmp_path, fault, code, outcome, request_sent, http_status
):
    calls = []

    def provider(req):
        calls.append(req)
        if len(calls) == 1:
            return completion(REPLIES[0])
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
    first, second, *rest = state["stages"]
    assert first["reply"]["text"] == REPLIES[0] and first["status"] == "succeeded"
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
    assert len(calls) == 2 and not (tmp_path / run_id / "artifact").exists()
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
def test_malformed_integrator_artifact_is_not_a_success(tmp_path, bad):
    replies = iter((*REPLIES[:3], bad))
    runs = LiveGenericRuns(
        tmp_path, transport=httpx.MockTransport(lambda _: completion(next(replies)))
    )
    run_id = uuid4().hex
    runs.submit(run_id, QUESTION)
    state = terminal(runs, run_id)
    assert state["status"] == "failed" and state["issue"]["code"] == "invalid_artifact"
    assert (
        state["stages"][-1]["status"] == "failed"
        and state["stages"][-1]["reply"]["text"] == bad
    )
    assert state["artifact"] is None and runs.download(run_id) is None
    assert (tmp_path / run_id / "integrator-reply.txt").read_bytes().decode(
        "utf-8"
    ) == bad


def test_course_http_wiring_and_secret_guard_without_network(tmp_path, monkeypatch):
    key = "synthetic-unshared-test-token"
    monkeypatch.setenv("HKGAI_API_KEY", key)
    monkeypatch.setenv("HKGAI_BASE_URL", "https://irrelevant.invalid")
    calls = []

    async def provider(_self, req):
        calls.append(req)
        assert str(req.url) == COURSE_BASE_URL + "/chat/completions"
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
    monkeypatch.delenv("HKGAI_API_KEY", raising=False)
    monkeypatch.setattr(f"{_windows_key.__module__}._windows_key", lambda: None)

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

    def provider(_):
        return completion(REPLIES[0])

    transport = httpx.MockTransport(provider)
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
