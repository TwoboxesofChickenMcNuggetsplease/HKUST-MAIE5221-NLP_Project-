"""Authenticated JSON control tests, including actual bounded loopback requests."""

import json
import os
import queue
import sqlite3
import subprocess
import threading
import time
from datetime import timedelta
from http.client import HTTPConnection

import pytest

from macp.storage.sqlite_store import StoreError
from macp.workspace import store as workspace_module
from macp.workspace.__main__ import _parser, _serve
from macp.workspace.models import StartWorkItem
from macp.workspace.service import (
    CSRF_HEADER_VALUE,
    APIError,
    WorkspaceHTTPServer,
    WorkspaceService,
    _WindowsTokenSecurity,
    read_member_tokens,
    write_member_tokens,
)
from macp.workspace.store import (
    _SCHEMA,
    _SCHEMA_HASH,
    _START_SCHEMA_HASH,
    WorkspaceStore,
)


@pytest.fixture
def service(tmp_path):
    with WorkspaceService(tmp_path / "host.sqlite3") as host:
        yield host


def token_for(service, index=0):
    return tuple(service.setup.tokens.values())[index]


def post_message(service, *, token=None, **updates):
    payload = {
        "thread_id": service.setup.thread.thread_id,
        "body": "A shared repair discussion.",
        "idempotency_key": "service-message",
    }
    payload.update(updates)
    return service.request(
        token or token_for(service), "POST", "/v1/messages", json.dumps(payload).encode()
    )["data"]


def api_action(service, path, payload, *, token=None):
    return service.request(
        token or token_for(service), "POST", path, json.dumps(payload).encode()
    )["data"]


def claim_item(service, *, claimant=0, **updates):
    message = post_message(service)
    item = api_action(service, "/v1/items", {
        "source_message_id": message["message_id"],
        "objective": "Repair the fixed inclusive sum fixture.",
        "idempotency_key": "public-submit",
    })
    request = {
        "work_item_id": item["work_item_id"],
        "expected_revision": item["revision"],
        "idempotency_key": "public-claim",
    }
    request.update(updates)
    claim = api_action(service, "/v1/claims", request, token=token_for(service, claimant))
    queued = service.request(
        token_for(service, claimant), "GET", f"/v1/item?work_item_id={item['work_item_id']}"
    )["data"]
    return queued, request, claim


def start_request(item):
    return {
        "work_item_id": item["work_item_id"],
        "expected_revision": item["revision"],
        "idempotency_key": "public-start",
    }


def test_authenticated_two_human_chat_has_no_run_and_replay_is_deduplicated(service):
    first = post_message(service)
    assert post_message(service) == first
    second = post_message(
        service, token=token_for(service, 1), idempotency_key="second-member-message"
    )
    assert first["sender_id"] != second["sender_id"]
    messages = service.request(
        token_for(service), "GET", f"/v1/messages?thread_id={service.setup.thread.thread_id}"
    )["data"]
    assert len(messages) == 2
    with sqlite3.connect(service.runtime.path) as reader:
        assert reader.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


def test_forged_sender_and_free_form_commands_never_grant_authority(service):
    with pytest.raises(APIError) as failure:
        post_message(service, sender_id=service.setup.members[1].user_id)
    assert failure.value.status == 400
    post_message(service, body="/approve; claim this; launch tools now")
    assert service.request(token_for(service), "GET", "/v1/items")["data"] == []


def test_invalid_token_read_denied_and_token_material_never_in_bootstrap(service):
    with pytest.raises(APIError) as failure:
        service.request("not-a-token", "GET", "/v1/bootstrap")
    assert failure.value.status == 401
    described = service.request(token_for(service), "GET", "/v1/bootstrap")
    rendered = json.dumps(described)
    assert "tokens" not in described["data"]
    for token in service.setup.tokens.values():
        assert token not in rendered


def test_request_keys_pagination_and_methods_are_bounded(service):
    for target in (
        "/v1/events?limit=101",
        "/v1/events?limit=0",
        "/v1/events?after=-1",
        "/v1/events?after=0&after=1",
        "/v1/items?token=secret",
    ):
        with pytest.raises(APIError) as failure:
            service.request(token_for(service), "GET", target)
        assert failure.value.status == 400
    with pytest.raises(APIError) as failure:
        service.request(token_for(service), "PUT", "/v1/items")
    assert failure.value.status == 405


