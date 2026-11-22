"""A's recoverable bridge tests; no provider or tool completion is fabricated."""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from macp.runtime.engine import RuntimeBlocked
from macp.storage.sqlite_store import ConflictError, SQLiteStore
from macp.workspace.bridge import WorkspaceBridge
from macp.workspace.models import (
    CancelWorkItem,
    ClaimWorkItem,
    PostMessage,
    SubmitWorkItem,
)
from macp.workspace.store import WorkspaceAuthorizationError, WorkspaceStore


@pytest.fixture
def host(tmp_path: Path):
    path = tmp_path / "workspace.sqlite3"
    with SQLiteStore(path) as runtime, WorkspaceStore(path) as workspace:
        setup = workspace.bootstrap()
        bridge = WorkspaceBridge(runtime, workspace)
        yield runtime, workspace, setup, bridge


def submit_claim(host, suffix="one"):
    _, workspace, setup, _ = host
    member = setup.members[0]
    message = workspace.post(
        member,
        PostMessage(
            thread_id=setup.thread.thread_id,
            body="Repair the inclusive sum fixture.",
            idempotency_key=f"message-{suffix}",
        ),
    )
    item = workspace.submit(
        member,
        SubmitWorkItem(
            source_message_id=message.message_id,
            objective="Repair inclusive_sum.",
            idempotency_key=f"submit-{suffix}",
        ),
    )
    command = workspace.claim(
        member,
        ClaimWorkItem(
            work_item_id=item.work_item_id,
            expected_revision=item.revision,
            idempotency_key=f"claim-{suffix}",
        ),
    )
    return item, command


def test_reconcile_is_one_queued_run_and_fresh_private_coder(host):
    runtime, workspace, _, bridge = host
    item, command = submit_claim(host)
    first = bridge.reconcile(command.command_id)
    assert bridge.reconcile(command.command_id) == first
    assert runtime.get_task(first.task_id).state == "queued"
    assert not bridge.ready(item.work_item_id)
    bridge.reconcile_pending()
    assert bridge.ready(item.work_item_id)
    graph = bridge.controller.load(bridge._receipt(command))
    assert graph.task.parent_task_id == graph.root_task.task_id
    assert graph.session.depth == 1
    assert graph.allocation.root_ledger_id == graph.run.root_ledger_id
    assert graph.allocation.reserved_maximum == command.budget
    other, other_command = submit_claim(host, "two")
    second = bridge.reconcile(other_command.command_id)
    assert first.teammate_id == second.teammate_id
    assert first.agent_id != second.agent_id
    assert first.session_id != second.session_id
    assert first.grant_id != second.grant_id
    assert first.run_id != second.run_id
    assert workspace.bindings(other.work_item_id) == (second,)


def test_closing_an_already_failed_item_preserves_actual_runtime_outcome(host):
    runtime, workspace, setup, bridge = host
    item, command = submit_claim(host)
    binding = bridge.reconcile(command.command_id)
    bridge.start(item.work_item_id)
    bridge.controller.fail_child(bridge._receipt(command), "tool_executor_unavailable")
    bridge.project_status(item.work_item_id)
    current = workspace.get_item(setup.members[0], item.work_item_id)
    workspace.cancel(
        setup.members[0],
        CancelWorkItem(
            work_item_id=item.work_item_id,
            expected_revision=current.revision,
            idempotency_key="close-failure",
        ),
    )
    assert bridge.cancel(item.work_item_id)
    closed = workspace.get_item(setup.members[0], item.work_item_id)
    assert closed.delivery_state == "closed"
    assert closed.execution_outcome == "failed"
    assert runtime.get_task(binding.root_task_id).state == "failed"


def test_crash_after_intake_before_binding_recovers_same_run(host, monkeypatch):
    runtime, workspace, _, bridge = host
    item, command = submit_claim(host)
    original = workspace.bind

    def crash(*_args):
        raise RuntimeError("injected crash after v1 admission")

    monkeypatch.setattr(workspace, "bind", crash)
    with pytest.raises(RuntimeError, match="injected crash"):
        bridge.reconcile(command.command_id)
    receipt = bridge._receipt(command)
    assert receipt is not None
    assert workspace.bindings(item.work_item_id) == ()
    monkeypatch.setattr(workspace, "bind", original)
    restarted = WorkspaceBridge(runtime, workspace)
    assert restarted.reconcile_pending()[0].run_id == receipt.run_id
    with sqlite3.connect(runtime.path) as connection:
        assert connection.execute("SELECT count(*) FROM runs").fetchone()[0] == 1


def test_intake_changed_arguments_cannot_reset_budget(host):
    _, _, _, bridge = host
    _, command = submit_claim(host)
    bridge.reconcile(command.command_id)
    inputs = bridge._inputs(command)
    with pytest.raises(ConflictError):
        bridge.controller.admit(inputs.model_copy(update={"request_hash": "f" * 64}))
    with pytest.raises(ConflictError):
        bridge.controller.admit(
            inputs.model_copy(update={"objective": "A different requirement."})
        )
    for update in (
        {"profile_id": "different_coder"},
        {"profile_version": "coder_v2"},
        {"deadline_at": inputs.deadline_at + timedelta(seconds=1)},
        {"active_deadline_seconds": inputs.active_deadline_seconds + 1},
        {
            "budget": inputs.budget.model_copy(
                update={"max_model_calls": inputs.budget.max_model_calls + 1}
            )
        },
    ):
        with pytest.raises(ConflictError):
            bridge.controller.admit(inputs.model_copy(update=update))


