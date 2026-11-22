"""One-root/one-Coder, one request slot; real isolation is a separate gate."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from macp.contracts.domain import BudgetRequest
from macp.runtime.engine import (
    AdmissionInput,
    RuntimeBlocked,
    RuntimeController,
    stable_id,
)
from macp.storage.sqlite_store import SQLiteStore
from macp.workspace.bridge import WorkspaceBridge
from macp.workspace.models import ClaimWorkItem, PostMessage, SubmitWorkItem
from macp.workspace.store import WorkspaceStore


def admission():
    return AdmissionInput(
        project_id=stable_id("project", "test"),
        owner_id=stable_id("user", "test"),
        intake_key="test-intake",
        request_hash="b" * 64,
        objective="Repair the public fixture.",
        acceptance_criteria=("Show captured checks.",),
        budget=BudgetRequest(max_model_calls=4, max_tokens=4096),
        deadline_at=datetime.now(UTC) + timedelta(minutes=10),
    )


def test_waiting_parent_releases_model_slot_and_child_is_one_depth(tmp_path: Path):
    with SQLiteStore(tmp_path / "runtime.sqlite3") as store:
        controller = RuntimeController(store)
        graph = controller.admit(admission())
        assert graph.task.state == graph.root_task.state == "queued"
        started = controller.start(graph.intake)
        assert started.root_task.state == "waiting_for_children"
        assert started.root_session.state == "waiting"
        assert started.task.state == "running"
        assert started.session.depth == 1
        assert controller.max_observed_model_concurrency == 0
        request = controller.reserve_turn(graph.intake, 0)
        with store.transaction() as tx:
            reservation = tx.get_reservation(request.budget_reservation_id)
        assert reservation.parent_reservation_id == graph.allocation.reservation_id
        assert reservation.root_ledger_id == graph.run.root_ledger_id
        with pytest.raises(RuntimeBlocked, match="uncertain"):
            controller.reserve_turn(graph.intake, 0)


def test_parent_cannot_wake_before_child_committed(tmp_path: Path, monkeypatch):
    with SQLiteStore(tmp_path / "runtime.sqlite3") as store:
        controller = RuntimeController(store)
        graph = controller.admit(admission())
        controller.start(graph.intake)
        with pytest.raises(RuntimeBlocked, match="not_durable"):
            controller.wake_parent(graph.intake)
        original = controller.wake_parent

        def crash(_receipt):
            assert store.get_task(graph.task.task_id).state == "failed"
            raise RuntimeError("crash before parent wake")

        monkeypatch.setattr(controller, "wake_parent", crash)
        with pytest.raises(RuntimeError, match="parent wake"):
            controller.fail_child(graph.intake, "tool_executor_unavailable")
        assert store.get_task(graph.root_task.task_id).state == "waiting_for_children"
        monkeypatch.setattr(controller, "wake_parent", original)
        recovered = controller.wake_parent(graph.intake)
        assert recovered.root_task.state == "failed"
        assert recovered.run.state == "failed"
        assert recovered.task.state == "failed"
        assert recovered.attempt.state == "ended"


def make_work(workspace):
    setup = workspace.bootstrap()
    member = setup.members[0]
    message = workspace.post(
        member,
        PostMessage(
            thread_id=setup.thread.thread_id,
            body="Fix the public repair fixture.",
            idempotency_key="message",
        ),
    )
    item = workspace.submit(
        member,
        SubmitWorkItem(
            source_message_id=message.message_id,
            objective="Fix the fixture.",
            idempotency_key="submit",
        ),
    )
    command = workspace.claim(
        member,
        ClaimWorkItem(
            work_item_id=item.work_item_id,
            expected_revision=1,
            idempotency_key="claim",
        ),
    )
    return setup, item, command


def test_real_b_worker_single_request_and_durable_notification(
    tmp_path: Path, week02_no_network
):
    path = tmp_path / "worker.sqlite3"
    with SQLiteStore(path) as runtime, WorkspaceStore(path) as workspace:
        setup, item, command = make_work(workspace)
        bridge = WorkspaceBridge(runtime, workspace)
        binding = bridge.reconcile(command.command_id)
        response = json.dumps(
            {
                "kind": "ask_human",
                "args": {
                    "question": "Which public fixture should be repaired?",
                    "answer_contract": "An allowed fixture identifier.",
                    "deadline_seconds": 60,
                },
            }
        )
        result = bridge.run_fake_turn(item.work_item_id, response)
        assert result.error_code is None
        assert result.request_record.request_attempts == 1
        assert runtime.get_task(binding.task_id).state == "waiting_for_human"
        assert runtime.get_task(binding.root_task_id).state == "waiting_for_children"
        assert bridge.controller.max_observed_model_concurrency == 1
        assert bridge.project_notifications(item.work_item_id) == 0
        event_page = workspace.list_events(
            setup.members[0], setup.workspace.workspace_id
        )
        assert (
            sum(event.kind == "runtime_message" for event in event_page["events"]) == 1
        )
        assert workspace.work_item(item.work_item_id).delivery_state != "done"
        with runtime.transaction() as tx:
            reservation = tx.get_reservation(result.identity.budget_reservation_id)
        assert reservation.state == "uncertain"
        assert reservation.actual_tokens is None


def test_useful_prose_without_checks_never_succeeds(tmp_path: Path, week02_no_network):
    path = tmp_path / "no_checks.sqlite3"
    with SQLiteStore(path) as runtime, WorkspaceStore(path) as workspace:
        setup, item, command = make_work(workspace)
        bridge = WorkspaceBridge(runtime, workspace)
        binding = bridge.reconcile(command.command_id)
        response = json.dumps(
            {
                "kind": "report_result",
                "args": {
                    "artifact_ids": [],
                    "check_operation_ids": [],
                    "summary": "All fixed!",
                    "claimed_outcome": "completed",
                    "remaining_issues": [],
                },
            }
        )
        result = bridge.run_fake_turn(item.work_item_id, response)
        assert result.decision is not None
        assert runtime.get_task(binding.task_id).state == "failed"
        assert runtime.get_task(binding.root_task_id).state == "failed"
        assert workspace.work_item(item.work_item_id).delivery_state == "in_progress"
        assert workspace.work_item(item.work_item_id).execution_outcome == "failed"
        messages = workspace.list_events(
            setup.members[0], setup.workspace.workspace_id
        )["events"]
        assert sum(event.kind == "runtime_message" for event in messages) == 1


@pytest.mark.parametrize(
    "response",
    [RuntimeError("private-provider-detail"), '{"kind":"unknown","args":{}}'],
)
def test_failure_before_decision_is_durable_and_projected(
    tmp_path: Path, week02_no_network, response
):
    path = tmp_path / "failure.sqlite3"
    with SQLiteStore(path) as runtime, WorkspaceStore(path) as workspace:
        _, item, command = make_work(workspace)
        bridge = WorkspaceBridge(runtime, workspace)
        binding = bridge.reconcile(command.command_id)
        result = bridge.run_fake_turn(item.work_item_id, response)
        assert result.error_code is not None
        assert runtime.get_task(binding.root_task_id).state == "failed"
        assert workspace.work_item(item.work_item_id).execution_outcome == "failed"
        assert (
            workspace.work_item(item.work_item_id).waiting_reason == result.error_code
        )
        assert bridge.project_status(item.work_item_id) is False


def test_multiple_legal_turns_share_one_root_and_unknown_usage_holds(
    tmp_path: Path, week02_no_network
):
    path = tmp_path / "transcript.sqlite3"
    with SQLiteStore(path) as runtime, WorkspaceStore(path) as workspace:
        _, item, command = make_work(workspace)
        bridge = WorkspaceBridge(runtime, workspace)
        binding = bridge.reconcile(command.command_id)
        worker = bridge.start(item.work_item_id)
        responses = [
            json.dumps(
                {
                    "kind": "send_message",
                    "args": {
                        "channel_id": worker.grant.permitted_channels[0],
                        "recipient_ids": [worker.run.owner_id],
                        "message_type": "status",
                        "body": body,
                        "correlation_id": None,
                        "reply_to": None,
                        "artifact_ids": [],
                    },
                }
            )
            for body in ("Inspecting the requirements.", "Awaiting isolated tools.")
        ]
        responses.append(
            json.dumps(
                {
                    "kind": "ask_human",
                    "args": {
                        "question": "Please identify the fixture.",
                        "answer_contract": "Fixture ID.",
                        "deadline_seconds": 60,
                    },
                }
            )
        )
        turns = bridge.run_fake_transcript(item.work_item_id, responses)
        assert len(turns) == 3
        assert all(turn.error_code is None for turn in turns)
        assert len({turn.identity.run_id for turn in turns}) == 1
        assert len({turn.identity.budget_reservation_id for turn in turns}) == 3
        assert runtime.get_task(binding.task_id).state == "waiting_for_human"
        assert bridge.controller.max_observed_model_concurrency == 1
        with runtime.transaction() as tx:
            reservations = [
                tx.get_reservation(turn.identity.budget_reservation_id)
                for turn in turns
            ]
        assert len({value.parent_reservation_id for value in reservations}) == 1
        assert all(value.state == "uncertain" for value in reservations)
        assert bridge.project_notifications(item.work_item_id) == 0


def test_completion_before_projection_recovered_without_model_replay(
    tmp_path: Path, week02_no_network, monkeypatch
):
    path = tmp_path / "completion_crash.sqlite3"
    with SQLiteStore(path) as runtime, WorkspaceStore(path) as workspace:
        _, item, command = make_work(workspace)
        bridge = WorkspaceBridge(runtime, workspace)
        binding = bridge.reconcile(command.command_id)

        def crash(_item):
            raise RuntimeError("crash before projection")

        bridge.reconcile_pending()
        monkeypatch.setattr(bridge, "project_notifications", crash)
        response = json.dumps(
            {
                "kind": "report_result",
                "args": {
                    "artifact_ids": [],
                    "check_operation_ids": [],
                    "summary": "Useful prose only.",
                    "claimed_outcome": "completed",
                    "remaining_issues": [],
                },
            }
        )
        with pytest.raises(RuntimeError, match="before projection"):
            bridge.run_fake_turn(item.work_item_id, response)
        assert runtime.get_task(binding.task_id).state == "failed"
    with SQLiteStore(path) as runtime, WorkspaceStore(path) as workspace:
        bridge = WorkspaceBridge(runtime, workspace)
        bridge.reconcile_pending()
        assert workspace.work_item(item.work_item_id).execution_outcome == "failed"
        assert bridge.project_notifications(item.work_item_id) == 0
        assert bridge.controller.max_observed_model_concurrency == 0