def test_token_file_is_exclusive_and_outside_execution_workspace(service, tmp_path):
    execution = tmp_path / "workspaces"
    with pytest.raises(ValueError):
        write_member_tokens(service, execution / "tokens.json", execution_root=execution)
    token_file = tmp_path / "control" / "tokens.json"
    write_member_tokens(service, token_file, execution_root=execution)
    assert json.loads(token_file.read_text())["tokens"] == service.setup.tokens
    with pytest.raises(FileExistsError):
        write_member_tokens(service, token_file, execution_root=execution)


@pytest.mark.skipif(os.name != "nt", reason="Native Windows token ACL verification.")
def test_windows_tokens_have_protected_owner_system_acl_before_read(service, tmp_path):
    token_file = tmp_path / "control" / "protected.json"
    write_member_tokens(service, token_file, execution_root=tmp_path / "workspaces")
    script = """$tokenAcl = [System.IO.File]::GetAccessControl($env:MACP_TOKEN_ACL_TEST_PATH)
[pscustomobject]@{
  Protected = $tokenAcl.AreAccessRulesProtected
  Owner = $tokenAcl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value
  Entries = @($tokenAcl.Access | ForEach-Object {
    @{
      Sid = $_.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value
      Type = $_.AccessControlType.ToString()
      Inherited = $_.IsInherited
    }
  })
} | ConvertTo-Json -Depth 4
"""
    observed = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        env=dict(os.environ, MACP_TOKEN_ACL_TEST_PATH=str(token_file)),
        capture_output=True,
        check=False,
        text=True,
        timeout=15,
    )
    assert observed.returncode == 0, observed.stderr
    acl = json.loads(observed.stdout)
    assert acl["Protected"] is True
    assert acl["Owner"] == _WindowsTokenSecurity().user_sid
    assert {entry["Sid"] for entry in acl["Entries"]} == {acl["Owner"], "S-1-5-18"}
    assert all(entry["Type"] == "Allow" and not entry["Inherited"] for entry in acl["Entries"])
    assert read_member_tokens(token_file)["tokens"] == service.setup.tokens


@pytest.mark.skipif(os.name != "nt", reason="Native Windows fail-closed creation.")
def test_windows_acl_verification_failure_writes_no_token_bytes(service, tmp_path, monkeypatch):
    target = tmp_path / "control" / "failed.json"

    def unavailable(_self, _handle):
        raise PermissionError("Simulated token ACL verification failure.")

    monkeypatch.setattr(_WindowsTokenSecurity, "verify", unavailable)
    with pytest.raises(PermissionError):
        write_member_tokens(service, target, execution_root=tmp_path / "workspaces")
    assert target.exists()
    assert target.stat().st_size == 0
    assert target.read_bytes() == b""


@pytest.mark.skipif(os.name != "nt", reason="Native Windows insecure token-file denial.")
def test_windows_reader_refuses_inherited_acl_without_reading_tokens(tmp_path):
    target = tmp_path / "inherited.json"
    # Deliberately create a non-secret fixture through ordinary inherited ACLs.
    with target.open("x", encoding="utf-8") as handle:
        handle.write("{}")
    with pytest.raises(PermissionError):
        read_member_tokens(target)


def test_second_host_writer_is_refused(service):
    with pytest.raises(StoreError):
        WorkspaceService(service.runtime.path)


def test_current_membership_and_private_thread_are_checked_for_api_reads(service):
    owner, member = service.setup.members
    private = service.workspace.create_thread(owner, "Owner only", (owner.user_id,))
    post_message(
        service, thread_id=private.thread_id, body="PRIVATE", idempotency_key="private"
    )
    with pytest.raises(APIError) as failure:
        service.request(token_for(service, 1), "GET", f"/v1/messages?thread_id={private.thread_id}")
    assert failure.value.status == 403
    feed = service.request(token_for(service, 1), "GET", "/v1/events")
    assert "PRIVATE" not in json.dumps(feed)
    service.workspace.set_member_enabled(owner, member.user_id, False)
    with pytest.raises(APIError) as failure:
        service.request(token_for(service, 1), "GET", "/v1/bootstrap")
    assert failure.value.status == 401


