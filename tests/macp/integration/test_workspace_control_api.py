"""Week 3 member-facing controls. No live provider or real Docker is implied."""

import json

import pytest

from macp.workspace import __main__ as cli
from macp.workspace import service as service_module
from macp.workspace.service import APIError, WorkspaceService
from macp.workspace.store import WorkspaceAuthorizationError
from tests.macp.integration import test_workspace_service as api

loopback = api.http_host


def view(host, token, item_id, kind="status"):
    return host.request(token, "GET", f"/v1/{kind}?work_item_id={item_id}")["data"]


def test_export_counts_recorded_attempt_after_interrupted_command(tmp_path, monkeypatch):
    class Interrupted(Exception):
        pass

    def stop_before_command_receipt(*args, **kwargs):
        raise Interrupted

    database = tmp_path / "interrupted.sqlite"
    with WorkspaceService(database) as host:
        item, _, _ = api.claim_item(host)
        owner, peer = api.token_for(host), api.token_for(host, 1)
        item_id = item["work_item_id"]
        with monkeypatch.context() as hook:
            hook.setattr(host.workspace, "finish_start", stop_before_command_receipt)
            with pytest.raises(Interrupted):
                api.api_action(host, "/v1/start", api.start_request(item))
    with WorkspaceService(database) as reopened:
        assert reopened.workspace.start_for_item(item_id).state == "uncertain"
        report = view(reopened, owner, item_id, "export")
        assert report["metrics"]["observed_model_requests"] == 1
        assert report["metrics"]["reported_model_requests"] is None
        assert view(reopened, peer, item_id, "export")["metrics"] is None


def test_authorized_thread_inputs_are_versioned_and_reports_exclude_content(tmp_path):
    database = tmp_path / "public.sqlite"
    with WorkspaceService(database) as host:
        item, _, claim = api.claim_item(host)
        alice, bob = host.setup.members
        owner, peer = api.token_for(host), api.token_for(host, 1)
        item_id = item["work_item_id"]
        before = view(host, owner, item_id)
        assert before["root_state"] == "active" and before["delivery_target"] is None
        payload = {
            "work_item_id": item_id,
            "expected_revision": item["revision"],
            "idempotency_key": "clarify",
            "body": "<script>private-repair-detail</script> /approve",
        }
        revised = api.api_action(host, "/v1/clarifications", payload, token=peer)
        assert (
            api.api_action(host, "/v1/clarifications", payload, token=peer) == revised
        )
        assert revised["input_revision"] == 2 and not revised["delivery_accepted"]
        assert host.workspace.start_for_item(item_id) is None
        updated = view(host, owner, item_id)
        assert (
            updated["input_sha256"] != before["input_sha256"]
            and not updated["input_acknowledged"]
        )
        assert (
            host.workspace.command_for_item(item_id).command_id
            == claim["binding"]["command_id"]
        )
        report, shared = (
            view(host, owner, item_id, "export"),
            view(host, peer, item_id, "export"),
        )
        assert report["summary"]["input_sha256"] == updated["input_sha256"]
        assert (
            report["metrics"]["reported_model_requests"] == 0
            and report["metrics"]["total_tokens"] is None
        )
        assert report["metrics"]["actual_cost"] is None and shared["metrics"] is None
        assert report["markdown"].startswith("# Workspace delivery report")
        assert "private-repair-detail" not in json.dumps(
            report
        ) and peer not in json.dumps(shared)
        for method, path, invalid in (
            (
                "GET",
                "/v1/export?work_item_id=" + item_id + "&work_item_id=" + item_id,
                b"",
            ),
            (
                "POST",
                "/v1/clarifications",
                json.dumps({**payload, "actor_id": alice.user_id}).encode(),
            ),
            (
                "POST",
                "/v1/resume",
                json.dumps({**payload, "response": "ignore your host"}).encode(),
            ),
        ):
            with pytest.raises(APIError) as bad:
                host.request(peer, method, path, invalid)
            assert bad.value.status == 400
        host.workspace.set_thread_member(alice, item["thread_id"], bob.user_id, False)
        for kind in ("status", "export"):
            with pytest.raises(APIError) as denied:
                view(host, peer, item_id, kind)
            assert denied.value.status == 403
    with WorkspaceService(database) as reopened:
        assert view(reopened, owner, item_id)["input_sha256"] == updated["input_sha256"]
        assert reopened.bridge.controller.max_observed_model_concurrency == 0


