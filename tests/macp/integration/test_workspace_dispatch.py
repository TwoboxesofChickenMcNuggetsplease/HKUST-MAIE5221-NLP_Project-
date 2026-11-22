"""A's explicit dispatch and projection boundary, with no real isolated tools."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from macp.contracts.domain import BudgetRequest
from macp.runtime.engine import RuntimeBlocked, stable_id
from macp.storage.sqlite_store import SQLiteStore
from macp.workspace.bridge import WorkspaceBridge
from macp.workspace.models import ClaimWorkItem, PostMessage, SubmitWorkItem
from macp.workspace.store import WorkspaceStore


@pytest.fixture
def dispatch_host(tmp_path: Path, request):
    path = tmp_path / "dispatch.sqlite3"
    with SQLiteStore(path) as runtime, WorkspaceStore(path) as workspace:
        setup = workspace.bootstrap()
        member = setup.members[0]
        source = workspace.post(
            member,
            PostMessage(
                thread_id=setup.thread.thread_id,
                body="Repair the public fixture with captured checks.",
                idempotency_key="dispatch-message",
            ),
        )
        item = workspace.submit(
            member,
            SubmitWorkItem(
                source_message_id=source.message_id,
                objective="Repair the fixture.",
                idempotency_key="dispatch-submit",
            ),
        )
        command = workspace.claim(
            member,
            ClaimWorkItem(
                work_item_id=item.work_item_id,
                expected_revision=item.revision,
                idempotency_key="dispatch-claim",
                **getattr(request, "param", {}),
            ),
        )
        bridge = WorkspaceBridge(runtime, workspace)
        binding = bridge.reconcile(command.command_id)
        yield runtime, workspace, setup, bridge, item, command, binding


def test_explicit_fake_dispatch_invokes_worker_and_never_claims_repair(
    dispatch_host, week02_no_network
):
    runtime, workspace, _, bridge, item, _, binding = dispatch_host
    outcome = bridge.dispatch_fake(item.work_item_id)
    assert outcome.error_code is None
    assert outcome.request_record.request_attempts == 1
    assert bridge.controller.max_observed_model_concurrency == 1
    assert runtime.get_task(binding.task_id).state == "waiting_for_human"
    current = workspace.work_item(item.work_item_id)
    assert current.execution_outcome == "waiting_for_human"
    assert current.delivery_state == "in_progress"
    assert not any(
        item.kind == "execute" for item in runtime.list_outbox(binding.run_id)
    )


def test_coordinator_only_envelope_cannot_be_projected_to_human_thread(
    dispatch_host, week02_no_network, monkeypatch
):
    runtime, workspace, setup, bridge, item, command, binding = dispatch_host
    bridge.dispatch_fake(item.work_item_id)
    original = next(
        item
        for item in runtime.list_outbox(binding.run_id)
        if item.kind == "deliver_message"
    )
    graph = bridge.controller.load(bridge._receipt(command))
    private = original.model_copy(
        update={
            "event_id": stable_id("event", "private-coordinator-message"),
            "destination_id": graph.root_session.agent_id,
            "payload": original.payload.model_copy(
                update={
                    "recipient_ids": (graph.root_session.agent_id,),
                    "body": "Coordinator-only input must not enter the thread.",
                }
            ),
        }
    )
    monkeypatch.setattr(bridge.controller, "notifications", lambda _receipt: (private,))

    def forbidden_acknowledgement(*_args):
        pytest.fail("The human projection cannot consume a coordinator mailbox.")

    monkeypatch.setattr(bridge.controller, "acknowledge", forbidden_acknowledgement)
    before = workspace.list_events(setup.members[0], setup.workspace.workspace_id)
    assert bridge.project_notifications(item.work_item_id) == 0
    assert workspace.list_events(setup.members[0], setup.workspace.workspace_id) == before


@pytest.mark.parametrize(
    "dispatch_host",
    [{"budget": BudgetRequest(max_model_calls=1, max_tokens=1024)}],
    indirect=True,
)
def test_budget_stop_projects_durable_failure_even_when_dispatch_raises(
    dispatch_host, week02_no_network
):
    runtime, workspace, _, bridge, item, command, binding = dispatch_host
    worker = bridge.start(item.work_item_id)
    response = json.dumps({
        "kind": "send_message",
        "args": {
            "channel_id": worker.grant.permitted_channels[0],
            "recipient_ids": [worker.run.owner_id],
            "message_type": "status",
            "body": "Only one request was authorized.",
            "correlation_id": None,
            "reply_to": None,
            "artifact_ids": [],
        },
    })
    bridge.run_fake_turn(item.work_item_id, [response, response])
    with pytest.raises(RuntimeBlocked, match="exhausted"):
        bridge.run_fake_turn(item.work_item_id)
    assert runtime.get_task(binding.task_id).state == "failed"
    assert runtime.get_task(binding.root_task_id).state == "failed"
    current = workspace.work_item(item.work_item_id)
    assert current.execution_outcome == "failed"
    assert current.delivery_state != "done"
    graph = bridge.controller.load(bridge._receipt(command))
    assert graph.attempt.last_durable_turn == 0
    assert graph.run.budget.max_model_calls == 1