def test_typed_submit_claim_replay_and_cancel_affect_the_same_runtime(service):
    token = token_for(service)
    message = post_message(service)

    def action(path, payload, actor=token):
        return service.request(actor, "POST", path, json.dumps(payload).encode())["data"]

    item = action("/v1/items", {
        "source_message_id": message["message_id"],
        "objective": "Repair the fixed inclusive sum fixture.",
        "idempotency_key": "submit-one",
    })
    claim_request = {
        "work_item_id": item["work_item_id"],
        "expected_revision": item["revision"],
        "idempotency_key": "claim-one",
    }
    claim = action("/v1/claims", claim_request)
    assert claim == action("/v1/claims", claim_request)
    assert claim["command"]["state"] in ("applied", "reconciled")
    with pytest.raises(APIError) as failure:
        action("/v1/claims", claim_request, actor=token_for(service, 1))
    assert failure.value.status == 409
    with pytest.raises(APIError) as failure:
        action("/v1/claims", dict(claim_request, deadline_seconds=120))
    assert failure.value.status == 409
    current = service.request(
        token, "GET", f"/v1/item?work_item_id={item['work_item_id']}"
    )["data"]
    cancelled = action("/v1/cancel", {
        "work_item_id": item["work_item_id"],
        "expected_revision": current["revision"],
        "idempotency_key": "cancel-one",
    })
    assert cancelled["cancel_requested"] is True
    assert cancelled["delivery_state"] == "closed"
    assert cancelled["cleanup_status"] == "acknowledged"
    assert service.bridge.ready(item["work_item_id"]) is False
    with sqlite3.connect(service.runtime.path) as reader:
        assert reader.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1


def test_public_start_is_explicit_persisted_and_replayed_without_another_model(service, monkeypatch):
    queued, _request, claim = claim_item(service)
    assert queued["execution_outcome"] == "queued"
    assert queued["waiting_reason"] == "explicit_start_required"
    assert service.bridge.controller.max_observed_model_concurrency == 0
    dispatch = service.bridge.dispatch_fake
    calls = []

    def counted(work_item_id):
        calls.append(work_item_id)
        persisted = service.workspace.start_for_item(work_item_id)
        assert persisted.state == "dispatched"
        assert service.workspace.work_item(work_item_id).waiting_reason == "dispatch_pending"
        return dispatch(work_item_id)

    monkeypatch.setattr(service.bridge, "dispatch_fake", counted)
    payload = start_request(queued)
    started = api_action(service, "/v1/start", payload)
    assert started["command"]["state"] == "applied"
    assert started["command"]["model_requests"] == 1
    assert started["command"]["decision_kind"] == "ask_human"
    assert started["item"]["execution_outcome"] == "waiting_for_human"
    assert started["item"]["delivery_state"] == "in_progress"
    assert service.runtime.get_task(claim["binding"]["task_id"]).state == "waiting_for_human"
    before = service.request(token_for(service), "GET", "/v1/events")
    assert api_action(service, "/v1/start", payload) == started
    assert service.request(token_for(service), "GET", "/v1/events") == before
    assert calls == [queued["work_item_id"]]
    assert service.bridge.controller.max_observed_model_concurrency == 1
    assert not any(
        item.kind == "execute" for item in service.runtime.list_outbox(claim["binding"]["run_id"])
    )
    with pytest.raises(APIError) as failure:
        api_action(service, "/v1/start", dict(payload, idempotency_key="different-start"))
    assert failure.value.status == 409
    assert calls == [queued["work_item_id"]]


