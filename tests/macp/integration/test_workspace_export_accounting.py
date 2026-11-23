"""Workspace reports use durable request evidence across start recovery."""

import sqlite3
from contextlib import closing

from macp.adapters.fake import FakeProvider
from macp.workspace.models import StartWorkItem
from macp.workspace.service import WorkspaceService
from tests.macp.integration import test_workspace_service as api


def _report(host, token, work_item_id):
    return host.request(token, "GET", f"/v1/export?work_item_id={work_item_id}")["data"]


def test_export_counts_durable_requests_by_run_after_restart(tmp_path, monkeypatch):
    database = tmp_path / "model-accounting.sqlite3"
    with WorkspaceService(database) as host:
        item, _, admission = api.claim_item(host)
        owner, peer = api.token_for(host), api.token_for(host, 1)
        item_id, run_id = item["work_item_id"], admission["binding"]["run_id"]
        payload = api.start_request(item)
        command, first = host.workspace.begin_start(
            host.setup.members[0], StartWorkItem.model_validate(payload)
        )
        assert first

        # Stop at the gap between the durable model usage and finish_start().
        turn = host.bridge.dispatch_fake(item_id)
        assert turn.request_record.request_attempts == 1
        assert host.workspace.start_command(command.command_id).state == "dispatched"
        with closing(sqlite3.connect(database)) as db:
            assert db.execute(
                "SELECT request_id FROM usage WHERE run_id=?", (run_id,)
            ).fetchall() == [(turn.identity.request_id,)]

        other_source = api.post_message(host, idempotency_key="second-source")
        other = api.api_action(
            host,
            "/v1/items",
            {
                "source_message_id": other_source["message_id"],
                "objective": "Check a separate item.",
                "idempotency_key": "second-submit",
            },
        )
        other_id = other["work_item_id"]
        api.api_action(
            host,
            "/v1/claims",
            dict(api.start_request(other), idempotency_key="second-claim"),
        )
        queued = host.request(owner, "GET", f"/v1/item?work_item_id={other_id}")["data"]
        started = api.api_action(
            host,
            "/v1/start",
            dict(api.start_request(queued), idempotency_key="second-start"),
        )
        assert started["command"]["model_requests"] == 1

    def forbid_dispatch(*_args):
        raise AssertionError("A recovered start or an export must not dispatch.")

    monkeypatch.setattr(type(host.bridge), "dispatch_fake", forbid_dispatch)
    with WorkspaceService(database) as host:
        replay = api.api_action(host, "/v1/start", payload, token=owner)["command"]
        assert replay["state"] == "uncertain" and replay["model_requests"] is None
        recovered = _report(host, owner, item_id)
        assert recovered["summary"]["run_id"] == run_id
        assert recovered["metrics"]["observed_model_requests"] == 1
        assert recovered["metrics"]["reported_model_requests"] is None
        assert recovered["metrics"]["total_tokens"] is None
        assert recovered["metrics"]["actual_cost"] is None
        assert "- observed_model_requests: `1`" in recovered["markdown"]

        # The separate Run's usage and command receipt report the same request.
        completed = _report(host, owner, other_id)
        assert completed["summary"]["run_id"] != run_id
        assert completed["metrics"]["observed_model_requests"] == 1
        assert completed["metrics"]["reported_model_requests"] == 1
        assert _report(host, peer, item_id)["metrics"] is None


def test_export_does_not_count_a_turn_that_failed_before_dispatch(
    tmp_path, monkeypatch
):
    async def unavailable(*_args, **_kwargs):
        raise RuntimeError("The adapter became unavailable before dispatch.")

    monkeypatch.setattr(FakeProvider, "async_generate", unavailable)
    with WorkspaceService(tmp_path / "undispatched.sqlite3") as host:
        item, _, admission = api.claim_item(host)
        item_id = item["work_item_id"]
        started = api.api_action(host, "/v1/start", api.start_request(item))
        receipts = host.workspace.coder_receipts(
            item_id, admission["binding"]["attempt_id"]
        )
        assert receipts[0].model_request.request_attempts == 0
        assert started["command"]["model_requests"] == 0
        metrics = _report(host, api.token_for(host), item_id)["metrics"]
        assert metrics["observed_model_requests"] == 0
        assert metrics["reported_model_requests"] == 0
