"""Exercise idle deadline maintenance without issuing model or tool effects."""

from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer

from macp.runtime import engine
from macp.workspace import bridge as bridge_module
from macp.workspace import service as service_module
from macp.workspace.models import (
    CancelWorkItem,
    ClaimWorkItem,
    PostMessage,
    SubmitWorkItem,
    WorkspaceCommand,
)
from macp.workspace.service import WorkspaceHTTPServer, WorkspaceService


def _claim(host: WorkspaceService, key: str, seconds: int = 60) -> WorkspaceCommand:
    store = host.workspace
    owner = host.setup.members[0]
    message = store.post(
        owner,
        PostMessage(
            thread_id=host.setup.thread.thread_id,
            body="Repair the fixed fixture.",
            idempotency_key=f"message-{key}",
        ),
    )
    item = store.submit(
        owner,
        SubmitWorkItem(
            source_message_id=message.message_id,
            objective="Repair the fixed fixture.",
            idempotency_key=f"submit-{key}",
        ),
    )
    return store.claim(
        owner,
        ClaimWorkItem(
            work_item_id=item.work_item_id,
            expected_revision=item.revision,
            idempotency_key=f"claim-{key}",
            deadline_seconds=seconds,
        ),
    )


def _set_time(monkeypatch, now: datetime) -> None:
    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz is not None else now.replace(tzinfo=None)

    monkeypatch.setattr(bridge_module, "utc_now", lambda: now)
    monkeypatch.setattr(engine, "datetime", FakeDatetime)


def test_idle_sweep_does_not_walk_eight_closed_items(tmp_path, monkeypatch):
    with WorkspaceService(tmp_path / "closed.sqlite3") as host:
        deadlines = []
        for index in range(8):
            command = _claim(host, f"closed-{index}")
            host.bridge.reconcile(command.command_id)
            item = host.workspace.work_item(command.work_item_id)
            host.workspace.cancel(
                host.setup.members[0],
                CancelWorkItem(
                    work_item_id=item.work_item_id,
                    expected_revision=item.revision,
                    idempotency_key=f"cancel-{index}",
                ),
            )
            assert host.bridge.cancel(item.work_item_id)
            assert (
                host.workspace.work_item(item.work_item_id).cleanup_status
                == "acknowledged"
            )
            deadlines.append(command.deadline_at)

        _set_time(monkeypatch, max(deadlines) + timedelta(seconds=1))
        statements = []
        host.workspace._connection.set_trace_callback(statements.append)
        host.runtime._db.set_trace_callback(statements.append)
        assert host.bridge.maintain_deadlines() == 0
        assert len(statements) == 1


def test_sweep_only_visits_due_bound_runs_and_preserves_unknown_work(
    tmp_path, monkeypatch
):
    with WorkspaceService(tmp_path / "candidates.sqlite3") as host:
        bridge = host.bridge
        due = _claim(host, "due")
        due_binding = bridge.reconcile(due.command_id)
        unknown = _claim(host, "unknown")
        unknown_binding = bridge.reconcile(unknown.command_id)
        unknown_receipt = bridge._receipt(unknown)
        bridge.start(unknown.work_item_id)
        bridge.controller.reserve_turn(unknown_receipt, 0)
        future = _claim(host, "future", seconds=300)
        future_binding = bridge.reconcile(future.command_id)
        unbound = _claim(host, "unbound")
        unbound_run = bridge.controller.admit(bridge._inputs(unbound)).run

        now = max(
            due.deadline_at, unknown.deadline_at, unbound.deadline_at
        ) + timedelta(seconds=1)
        assert now < future.deadline_at
        _set_time(monkeypatch, now)
        seen = []
        sweep = bridge.controller.sweep_deadline

        def record_sweep(receipt):
            seen.append(receipt.run_id)
            return sweep(receipt)

        monkeypatch.setattr(bridge.controller, "sweep_deadline", record_sweep)
        assert bridge.maintain_deadlines() == 1
        assert sorted(seen) == sorted((due_binding.run_id, unknown_binding.run_id))
        item = host.workspace.work_item(due.work_item_id)
        assert (item.execution_outcome, item.waiting_reason) == (
            "failed",
            "run_deadline_expired",
        )
        with host.runtime.transaction() as tx:
            assert tx.get_run(unknown_binding.run_id).state == "active"
            assert tx.get_run(future_binding.run_id).state == "active"
            assert tx.get_run(unbound_run.run_id).state == "active"


def test_owner_poll_stays_fast_while_idle_deadline_sweeps_are_throttled(
    tmp_path, monkeypatch
):
    now = 100.0
    monkeypatch.setattr(service_module, "monotonic", lambda: now, raising=False)
    polls, sweeps = [], []
    socket_intervals = []

    def record_poll_interval(_server, *, poll_interval: float) -> None:
        socket_intervals.append(poll_interval)

    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", record_poll_interval)
    with (
        WorkspaceService(tmp_path / "ticks.sqlite3") as host,
        WorkspaceHTTPServer(("127.0.0.1", 0), host) as server,
    ):
        monkeypatch.setattr(server._owners, "poll", lambda: polls.append(now))
        monkeypatch.setattr(
            host.bridge, "maintain_deadlines", lambda: sweeps.append(now)
        )
        server.serve_forever()
        for tick in range(21):
            now = 100.0 + tick * 0.025
            server.service_actions()

    assert socket_intervals == [0.025]
    assert len(polls) == 21
    assert sweeps == [100.0, 100.5]