def test_only_the_claimant_can_start_not_the_workspace_owner(service):
    queued, _request, _claim = claim_item(service, claimant=1)
    assert service.setup.members[0].role == "owner"
    payload = start_request(queued)
    with pytest.raises(APIError) as failure:
        api_action(service, "/v1/start", payload)
    assert failure.value.status == 403
    assert service.workspace.start_for_item(queued["work_item_id"]) is None
    started = api_action(service, "/v1/start", payload, token=token_for(service, 1))
    assert started["command"]["actor_id"] == service.setup.members[1].user_id
    assert started["command"]["model_requests"] == 1


@pytest.mark.parametrize("field", ["response", "responses", "transcript", "actor_id"])
def test_public_start_rejects_client_authored_model_input_and_identity(service, field):
    queued, _request, _claim = claim_item(service)
    payload = dict(start_request(queued), **{field: "untrusted"})
    with pytest.raises(APIError) as failure:
        api_action(service, "/v1/start", payload)
    assert failure.value.status == 400
    assert service.workspace.start_for_item(queued["work_item_id"]) is None
    assert service.bridge.controller.max_observed_model_concurrency == 0


def test_public_start_requires_current_revision_and_live_claim(service, monkeypatch):
    queued, _request, claim = claim_item(service)
    payload = start_request(queued)
    with pytest.raises(APIError) as failure:
        api_action(service, "/v1/start", dict(payload, expected_revision=1))
    assert failure.value.status == 409
    command = service.workspace.command(claim["command"]["command_id"])
    monkeypatch.setattr(workspace_module, "utc_now", lambda: command.deadline_at + timedelta(seconds=1))
    with pytest.raises(APIError) as failure:
        api_action(service, "/v1/start", payload)
    assert failure.value.status == 403
    assert service.workspace.start_for_item(queued["work_item_id"]) is None
    assert service.bridge.controller.max_observed_model_concurrency == 0


@pytest.mark.parametrize("terminal_reason", ["deadline", "cancel"])
def test_existing_claim_receipt_replays_after_authority_ends_without_dispatch(
    service, monkeypatch, terminal_reason
):
    queued, request, claim = claim_item(service)
    if terminal_reason == "deadline":
        command = service.workspace.command(claim["command"]["command_id"])
        monkeypatch.setattr(
            workspace_module, "utc_now", lambda: command.deadline_at + timedelta(seconds=1)
        )
    else:
        api_action(service, "/v1/cancel", dict(start_request(queued), idempotency_key="cancel"))

    def forbidden(*_args, **_kwargs):
        pytest.fail("An existing claim receipt cannot re-admit or dispatch work.")

    monkeypatch.setattr(service.bridge, "reconcile", forbidden)
    monkeypatch.setattr(service.bridge, "dispatch_fake", forbidden)
    before = service.request(token_for(service), "GET", "/v1/events")
    replay = api_action(service, "/v1/claims", request)
    assert replay["binding"] == claim["binding"]
    assert replay["command"]["command_id"] == claim["command"]["command_id"]
    assert service.request(token_for(service), "GET", "/v1/events") == before
    assert service.bridge.controller.max_observed_model_concurrency == 0


def test_uncertain_dispatch_is_recorded_and_cannot_be_retried(service, monkeypatch):
    queued, _request, _claim = claim_item(service)
    payload = start_request(queued)
    calls = []

    def uncertain(work_item_id):
        calls.append(work_item_id)
        raise RuntimeError("Untrusted sensitive provider detail must not reach the API.")

    monkeypatch.setattr(service.bridge, "dispatch_fake", uncertain)
    with pytest.raises(APIError) as failure:
        api_action(service, "/v1/start", payload)
    assert failure.value.status == 503
    assert failure.value.code == "dispatch_outcome_unknown"
    before = service.request(token_for(service), "GET", "/v1/events")
    replay = api_action(service, "/v1/start", payload)
    assert replay["command"]["state"] == "uncertain"
    assert replay["command"]["model_requests"] is None
    assert replay["item"]["waiting_reason"] == "dispatch_outcome_unknown"
    assert service.request(token_for(service), "GET", "/v1/events") == before
    with pytest.raises(APIError) as failure:
        api_action(service, "/v1/start", dict(payload, idempotency_key="another-start"))
    assert failure.value.status == 409
    assert calls == [queued["work_item_id"]]