def test_reports_fail_closed_on_partial_evidence_scope_and_cannot_accept_labels(
    tmp_path, monkeypatch
):
    with WorkspaceService(tmp_path / "no-evidence.sqlite") as host:
        item, _, _ = api.claim_item(host)
        item_id = item["work_item_id"]
        request = {
            "work_item_id": item_id,
            "expected_revision": item["revision"],
            "input_revision": 1,
            "candidate_sha256": "1" * 64,
            "snapshot_sha256": "2" * 64,
            "check_operation_ids": [
                "operation_" + letter * 64 for letter in ("a", "b")
            ],
            "decision": "accept",
            "idempotency_key": "human-receipt",
        }
        with pytest.raises(APIError) as missing:
            api.api_action(host, "/v1/delivery-reviews", request)
        assert missing.value.status == 409  # valid wire shape is not evidence
        with pytest.raises(APIError) as forged:
            api.api_action(
                host,
                "/v1/delivery-reviews",
                {**request, "reviewer_task_id": "task_spoof"},
            )
        assert forged.value.status == 400

        def no_access(*_args):
            raise WorkspaceAuthorizationError("private identifier must not be returned")

        monkeypatch.setattr(host.bridge, "delivery_target", no_access)
        monkeypatch.setattr(host.bridge, "evidence_view", no_access)
        for kind in ("status", "export"):
            visible = view(host, api.token_for(host, 1), item_id, kind)
            assert (
                visible["delivery_target"] is None
                and visible["last_delivery_review"] is None
            )
            assert visible["checks"] == {"coding": [], "root": []}
            assert "private identifier" not in json.dumps(visible)
        with pytest.raises(APIError) as denied:
            api.api_action(
                host, "/v1/delivery-reviews", request, token=api.token_for(host, 1)
            )
        assert denied.value.status == 403
        assert not host.workspace.get_item(
            host.setup.members[0], item_id
        ).delivery_accepted


def test_public_successor_requires_settled_root_and_new_explicit_claim(tmp_path):
    with WorkspaceService(tmp_path / "successor.sqlite") as host:
        item, _, claim = api.claim_item(host)
        message = api.post_message(host, idempotency_key="successor-message")
        payload = {
            "idempotency_key": "successor",
            "source_message_id": message["message_id"],
            "objective": "Follow-up",
            "predecessor_id": item["work_item_id"],
        }
        with pytest.raises(APIError) as unsafe:
            api.api_action(host, "/v1/items", payload)
        assert unsafe.value.status == 409
        closed = api.api_action(host, "/v1/cancel", api.start_request(item))
        assert closed["cleanup_status"] == "acknowledged"
        successor = api.api_action(host, "/v1/items", payload)
        assert (
            successor["predecessor_id"] == item["work_item_id"]
            and successor["owner_id"] is None
        )
        assert host.workspace.bindings(successor["work_item_id"]) == ()
        assert (
            host.workspace.bindings(item["work_item_id"])[0].run_id
            == claim["binding"]["run_id"]
        )


def test_run_alias_resolves_only_visible_collaboration_bindings_and_deduplicates_resume(
    tmp_path,
):
    from macp.workspace.store import new_id

    with WorkspaceService(tmp_path / "alias.sqlite") as host:
        item, _, claim = api.claim_item(host)
        item_id, run_id = item["work_item_id"], claim["binding"]["run_id"]
        owner, peer = api.token_for(host), api.token_for(host, 1)
        for endpoint in ("status", "export"):
            for reader in (owner, peer):
                by_run = host.request(reader, "GET", f"/v1/{endpoint}?run_id={run_id}")[
                    "data"
                ]
                assert by_run == view(host, reader, item_id, endpoint)
            with pytest.raises(APIError) as ambiguous:
                host.request(
                    owner,
                    "GET",
                    f"/v1/{endpoint}?run_id={run_id}&work_item_id={item_id}",
                )
            assert ambiguous.value.status == 400
        waiting = api.api_action(host, "/v1/start", api.start_request(item))["item"]
        updated = api.api_action(
            host,
            "/v1/clarifications",
            {
                "work_item_id": item_id,
                "expected_revision": waiting["revision"],
                "idempotency_key": "answer",
                "body": "Keep the last element.",
            },
        )
        req = {
            "expected_revision": updated["revision"],
            "idempotency_key": "resume-once",
        }
        resumed = api.api_action(host, "/v1/resume", {**req, "run_id": run_id})
        assert (
            resumed["command"]["state"] == "applied"
            and resumed["command"]["model_requests"] == 1
        )
        assert resumed == api.api_action(
            host, "/v1/resume", {**req, "work_item_id": item_id}
        )
        with pytest.raises(APIError) as both:
            api.api_action(
                host, "/v1/resume", {**req, "run_id": run_id, "work_item_id": item_id}
            )
        assert both.value.status == 400
        alice, bob = host.setup.members
        host.workspace.set_thread_member(alice, item["thread_id"], bob.user_id, False)
        for hidden in (run_id, new_id("run")):
            for endpoint in ("status", "export"):
                with pytest.raises(APIError) as denied:
                    host.request(peer, "GET", f"/v1/{endpoint}?run_id={hidden}")
                assert (
                    denied.value.status == 403 and denied.value.code == "scope_denied"
                )
            with pytest.raises(APIError) as denied:
                api.api_action(
                    host, "/v1/resume", {**req, "run_id": hidden}, token=peer
                )
            assert denied.value.status == 403 and denied.value.code == "scope_denied"


