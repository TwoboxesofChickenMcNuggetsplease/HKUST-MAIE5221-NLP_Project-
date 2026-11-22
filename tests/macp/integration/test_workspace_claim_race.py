"""RFT-04 evidence: authenticated concurrent HTTP claims admit one v1 Run."""

import json
import queue
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection

import pytest

from macp.adapters.fake import FakeProvider
from macp.tools.broker import ToolBroker
from macp.workspace.service import (
    CSRF_HEADER_VALUE,
    WorkspaceHTTPServer,
    WorkspaceService,
)


@pytest.fixture
def claim_race_host(tmp_path, monkeypatch):
    """Keep every mutable host/store operation on its one server thread."""
    database = tmp_path / "claim-race.sqlite3"
    ready = queue.Queue()
    failures = []
    requests = {"model": 0, "tool": 0}

    def unexpected_model(*_args, **_kwargs):
        requests["model"] += 1
        raise AssertionError("Claim admission must not invoke a model.")

    def unexpected_tool(*_args, **_kwargs):
        requests["tool"] += 1
        raise AssertionError("Claim admission must not dispatch a tool.")

    monkeypatch.setattr(FakeProvider, "single_generate", unexpected_model)
    monkeypatch.setattr(ToolBroker, "dispatch", unexpected_tool)

    def run():
        try:
            with (
                WorkspaceService(database) as service,
                WorkspaceHTTPServer(("127.0.0.1", 0), service) as server,
            ):
                clients = tuple(
                    (member.user_id, service.setup.tokens[member.user_id])
                    for member in service.setup.members
                )
                ready.put((server, clients, service.setup.thread.thread_id))
                server.serve_forever(poll_interval=0.02)
        except BaseException as exc:  # noqa: BLE001 - surface server-thread failures.
            failures.append(exc)
            ready.put(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    result = ready.get(timeout=10)
    if isinstance(result, BaseException):
        raise result
    server, clients, thread_id = result
    try:
        yield server, clients, thread_id, database, requests
    finally:
        server.shutdown()
        thread.join(timeout=10)
        assert not thread.is_alive()
        assert not failures


def request(server, token, method, path, payload=None):
    """Each invocation is an independent, authenticated network client."""
    headers = {"Authorization": f"Bearer {token}"}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode()
        headers.update({
            "Content-Type": "application/json",
            "Origin": server.origin,
            "X-MACP-CSRF": CSRF_HEADER_VALUE,
        })
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


@pytest.mark.parametrize("reverse_clients", [False, True])
def test_two_authenticated_http_claims_admit_exactly_one_run(
    claim_race_host, reverse_clients
):
    server, clients, thread_id, database, requests = claim_race_host
    assert len(clients) == 2
    assert len({identity for identity, _token in clients}) == 2
    assert len({token for _identity, token in clients}) == 2
    status, response = request(server, clients[0][1], "POST", "/v1/messages", {
        "thread_id": thread_id,
        "body": "Discuss the fixed repair fixture before claiming it.",
        "idempotency_key": "race-source",
    })
    assert status == 200
    status, response = request(server, clients[0][1], "POST", "/v1/items", {
        "source_message_id": response["data"]["message_id"],
        "objective": "Repair the fixed inclusive-sum fixture.",
        "idempotency_key": "race-item",
    })
    assert status == 200
    item = response["data"]
    assert item["owner_id"] is None
    claim = {
        "work_item_id": item["work_item_id"],
        "expected_revision": item["revision"],
        "idempotency_key": "race-claim",
    }
    barrier = threading.Barrier(2, timeout=5)

    def compete(client):
        identity, token = client
        barrier.wait()
        status, response = request(server, token, "POST", "/v1/claims", claim)
        return identity, token, status, response

    order = tuple(reversed(clients)) if reverse_clients else clients
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(compete, order))

    assert sorted(result[2] for result in results) == [200, 409]
    winner = next(result for result in results if result[2] == 200)
    loser = next(result for result in results if result[2] == 409)
    assert loser[3]["error"] == "revision_or_idempotency_conflict"
    winning_claim = winner[3]["data"]
    command, binding = winning_claim["command"], winning_claim["binding"]
    assert command["actor_id"] == winner[0]
    assert command["actor_id"] != loser[0]
    assert command["state"] in {"applied", "reconciled"}
    assert binding["command_id"] == command["command_id"]
    assert binding["work_item_id"] == item["work_item_id"]

    # A retry cannot extend the deadline, replenish the budget, or create a Run.
    status, replay = request(server, winner[1], "POST", "/v1/claims", claim)
    assert status == 200
    assert replay["data"] == winning_claim
    for _identity, token in clients:
        status, board = request(
            server, token, "GET", f"/v1/item?work_item_id={item['work_item_id']}"
        )
        assert status == 200
        assert board["data"]["owner_id"] == winner[0]
        assert board["data"]["claim_revision"] == 1
        assert board["data"]["execution_outcome"] == "queued"
        assert board["data"]["waiting_reason"] == "explicit_start_required"

    # Read-only inspection is evidence, not an alternate execution/write path.
    with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as reader:
        reader.execute("BEGIN")
        for table in (
            "runs", "intake", "collab_assignments", "collab_commands", "collab_bindings"
        ):
            assert reader.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 1
        assert reader.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 2
        assert reader.execute(
            "SELECT run_id, owner_id, root_task_id FROM runs"
        ).fetchone() == (binding["run_id"], winner[0], binding["root_task_id"])
        assert reader.execute(
            "SELECT owner_id, client_request_id, run_id FROM intake"
        ).fetchone() == (winner[0], command["intake_key"], binding["run_id"])
        assert set(reader.execute(
            "SELECT task_id, parent_task_id, run_id FROM tasks"
        ).fetchall()) == {
            (binding["root_task_id"], None, binding["run_id"]),
            (binding["task_id"], binding["root_task_id"], binding["run_id"]),
        }
        assignment = json.loads(
            reader.execute("SELECT data FROM collab_assignments").fetchone()[0]
        )
        assert assignment["owner_id"] == winner[0]
        assert assignment["work_item_id"] == item["work_item_id"]
        assert reader.execute("SELECT run_id FROM collab_bindings").fetchone()[0] == (
            binding["run_id"]
        )
        for table in ("turns", "usage", "operations"):
            assert reader.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        allocation, = reader.execute("SELECT data FROM reservations").fetchall()
        allocation = json.loads(allocation[0])
        assert allocation["kind"] == "child_allocation"
        assert allocation["reserved_maximum"] == command["budget"]

    assert requests == {"model": 0, "tool": 0}
    assert server.service.bridge.controller.max_observed_model_concurrency == 0