def test_restarting_an_unobserved_start_marks_uncertain_without_dispatch(tmp_path, monkeypatch):
    database = tmp_path / "interrupted.sqlite3"
    with WorkspaceService(database) as original:
        queued, _request, _claim = claim_item(original)
        token = token_for(original)
        payload = start_request(queued)
        command, first = original.workspace.begin_start(
            original.setup.members[0], StartWorkItem.model_validate(payload)
        )
        assert first is True
        assert command.state == "dispatched"

        def forbidden(*_args):
            pytest.fail("Restart recovery must never repeat a dispatched model request.")

        monkeypatch.setattr(type(original.bridge), "dispatch_fake", forbidden)
    with WorkspaceService(database) as reopened:
        assert reopened.workspace.start_command(command.command_id).state == "uncertain"
        replay = api_action(reopened, "/v1/start", payload, token=token)
        assert replay["command"]["command_id"] == command.command_id
        assert replay["command"]["state"] == "uncertain"
        assert replay["item"]["stage"] == "blocked"
        assert replay["item"]["waiting_reason"] == "dispatch_outcome_unknown"
        assert reopened.bridge.controller.max_observed_model_concurrency == 0


def test_restarting_a_claim_preserves_explicit_start_required_without_model(tmp_path, monkeypatch):
    database = tmp_path / "claimed-restart.sqlite3"
    with WorkspaceService(database) as original:
        queued, request, claim = claim_item(original)
        token = token_for(original)
        assert queued["execution_outcome"] == "queued"
        assert queued["waiting_reason"] == "explicit_start_required"

        def forbidden(*_args):
            pytest.fail("Reopening a claim must not implicitly start its model request.")

        monkeypatch.setattr(type(original.bridge), "dispatch_fake", forbidden)
    with WorkspaceService(database) as reopened:
        current = reopened.request(
            token, "GET", f"/v1/item?work_item_id={queued['work_item_id']}"
        )["data"]
        assert current["execution_outcome"] == "queued"
        assert current["waiting_reason"] == "explicit_start_required"
        assert reopened.workspace.start_for_item(queued["work_item_id"]) is None
        assert api_action(reopened, "/v1/claims", request, token=token)["binding"] == claim["binding"]
        assert reopened.bridge.controller.max_observed_model_concurrency == 0


def test_collaboration_v1_upgrade_preserves_its_schema_hash_and_existing_records(service, tmp_path):
    database = tmp_path / "legacy-collaboration.sqlite3"
    workspace = service.setup.workspace
    with sqlite3.connect(database) as legacy:
        for statement in _SCHEMA:
            legacy.execute(statement)
        legacy.execute("INSERT INTO collab_schema_migrations VALUES (1,?)", (_SCHEMA_HASH,))
        legacy.execute(
            "INSERT INTO collab_workspaces VALUES (?,?)",
            (workspace.workspace_id, workspace.model_dump_json()),
        )
        original = tuple(legacy.execute("SELECT name,sql FROM sqlite_master ORDER BY name"))
    with WorkspaceStore(database):
        pass
    with sqlite3.connect(database) as upgraded:
        assert tuple(upgraded.execute("SELECT * FROM collab_schema_migrations ORDER BY version")) == (
            (1, _SCHEMA_HASH), (2, _START_SCHEMA_HASH),
        )
        assert upgraded.execute("SELECT data FROM collab_workspaces").fetchone()[0] == (
            workspace.model_dump_json()
        )
        for name, definition in original:
            assert upgraded.execute("SELECT sql FROM sqlite_master WHERE name=?", (name,)).fetchone() == (
                definition,
            )