def test_revoked_membership_denies_binding_and_dispatch(host):
    _, workspace, setup, bridge = host
    item, command = submit_claim(host)
    binding = bridge.reconcile(command.command_id)
    bridge.reconcile_pending()
    workspace.set_thread_member(
        setup.members[0], setup.thread.thread_id, setup.members[0].user_id, False
    )
    assert not bridge.ready(item.work_item_id)
    with pytest.raises(WorkspaceAuthorizationError):
        bridge.reconcile(command.command_id)
    assert workspace.bindings(item.work_item_id) == (binding,)


@pytest.mark.parametrize("bound", [False, True])
def test_cancel_beats_admitted_unbound_or_bound_dispatch(host, bound):
    runtime, workspace, setup, bridge = host
    item, command = submit_claim(host)
    if bound:
        bridge.reconcile(command.command_id)
    else:
        bridge.controller.admit(bridge._inputs(command))
    current = workspace.work_item(item.work_item_id)
    workspace.cancel(
        setup.members[0],
        CancelWorkItem(
            work_item_id=item.work_item_id,
            expected_revision=current.revision,
            idempotency_key="cancel",
        ),
    )
    assert bridge.cancel(item.work_item_id)
    assert workspace.work_item(item.work_item_id).delivery_state == "closed"
    receipt = bridge._receipt(command)
    with runtime.transaction() as tx:
        assert tx.get_run(receipt.run_id).state == "cancelled"
    assert not bridge.ready(item.work_item_id)
    with pytest.raises(RuntimeBlocked):
        bridge.start(item.work_item_id)


def test_restart_reconciles_intake_without_resetting_limits(tmp_path: Path):
    path = tmp_path / "durable.sqlite3"
    with SQLiteStore(path) as runtime, WorkspaceStore(path) as workspace:
        setup = workspace.bootstrap()
        bridge = WorkspaceBridge(runtime, workspace)
        item, command = submit_claim((runtime, workspace, setup, bridge))
        binding = bridge.reconcile(command.command_id)
    with SQLiteStore(path) as runtime, WorkspaceStore(path) as workspace:
        bridge = WorkspaceBridge(runtime, workspace)
        bridge.reconcile_pending()
        assert bridge.reconcile(command.command_id) == binding
        graph = bridge.controller.load(bridge._receipt(command))
        assert graph.run.budget == command.budget
        assert graph.run.wall_deadline_at == command.deadline_at
        assert bridge.ready(item.work_item_id)


def test_cancel_root_only_intake_crash_cannot_create_a_late_child(host, monkeypatch):
    runtime, workspace, setup, bridge = host
    item, command = submit_claim(host)
    admit = runtime.admit_intake

    def root_only(*args, **kwargs):
        admit(*args, **kwargs)
        raise RuntimeError("root admitted before child")

    monkeypatch.setattr(runtime, "admit_intake", root_only)
    with pytest.raises(RuntimeError, match="before child"):
        bridge.reconcile(command.command_id)
    receipt = bridge._receipt(command)
    current = workspace.work_item(item.work_item_id)
    workspace.cancel(
        setup.members[0],
        CancelWorkItem(
            work_item_id=item.work_item_id,
            expected_revision=current.revision,
            idempotency_key="cancel-root-only",
        ),
    )
    assert bridge.cancel(item.work_item_id)
    with runtime.transaction() as tx:
        assert tx.get_run(receipt.run_id).state == "cancelled"
    with sqlite3.connect(runtime.path) as connection:
        assert connection.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM attempts").fetchone()[0] == 0
    assert workspace.work_item(item.work_item_id).delivery_state == "closed"


def test_cancel_with_unknown_job_remains_pending_and_cannot_dispatch(host):
    runtime, workspace, setup, bridge = host
    item, command = submit_claim(host)
    binding = bridge.reconcile(command.command_id)
    bridge.start(item.work_item_id)
    attempt = runtime.get_attempt(binding.attempt_id)
    from macp.runtime.engine import stable_id

    with runtime.transaction() as tx:
        tx.put_attempt(
            attempt.model_copy(
                update={"active_job_ids": (stable_id("job", "unknown"),)}
            ),
            bridge.controller.fence(attempt),
        )
    current = workspace.work_item(item.work_item_id)
    workspace.cancel(
        setup.members[0],
        CancelWorkItem(
            work_item_id=item.work_item_id,
            expected_revision=current.revision,
            idempotency_key="cancel-unknown",
        ),
    )
    assert bridge.cancel(item.work_item_id) is False
    assert workspace.work_item(item.work_item_id).cleanup_status == "pending"
    assert workspace.work_item(item.work_item_id).delivery_state != "closed"
    assert runtime.get_task(binding.task_id).state == "cancelling"
    assert not bridge.ready(item.work_item_id)


def test_changed_thread_membership_between_intake_and_binding_never_dispatches(
    host, monkeypatch
):
    runtime, workspace, setup, bridge = host
    item, command = submit_claim(host)
    original = bridge.controller.admit

    def revoked(inputs):
        result = original(inputs)
        workspace.set_thread_member(
            setup.members[0], setup.thread.thread_id, setup.members[0].user_id, False
        )
        return result

    monkeypatch.setattr(bridge.controller, "admit", revoked)
    with pytest.raises(WorkspaceAuthorizationError):
        bridge.reconcile(command.command_id)
    receipt = bridge._receipt(command)
    assert runtime.get_task(receipt.root_task_id).state == "queued"
    assert workspace.bindings(item.work_item_id) == ()
    assert not bridge.ready(item.work_item_id)