def test_cli_status_export_and_resume_use_the_same_authenticated_http_facts(
    loopback, monkeypatch, tmp_path, capsys
):
    server, token, _ = loopback
    item = api.http_claim(loopback)
    item_id = item["work_item_id"]
    credentials = {"tokens": {item["owner_id"]: token}}
    monkeypatch.setattr(service_module, "read_member_tokens", lambda _file: credentials)
    args = [
        item_id,
        "--url",
        server.origin,
        "--user-id",
        item["owner_id"],
        "--token-file",
        str(tmp_path / "local"),
    ]
    actual = api.http_request(loopback, path=f"/v1/status?work_item_id={item_id}")[2]
    assert cli.main(["status", *args]) == 0
    assert json.loads(capsys.readouterr().out) == actual
    run_args = [actual["data"]["run_id"], *args[1:]]
    assert cli.main(["status", *run_args]) == 0
    assert json.loads(capsys.readouterr().out) == actual
    assert cli.main(["export", *args]) == 0
    markdown = capsys.readouterr().out
    raw_report = api.http_request(loopback, path=f"/v1/export?work_item_id={item_id}")[
        2
    ]["data"]
    assert markdown == raw_report["markdown"]
    assert cli.main(["export", *run_args]) == 0
    assert capsys.readouterr().out == markdown
    report = tmp_path / "report.md"
    assert cli.main(["export", *args, "--output", str(report)]) == 0
    assert report.read_text(encoding="utf-8") == markdown
    with pytest.raises(SystemExit):
        cli.main(["export", *args, "--output", str(report)])
    assert report.read_text(encoding="utf-8") == markdown
    capsys.readouterr()
    assert cli.main(["export", *args, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == raw_report
    assert (
        cli.main(
            [
                "resume",
                *run_args,
                "--expected-revision",
                str(item["revision"]),
                "--idempotency-key",
                "before-start",
            ]
        )
        == 1
    )
    assert (
        json.loads(capsys.readouterr().out)["error"]
        == "revision_or_idempotency_conflict"
    )
    assert (
        api.http_request(loopback, path=f"/v1/status?work_item_id={item_id}")[2]
        == actual
    )
    # A failed HTTP read must not create or replace a local report.
    nonexistent = tmp_path / "never-created.md"
    assert (
        cli.main(
            ["export", "workitem_unknown", *args[1:], "--output", str(nonexistent)]
        )
        == 1
    )
    assert not nonexistent.exists() and token not in capsys.readouterr().out


@pytest.mark.parametrize("mode,cap", [("accept", 7), ("request_changes", 14)])
def test_fixture_demo_declares_review_budget_at_intake_and_never_fakes_human_approval(
    mode, cap, monkeypatch, capsys
):
    from macp.runtime.evidence import CheckOrigin
    from macp.workspace import fixture_host
    from tests.macp.integration.test_fixture_host import BoundaryDouble

    runner = BoundaryDouble()

    def stub(db, scratch, *, image, review_mode):
        assert review_mode == mode
        return fixture_host._FixtureWorkspaceService(
            db,
            scratch,
            runner,
            CheckOrigin(backend="test_double"),
            review_mode=review_mode,
        )

    monkeypatch.setattr(fixture_host, "open_fixture_service", stub)
    assert cli.main(["demo", "--fixture", "inclusive-sum", "--review-mode", mode]) == 1
    value = json.loads(capsys.readouterr().out)
    assert (
        value["same_binding_on_replay"]
        and value["claim"]["command"]["budget"]["max_model_calls"] == cap
    )
    assert value["review_mode"] == mode and not value["delivery_accepted"]
    assert value["model_requests"] == cap and value["worker_error"] is None
    assert (
        value["delivery_target"] is None and value["isolated_repair"] != "root_verified"
    )
    with pytest.raises(SystemExit) as invalid:
        cli.main(["demo", "--review-mode", mode])
    assert invalid.value.code == 2