@pytest.mark.parametrize("collision", [
    "same", "wal", "shm", "lock", "token-parent", "database-parent",
    "database-in-execution", "token-in-execution", "token-directory",
    "database-directory", "existing-token", "non-directory-parent",
])
def test_cli_path_collisions_are_rejected_before_credentials_are_provisioned(
    tmp_path, monkeypatch, collision
):
    database = tmp_path / "host.sqlite3"
    tokens = tmp_path / "control" / "tokens.json"
    execution = tmp_path / "workspaces"
    if collision in {"same", "wal", "shm", "lock"}:
        suffix = {"same": "", "wal": "-wal", "shm": "-shm", "lock": ".writer.lock"}[collision]
        tokens = database.with_name(database.name + suffix)
    elif collision == "token-parent":
        tokens, database = tmp_path / "control", tmp_path / "control" / "host.sqlite3"
    elif collision == "database-parent":
        tokens = database / "tokens.json"
    elif collision == "database-in-execution":
        database = execution / "host.sqlite3"
    elif collision == "token-in-execution":
        tokens = execution / "tokens.json"
    elif collision == "token-directory":
        tokens.mkdir(parents=True)
    elif collision == "database-directory":
        database.mkdir()
    elif collision == "existing-token":
        tokens.parent.mkdir()
        tokens.write_text("{}", encoding="utf-8")
    elif collision == "non-directory-parent":
        tokens.parent.write_text("not a directory", encoding="utf-8")

    def forbidden(*_args):
        pytest.fail("Predictable path errors must be checked before opening the database.")

    monkeypatch.setattr("macp.workspace.service.WorkspaceService", forbidden)
    arguments = _parser().parse_args([
        "serve", "--database", str(database), "--token-file", str(tokens),
        "--execution-root", str(execution), "--port", "0",
    ])
    with pytest.raises(ValueError):
        _serve(arguments)
    assert not database.is_file()


def test_existing_host_reuses_identity_without_returning_tokens(tmp_path):
    database = tmp_path / "restart.sqlite3"
    token_file = tmp_path / "control" / "tokens.json"
    execution_root = tmp_path / "workspaces"
    with WorkspaceService(database) as original:
        setup = original.setup
        token = token_for(original)
        write_member_tokens(original, token_file, execution_root=execution_root)
    with WorkspaceService(database) as reopened:
        assert reopened.setup.tokens == {}
        assert reopened.setup.workspace == setup.workspace
        assert reopened.request(token, "GET", "/v1/bootstrap")["data"]["workspace"] == (
            setup.workspace.model_dump(mode="json")
        )
        write_member_tokens(reopened, token_file, execution_root=execution_root)
        with WorkspaceService(tmp_path / "unrelated.sqlite3") as unrelated:
            wrong_file = tmp_path / "control" / "wrong.json"
            write_member_tokens(unrelated, wrong_file, execution_root=execution_root)
        with pytest.raises(ValueError):
            write_member_tokens(reopened, wrong_file, execution_root=execution_root)


@pytest.fixture
def http_host(tmp_path):
    ready = queue.Queue()

    def run():
        try:
            with (
                WorkspaceService(tmp_path / "http.sqlite3") as service,
                WorkspaceHTTPServer(("127.0.0.1", 0), service) as server,
            ):
                ready.put((server, token_for(service), service.setup.thread.thread_id))
                server.serve_forever(poll_interval=0.02)
        except BaseException as exc:  # noqa: BLE001 - return thread setup failures to pytest.
            ready.put(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    result = ready.get(timeout=10)
    if isinstance(result, BaseException):
        raise result
    server, token, thread_id = result
    try:
        yield server, token, thread_id
    finally:
        server.shutdown()
        thread.join(timeout=10)
        assert not thread.is_alive()


def http_request(http_host, method="GET", path="/v1/bootstrap", payload=None, **headers):
    server, token, _thread_id = http_host
    request_headers = {"Authorization": f"Bearer {token}"}
    request_headers.update(headers)
    body = None if payload is None else json.dumps(payload).encode()
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        connection.request(method, path, body, request_headers)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), json.loads(response.read())
    finally:
        connection.close()


def http_action(http_host, path, payload):
    status, _headers, body = http_request(
        http_host, "POST", path, payload,
        **{"Content-Type": "application/json", "X-MACP-CSRF": CSRF_HEADER_VALUE},
    )
    assert status == 200, body
    return body["data"]


def http_claim(http_host, *, deadline_seconds=600):
    message = http_action(http_host, "/v1/messages", {
        "thread_id": http_host[2], "body": "Public HTTP repair discussion.",
        "idempotency_key": "http-discussion",
    })
    item = http_action(http_host, "/v1/items", {
        "source_message_id": message["message_id"], "objective": "Repair the fixed fixture.",
        "idempotency_key": "http-submit",
    })
    http_action(http_host, "/v1/claims", {
        "work_item_id": item["work_item_id"], "expected_revision": item["revision"],
        "idempotency_key": "http-claim", "deadline_seconds": deadline_seconds,
    })
    return http_request(http_host, path=f"/v1/item?work_item_id={item['work_item_id']}")[2]["data"]


def test_actual_http_explicit_start_and_replay_use_one_fake_request(http_host):
    queued = http_claim(http_host)
    assert queued["execution_outcome"] == "queued"
    assert queued["waiting_reason"] == "explicit_start_required"
    payload = start_request(queued)
    started = http_action(http_host, "/v1/start", payload)
    assert started["command"]["model_requests"] == 1
    assert started["command"]["decision_kind"] == "ask_human"
    assert started["item"]["execution_outcome"] == "waiting_for_human"
    assert started["item"]["delivery_state"] == "in_progress"
    events = http_request(http_host, path="/v1/events")[2]
    assert http_action(http_host, "/v1/start", payload) == started
    assert http_request(http_host, path="/v1/events")[2] == events


def test_idle_http_host_expires_unstarted_work_without_a_request_or_model(http_host, monkeypatch):
    server, _token, _thread_id = http_host

    def forbidden(*_args):
        pytest.fail("The deadline sweep must not dispatch a provider or tool.")

    monkeypatch.setattr(server.service.bridge, "dispatch_fake", forbidden)
    queued = http_claim(http_host, deadline_seconds=1)
    # Observe through a read-only connection, not an HTTP request that could
    # accidentally trigger maintenance. The owner event loop must do this alone.
    timeout = time.monotonic() + 5
    with sqlite3.connect(server.service.runtime.path) as reader:
        while True:
            current = json.loads(reader.execute(
                "SELECT data FROM collab_work_items WHERE id=?", (queued["work_item_id"],)
            ).fetchone()[0])
            if current["execution_outcome"] == "failed" or time.monotonic() >= timeout:
                break
            threading.Event().wait(0.02)
    assert current["execution_outcome"] == "failed"
    assert current["waiting_reason"] == "run_deadline_expired"
    assert current["delivery_state"] == "in_progress"
    assert server.service.bridge.controller.max_observed_model_concurrency == 0
    assert http_request(http_host, path=f"/v1/item?work_item_id={queued['work_item_id']}")[2]["data"] == (
        current
    )


def test_actual_http_read_security_headers_and_no_cors(http_host):
    status, headers, body = http_request(http_host)
    assert status == 200
    assert body["api_version"] == "workspace-api/1"
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert "Access-Control-Allow-Origin" not in headers


@pytest.mark.parametrize("headers", [
    {"Host": "attacker.example"},
    {"Origin": "https://attacker.example"},
    {"Origin": "null"},
    {"Sec-Fetch-Site": "cross-site"},
])
def test_actual_http_rejects_foreign_host_and_origin(http_host, headers):
    assert http_request(http_host, **headers)[0] == 403


def test_actual_http_requires_csrf_header_and_preserves_untrusted_text(http_host):
    server, _token, thread_id = http_host
    payload = {
        "thread_id": thread_id,
        "body": "<script>alert('never execute')</script> /approve",
        "idempotency_key": "inert-text",
    }
    headers = {"Content-Type": "application/json", "Origin": server.origin}
    assert http_request(http_host, "POST", "/v1/messages", payload, **headers)[0] == 403
    headers["X-MACP-CSRF"] = CSRF_HEADER_VALUE
    status, response_headers, body = http_request(
        http_host, "POST", "/v1/messages", payload, **headers
    )
    assert status == 200
    assert body["data"]["body"] == payload["body"]
    assert response_headers["Content-Type"].startswith("application/json")
    assert http_request(http_host, path="/v1/items")[2]["data"] == []


def test_network_binding_is_loopback_only(service):
    with pytest.raises(ValueError):
        WorkspaceHTTPServer(("0.0.0.0", 0), service)
