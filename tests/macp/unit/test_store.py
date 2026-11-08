"""Offline SQLite integrity, transaction, and ownership acceptance checks."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import TypeAdapter

from macp.contracts.decisions import (
    DecisionContext,
    OperationPolicy,
    TurnDecision,
)
from macp.contracts.domain import (
    AgentSession,
    Attempt,
    BudgetRequest,
    BudgetReservation,
    Grant,
    ModelProposal,
    RelativePath,
    Run,
    ScopeRequest,
    SnapshotRef,
    Task,
    Usage,
    derive_operation_id,
)
from macp.contracts.messages import Message
from macp.contracts.ports import (
    CommitReceipt,
    DomainEvent,
    ExecutionFence,
    ExecutionRequest,
    IntakeReceipt,
    OperationIdentity,
    OperationReceipt,
    OutboxItem,
)
from macp.storage.migrations import SCHEMA_VERSION, migrate
from macp.storage.sqlite_store import (
    ConflictError,
    InvalidTransitionError,
    RevisionConflictError,
    SQLiteStore,
    StaleGenerationError,
    StoreError,
    canonical_arguments_hash,
)

ROOT = Path(__file__).resolve().parents[3]
NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)  # noqa: UP017 - Retain Python 3.10 compatibility.
DEADLINE = NOW + timedelta(hours=1)
REQUEST_HASH = "a" * 64


def entity_id(prefix: str, index: int = 0) -> str:
    """Create deterministic identifiers with real UUID4 version and variant bits."""
    return f"{prefix}_{UUID(int=index + 1, version=4).hex}"


@dataclass(frozen=True)
class Seed:
    run: Run
    task: Task
    session: AgentSession
    grant: Grant
    intake: IntakeReceipt
    attempt: Attempt
    fence: ExecutionFence


@dataclass(frozen=True)
class Command:
    task: Task
    operation: OperationReceipt
    event: DomainEvent
    message: Message | None
    outbox: tuple[OutboxItem, ...]

    def commit(self, store: SQLiteStore) -> CommitReceipt:
        return store.commit_command(
            task=self.task,
            expected_revision=self.task.revision - 1,
            operation=self.operation,
            event=self.event,
            message=self.message,
            outbox=self.outbox,
        )


def make_seed(index: int = 0, *, client_request_id: str = "request-1") -> Seed:
    """Build a root graph with stable authenticated intake scope."""
    run = Run(
        run_id=entity_id("run", index),
        owner_id=entity_id("user"),
        project_id=entity_id("project"),
        root_task_id=entity_id("task", index),
        policy_version="mvp_policy_v1",
        provider="fake",
        provider_config_version="fake_v1",
        active_deadline_seconds=300,
        wall_deadline_at=DEADLINE,
        root_ledger_id=entity_id("ledger", index),
        budget=BudgetRequest(max_model_calls=10, max_tokens=1000),
    )
    task = Task(
        task_id=run.root_task_id,
        run_id=run.run_id,
        parent_task_id=None,
        objective="Persist one atomic command.",
        acceptance_criteria=("Replays never duplicate committed state.",),
        assignee=entity_id("session", index),
        grant_id=entity_id("grant", index),
    )
    session = AgentSession(
        session_id=task.assignee,
        agent_id=entity_id("agent", index),
        profile_id="worker",
        profile_version="worker_v1",
        run_id=run.run_id,
        parent_agent_id=None,
        depth=0,
        grant_id=task.grant_id,
    )
    grant = Grant(
        grant_id=task.grant_id,
        issuer_id=entity_id("host"),
        subject_id=session.session_id,
        project_id=run.project_id,
        run_id=run.run_id,
        tool_capabilities=("fs.read",),
        permitted_channels=(entity_id("channel"),),
        delegable_subset=ScopeRequest(),
        expires_at=DEADLINE,
        policy_version=run.policy_version,
    )
    intake = IntakeReceipt(
        project_id=run.project_id,
        owner_id=run.owner_id,
        client_request_id=client_request_id,
        request_hash=REQUEST_HASH,
        run_id=run.run_id,
        root_task_id=task.task_id,
    )
    attempt = Attempt(
        attempt_id=entity_id("attempt", index),
        task_id=task.task_id,
        session_id=session.session_id,
        generation=0,
        lease_owner=entity_id("host"),
        lease_expires_at=DEADLINE,
        state="running",
    )
    fence = ExecutionFence(
        task_id=task.task_id, attempt_id=attempt.attempt_id, generation=0
    )
    return Seed(run, task, session, grant, intake, attempt, fence)


def admit(
    store: SQLiteStore, seed: Seed, *, external_event_id: str = "event-1"
) -> IntakeReceipt:
    return store.admit_intake(
        seed.intake,
        run=seed.run,
        task=seed.task,
        session=seed.session,
        grant=seed.grant,
        source="offline_cli",
        external_event_id=external_event_id,
    )


def message_decision(body: str = "Ready.") -> TurnDecision:
    return TypeAdapter(TurnDecision).validate_json(
        json.dumps(
            {
                "kind": "send_message",
                "args": {
                    "channel_id": entity_id("channel"),
                    "recipient_ids": [entity_id("user")],
                    "message_type": "status",
                    "body": body,
                    "correlation_id": None,
                    "reply_to": None,
                    "artifact_ids": [],
                },
            }
        )
    )


def start_attempt(
    store: SQLiteStore, seed: Seed, decision: TurnDecision | None = None
) -> None:
    with store.transaction() as transaction:
        transaction.put_attempt(seed.attempt, seed.fence)
        transaction.record_turn(seed.fence, 0, decision or message_decision(), ())


def make_command(seed: Seed) -> Command:
    decision = message_decision()
    identity = OperationIdentity(
        operation_id=derive_operation_id(seed.attempt.attempt_id, 0, 0),
        attempt_id=seed.attempt.attempt_id,
        turn_index=0,
        command_index=0,
        arguments_hash=canonical_arguments_hash(decision),
    )
    operation = OperationReceipt(
        identity=identity, fence=seed.fence, state="pending", job_id=None, result=None
    )
    message = Message(
        message_id=entity_id("message"),
        run_id=seed.run.run_id,
        channel_id=entity_id("channel"),
        sender_id=seed.session.agent_id,
        recipient_ids=(seed.run.owner_id,),
        sender_kind="agent",
        type="status",
        correlation_id=None,
        reply_to=None,
        task_id=seed.task.task_id,
        created_at=NOW,
        channel_sequence=1,
        body=decision.args.body,
    )
    task = seed.task.model_copy(update={"state": "running", "revision": 1})
    event = DomainEvent(
        event_id=entity_id("event"),
        run_id=seed.run.run_id,
        task_id=seed.task.task_id,
        attempt_id=seed.attempt.attempt_id,
        generation=0,
        aggregate_revision=1,
        sequence=1,
        event_type="task_started",
        created_at=NOW,
    )
    item = OutboxItem(
        dispatch_id=entity_id("dispatch"),
        event_id=event.event_id,
        operation_id=identity.operation_id,
        originating_attempt_id=seed.attempt.attempt_id,
        generation=0,
        destination_id=seed.run.owner_id,
        kind="deliver_message",
        payload=message,
    )
    return Command(task, operation, event, message, (item,))


def make_request_accounting(seed: Seed) -> tuple[BudgetReservation, Usage]:
    """Keep missing provider observations separate from reserved capacity."""
    reservation = BudgetReservation(
        reservation_id=entity_id("reservation"),
        root_ledger_id=seed.run.root_ledger_id,
        run_id=seed.run.run_id,
        task_id=seed.task.task_id,
        attempt_id=seed.attempt.attempt_id,
        generation=seed.attempt.generation,
        request_id=entity_id("request"),
        kind="model_request",
        reserved_maximum=BudgetRequest(max_model_calls=1, max_tokens=100),
        created_at=NOW,
    )
    usage = Usage(
        usage_id=entity_id("usage"),
        run_id=seed.run.run_id,
        task_id=seed.task.task_id,
        attempt_id=seed.attempt.attempt_id,
        session_id=seed.session.session_id,
        agent_id=seed.session.agent_id,
        generation=seed.attempt.generation,
        request_id=reservation.request_id,
        request_attempt_index=0,
        reservation_id=reservation.reservation_id,
        provider="fake",
        model="offline-fixture",
        started_at=NOW,
    )
    return reservation, usage


def table_counts(path: Path, *tables: str) -> dict[str, int]:
    """Count only explicitly named test schema tables through a separate reader."""
    permitted = {
        "runs",
        "tasks",
        "sessions",
        "grants",
        "attempts",
        "intake",
        "ingress",
        "turns",
        "operations",
        "events",
        "messages",
        "outbox",
        "consumptions",
        "commits",
        "schema_migrations",
        "usage",
        "reservations",
    }
    assert set(tables).issubset(permitted)
    with closing(sqlite3.connect(path)) as connection:
        return {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in tables
        }


def run_subprocess(script: str, path: Path) -> subprocess.CompletedProcess[str]:
    """Use this checkout and interpreter without network or credential access."""
    environment = dict(os.environ)
    environment["PYTHONPATH"] = os.pathsep.join(
        (str(ROOT / "src"), str(Path(__file__).resolve().parent))
    )
    return subprocess.run(
        [sys.executable, "-c", script, str(path)],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


def test_schema_version_and_wal_survive_reopen(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    with SQLiteStore(path, busy_timeout_ms=50):
        with closing(sqlite3.connect(path)) as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            assert version == SCHEMA_VERSION
            assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        initial = table_counts(path, "schema_migrations")
    with SQLiteStore(path):
        with closing(sqlite3.connect(path)) as connection:
            assert connection.execute("PRAGMA user_version").fetchone()[0] == version
        assert table_counts(path, "schema_migrations") == initial


def test_future_schema_is_rejected_without_rewriting_it(tmp_path: Path) -> None:
    path = tmp_path / "future.sqlite3"
    with SQLiteStore(path):
        pass
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA user_version = 2147483647")
    with pytest.raises(StoreError):
        SQLiteStore(path)
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2147483647


def test_migration_failure_rolls_back_schema_and_version_ledger(tmp_path: Path) -> None:
    path = tmp_path / "broken-schema.sqlite3"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("CREATE TABLE tasks (existing_value TEXT)")
        connection.commit()
        with pytest.raises(sqlite3.DatabaseError):
            migrate(connection)
        tables = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        ).fetchall()
        assert tables == [("tasks",)]
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0
        assert connection.in_transaction is False


def test_corrupt_migration_checksum_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    with SQLiteStore(path):
        pass
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("UPDATE schema_migrations SET checksum = ?", ("0" * 64,))
        connection.commit()
    with pytest.raises(StoreError):
        SQLiteStore(path)


@pytest.mark.parametrize(
    ("table", "columns"),
    [
        ("ingress", ("source", "external_event_id")),
        ("intake", ("run_id", "client_request_id")),
        ("turns", ("attempt_id", "turn_index")),
        ("operations", ("attempt_id", "turn_index", "command_index")),
        ("consumptions", ("consumer_id", "message_id")),
        ("operations", ("operation_id",)),
        ("attempts", ("task_id", "generation")),
    ],
)
def test_schema_enforces_required_unique_keys(
    tmp_path: Path, table: str, columns: tuple[str, ...]
) -> None:
    path = tmp_path / "store.sqlite3"
    with SQLiteStore(path), closing(sqlite3.connect(path)) as connection:
        unique_columns = {
            tuple(
                row[2] for row in connection.execute(f"PRAGMA index_info('{index[1]}')")
            )
            for index in connection.execute(f"PRAGMA index_list('{table}')")
            if index[2] == 1
        }
        assert columns in unique_columns


@pytest.mark.parametrize("busy_timeout_ms", [0, -1, 30001, True])
def test_busy_timeout_requires_a_bounded_integer(
    tmp_path: Path, busy_timeout_ms: int
) -> None:
    with pytest.raises((StoreError, ValueError, TypeError)):
        SQLiteStore(tmp_path / "store.sqlite3", busy_timeout_ms=busy_timeout_ms)


def test_second_writer_handle_is_rejected_and_close_releases_lock(
    tmp_path: Path,
) -> None:
    path = tmp_path / "store.sqlite3"
    with SQLiteStore(path), pytest.raises(StoreError):
        SQLiteStore(path)
    with SQLiteStore(path):
        pass


def test_other_process_cannot_open_a_second_writer(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    script = """
import sys
from pathlib import Path
from macp.storage.sqlite_store import SQLiteStore, StoreError
try:
    with SQLiteStore(Path(sys.argv[1])):
        pass
except StoreError:
    raise SystemExit(0)
raise SystemExit(9)
"""
    with SQLiteStore(path):
        result = run_subprocess(script, path)
        assert result.returncode == 0, result.stderr


def test_writer_thread_is_enforced(tmp_path: Path) -> None:
    with SQLiteStore(tmp_path / "store.sqlite3") as store:

        def write_from_other_thread() -> None:
            with store.transaction():
                pass

        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(write_from_other_thread)
            with pytest.raises(StoreError):
                future.result(timeout=5)


def test_nested_transaction_is_rejected(tmp_path: Path) -> None:
    with (
        SQLiteStore(tmp_path / "store.sqlite3") as store,
        store.transaction(),
        pytest.raises(StoreError),
        store.transaction(),
    ):
        pass


def test_transaction_cannot_span_an_async_event_loop(tmp_path: Path) -> None:
    with SQLiteStore(tmp_path / "store.sqlite3") as store:

        async def attempt_async_transaction() -> None:
            with pytest.raises(StoreError), store.transaction():
                pass

        asyncio.run(attempt_async_transaction())


def test_atomic_command_persists_all_records_and_durable_turn(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    command = make_command(seed)
    with SQLiteStore(path) as store:
        assert admit(store, seed) == seed.intake
        start_attempt(store, seed)
        receipt = command.commit(store)
        assert receipt.operation_id == command.operation.identity.operation_id
        assert receipt.revision == 1
        assert receipt.event_ids == (command.event.event_id,)
        assert receipt.dispatch_ids == (command.outbox[0].dispatch_id,)
        assert store.get_task(seed.task.task_id) == command.task
        assert store.get_operation(receipt.operation_id) == command.operation
        assert store.list_outbox(seed.run.run_id) == command.outbox
        attempt = store.get_attempt(seed.attempt.attempt_id)
        assert attempt is not None and attempt.last_durable_turn == 0
        assert table_counts(
            path, "events", "messages", "operations", "outbox", "commits"
        ) == {
            "events": 1,
            "messages": 1,
            "operations": 1,
            "outbox": 1,
            "commits": 1,
        }
    with SQLiteStore(path) as reopened:
        assert reopened.get_task(seed.task.task_id) == command.task
        assert reopened.list_outbox(seed.run.run_id) == command.outbox


def test_exception_rolls_back_all_staged_records(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    command = make_command(seed)
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with (
            pytest.raises(RuntimeError, match="injected transaction failure"),
            store.transaction() as transaction,
        ):
            transaction.put_task(command.task, 0, seed.fence)
            transaction.put_operation(command.operation)
            transaction.append_event(command.event)
            transaction.put_message(command.message)
            transaction.enqueue(command.outbox[0])
            raise RuntimeError("injected transaction failure")
        assert store.get_task(seed.task.task_id) == seed.task
        assert store.get_operation(command.operation.identity.operation_id) is None
        assert store.list_outbox(seed.run.run_id) == ()
        assert all(
            value == 0
            for value in table_counts(path, "events", "messages", "operations").values()
        )


def test_caught_write_error_still_rolls_back_prior_mutation(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    command = make_command(seed)
    invalid = command.operation.model_copy(
        update={
            "identity": command.operation.identity.model_copy(
                update={"arguments_hash": "b" * 64}
            ),
        }
    )
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with pytest.raises(StoreError), store.transaction() as transaction:
            transaction.put_task(command.task, 0, seed.fence)
            with pytest.raises(ConflictError):
                transaction.put_operation(invalid)
        assert store.get_task(seed.task.task_id) == seed.task
        assert table_counts(path, "operations", "events", "outbox") == {
            "operations": 0,
            "events": 0,
            "outbox": 0,
        }


def test_deferred_foreign_key_failure_rolls_back_the_entire_command(
    tmp_path: Path,
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with closing(sqlite3.connect(path)) as connection:
            connection.executescript(
                "CREATE TABLE fk_probe (task_id TEXT REFERENCES tasks(task_id) "
                "DEFERRABLE INITIALLY DEFERRED); "
                "CREATE TRIGGER reject_command AFTER INSERT ON events BEGIN "
                "INSERT INTO fk_probe VALUES ('missing-task'); END;"
            )
        with pytest.raises(StoreError):
            make_command(seed).commit(store)
        assert store.get_task(seed.task.task_id) == seed.task
        assert all(
            value == 0
            for value in table_counts(
                path, "events", "messages", "operations", "outbox", "commits"
            ).values()
        )
        with closing(sqlite3.connect(path)) as connection:
            assert (
                connection.execute("SELECT COUNT(*) FROM fk_probe").fetchone()[0] == 0
            )


@pytest.mark.parametrize("state", ["succeeded", "cancelled", "waiting_for_tool"])
def test_illegal_task_transition_is_rejected(tmp_path: Path, state: str) -> None:
    seed = make_seed()
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        changed = seed.task.model_copy(update={"state": state, "revision": 1})
        with pytest.raises(InvalidTransitionError), store.transaction() as transaction:
            transaction.put_task(changed, 0, seed.fence)
        assert store.get_task(seed.task.task_id) == seed.task


@pytest.mark.parametrize(
    ("expected_revision", "new_revision"), [(1, 1), (0, 2), (0, 0)]
)
def test_task_updates_require_exact_compare_and_swap(
    tmp_path: Path, expected_revision: int, new_revision: int
) -> None:
    seed = make_seed()
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        changed = seed.task.model_copy(
            update={"state": "running", "revision": new_revision}
        )
        with pytest.raises(RevisionConflictError), store.transaction() as transaction:
            transaction.put_task(changed, expected_revision, seed.fence)
        assert store.get_task(seed.task.task_id) == seed.task


def test_immutable_task_binding_cannot_be_bypassed_by_reconstruction(
    tmp_path: Path,
) -> None:
    seed = make_seed()
    values = seed.task.model_dump(mode="python")
    values.update(assignee=entity_id("session", 99), revision=1, state="running")
    changed = Task.model_validate(values)
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_task(changed, 0, seed.fence)
        assert store.get_task(seed.task.task_id) == seed.task


def test_old_generation_cannot_write_after_restart(tmp_path: Path) -> None:
    seed = make_seed()
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        old_attempt = store.get_attempt(seed.attempt.attempt_id)
        assert old_attempt is not None
        next_task = seed.task.model_copy(
            update={"revision": 1, "current_generation": 1}
        )
        next_attempt = seed.attempt.model_copy(
            update={"attempt_id": entity_id("attempt", 1), "generation": 1}
        )
        next_fence = ExecutionFence(
            task_id=seed.task.task_id, attempt_id=next_attempt.attempt_id, generation=1
        )
        with store.transaction() as transaction:
            transaction.put_attempt(
                old_attempt.model_copy(
                    update={
                        "state": "ended",
                        "exit_reason": "host_restarted",
                    }
                ),
                seed.fence,
            )
            transaction.put_task(next_task, 0, seed.fence)
            transaction.put_attempt(next_attempt, next_fence)
        with pytest.raises(StaleGenerationError), store.transaction() as transaction:
            transaction.put_task(
                next_task.model_copy(update={"revision": 2, "state": "running"}),
                1,
                seed.fence,
            )
        with pytest.raises(StaleGenerationError), store.transaction() as transaction:
            transaction.record_turn(seed.fence, 1, message_decision(), ())
        assert store.get_task(seed.task.task_id) == next_task


def test_generation_cannot_replace_a_live_attempt(tmp_path: Path) -> None:
    seed = make_seed()
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with pytest.raises(StoreError), store.transaction() as transaction:
            transaction.put_task(
                seed.task.model_copy(
                    update={
                        "revision": 1,
                        "current_generation": 1,
                    }
                ),
                0,
                seed.fence,
            )
        assert store.get_task(seed.task.task_id) == seed.task


def test_expired_attempt_lease_is_not_permission_to_continue_or_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    seed = replace(
        seed,
        attempt=seed.attempt.model_copy(
            update={
                "lease_expires_at": NOW + timedelta(seconds=1),
            }
        ),
    )
    monkeypatch.setattr("macp.storage.sqlite_store._now", lambda: NOW)
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        monkeypatch.setattr(
            "macp.storage.sqlite_store._now", lambda: NOW + timedelta(seconds=2)
        )
        with pytest.raises(InvalidTransitionError), store.transaction() as transaction:
            transaction.record_turn(seed.fence, 1, message_decision(), ())
        with pytest.raises(StaleGenerationError), store.transaction() as transaction:
            transaction.put_task(
                seed.task.model_copy(
                    update={
                        "revision": 1,
                        "current_generation": 1,
                    }
                ),
                0,
                seed.fence,
            )
        assert store.get_task(seed.task.task_id) == seed.task
        attempt = store.get_attempt(seed.attempt.attempt_id)
        assert attempt is not None and attempt.state == "running"
        assert attempt.last_durable_turn == 0
        assert table_counts(path, "attempts", "turns") == {"attempts": 1, "turns": 1}


@pytest.mark.parametrize(
    "state", ["paused", "cancelling", "cancelled", "failed", "succeeded"]
)
@pytest.mark.parametrize("effect", ["operation", "turn", "enqueue", "delivery_claim"])
def test_inactive_task_rejects_fresh_execution_and_delivery(
    tmp_path: Path, state: str, effect: str
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    decision, command = make_execution_command(seed)
    fresh_operation = command.operation.model_copy(
        update={
            "identity": command.operation.identity.model_copy(
                update={
                    "operation_id": derive_operation_id(seed.attempt.attempt_id, 1, 0),
                    "turn_index": 1,
                }
            ),
        }
    )
    transitions = {
        "cancelled": ("cancelling", "cancelled"),
        "succeeded": ("validating", "succeeded"),
    }.get(state, (state,))
    with SQLiteStore(path, tool_argument_models={"fs.read": ReadArguments}) as store:
        admit(store, seed)
        start_attempt(store, seed, decision)
        command.commit(store)
        with store.transaction() as transaction:
            transaction.record_turn(seed.fence, 1, decision, ())
        current = command.task
        for target in transitions:
            updated = current.model_copy(
                update={"state": target, "revision": current.revision + 1}
            )
            with store.transaction() as transaction:
                transaction.put_task(updated, current.revision, seed.fence)
            current = updated
        with pytest.raises(InvalidTransitionError), store.transaction() as transaction:
            if effect == "operation":
                transaction.put_operation(fresh_operation)
            elif effect == "turn":
                transaction.record_turn(seed.fence, 2, decision, ())
            elif effect == "enqueue":
                transaction.enqueue(
                    command.outbox[0].model_copy(
                        update={
                            "dispatch_id": entity_id("dispatch", 1),
                        }
                    )
                )
            else:
                transaction.claim_delivery(
                    command.outbox[0].dispatch_id,
                    entity_id("host"),
                    NOW,
                    NOW + timedelta(seconds=5),
                )
        assert store.get_task(seed.task.task_id) == current
        assert store.list_outbox(seed.run.run_id) == command.outbox
        assert table_counts(path, "operations", "outbox") == {
            "operations": 1,
            "outbox": 1,
        }


class ReadArguments(ModelProposal):
    path: RelativePath


def make_execution_command(seed: Seed) -> tuple[TurnDecision, Command]:
    """Build a typed offline tool intent without dispatching the tool."""
    registry = {"fs.read": ReadArguments}
    context = DecisionContext(
        policy=OperationPolicy(
            version="mvp_policy_v1", enabled_operations=("call_tool",)
        ),
        run_policy_version="mvp_policy_v1",
        known_profile_ids=frozenset(),
        known_reference_ids=frozenset(),
        known_capabilities=frozenset({"fs.read"}),
        tool_argument_models=registry,
        tool_reference_validators={"fs.read": lambda arguments, known: True},
        authorize=lambda decision: True,
    )
    decision = TypeAdapter(TurnDecision).validate_json(
        '{"kind":"call_tool","args":{"tool_name":"fs.read","arguments":{"path":"notes.txt"}}}',
        context=context,
    )
    command = make_command(seed)
    identity = command.operation.identity.model_copy(
        update={
            "arguments_hash": canonical_arguments_hash(decision.args),
        }
    )
    operation = command.operation.model_copy(update={"identity": identity})
    request = ExecutionRequest(
        identity=identity,
        fence=seed.fence,
        run_id=seed.run.run_id,
        session_id=seed.session.session_id,
        grant_id=seed.grant.grant_id,
        tool_name="fs.read",
        arguments=ReadArguments(path="notes.txt"),
        snapshot=SnapshotRef(
            snapshot_id=entity_id("snapshot"),
            content_hash="b" * 64,
            revision="baseline_v1",
        ),
        deadline_at=DEADLINE,
        timeout_seconds=10,
        max_output_bytes=4096,
        max_workspace_bytes=4096,
    )
    item = command.outbox[0].model_copy(update={"kind": "execute", "payload": request})
    return decision, Command(command.task, operation, command.event, None, (item,))


def test_execution_outbox_restores_exact_registered_argument_type(
    tmp_path: Path,
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    decision, command = make_execution_command(seed)
    registry = {"fs.read": ReadArguments}
    with SQLiteStore(path, tool_argument_models=registry) as store:
        admit(store, seed)
        start_attempt(store, seed, decision)
        command.commit(store)
    with SQLiteStore(path, tool_argument_models=registry) as reopened:
        restored = reopened.list_outbox(seed.run.run_id)
        assert restored == command.outbox
        assert type(restored[0].payload.arguments) is ReadArguments
        with reopened.transaction() as transaction:
            claim = transaction.claim_delivery(
                restored[0].dispatch_id,
                entity_id("host"),
                NOW,
                NOW + timedelta(seconds=5),
            )
        assert claim is not None
    with SQLiteStore(path, tool_argument_models=registry) as claimed_store:
        claimed = claimed_store.list_outbox(seed.run.run_id)[0]
        assert claimed.state == "claimed"
        assert claimed.payload == command.outbox[0].payload
        assert type(claimed.payload.arguments) is ReadArguments
    with SQLiteStore(path) as missing_registry, pytest.raises(StoreError):
        missing_registry.list_outbox(seed.run.run_id)


@pytest.mark.parametrize("timestamp", [1893459600, "1893459600"])
def test_execution_recovery_never_coerces_numeric_timestamps(
    tmp_path: Path,
    timestamp: int | str,
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    decision, command = make_execution_command(seed)
    registry = {"fs.read": ReadArguments}
    with SQLiteStore(path, tool_argument_models=registry) as store:
        admit(store, seed)
        start_attempt(store, seed, decision)
        command.commit(store)
    with closing(sqlite3.connect(path)) as connection:
        data = json.loads(connection.execute("SELECT data FROM outbox").fetchone()[0])
        data["payload"]["deadline_at"] = timestamp
        connection.execute("UPDATE outbox SET data = ?", (json.dumps(data),))
        connection.commit()
    with (
        SQLiteStore(path, tool_argument_models=registry) as reopened,
        pytest.raises(StoreError),
    ):
        reopened.list_outbox(seed.run.run_id)


def test_unknown_usage_and_reservation_actuals_remain_null(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    reservation, usage = make_request_accounting(seed)
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(reservation)
            transaction.record_usage(usage)
            transaction.record_usage(usage)
        with store.transaction() as transaction:
            assert (
                transaction.get_reservation(reservation.reservation_id) == reservation
            )
    with closing(sqlite3.connect(path)) as connection:
        stored_usage = json.loads(
            connection.execute("SELECT data FROM usage").fetchone()[0]
        )
        stored_reservation = json.loads(
            connection.execute("SELECT data FROM reservations").fetchone()[0]
        )
    assert table_counts(path, "usage") == {"usage": 1}
    assert all(
        stored_usage[name] is None
        for name in (
            "input_tokens",
            "output_tokens",
            "total_tokens",
            "actual_cost",
            "duration_ms",
        )
    )
    assert all(
        stored_reservation[name] is None
        for name in (
            "actual_model_calls",
            "actual_tokens",
            "actual_cost",
        )
    )


@pytest.mark.parametrize(("calls", "tokens"), [(5, 400), (4, 401)])
def test_root_budget_overallocation_rolls_back_state_and_new_hold(
    tmp_path: Path, calls: int, tokens: int
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    reservation, _ = make_request_accounting(seed)
    first = reservation.model_copy(
        update={
            "reserved_maximum": BudgetRequest(max_model_calls=6, max_tokens=600),
        }
    )
    excess = reservation.model_copy(
        update={
            "reservation_id": entity_id("reservation", 1),
            "request_id": entity_id("request", 1),
            "reserved_maximum": BudgetRequest(max_model_calls=calls, max_tokens=tokens),
        }
    )
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(first)
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_task(
                seed.task.model_copy(update={"state": "running", "revision": 1}),
                0,
                seed.fence,
            )
            transaction.put_reservation(excess)
        assert store.get_task(seed.task.task_id) == seed.task
        assert table_counts(path, "reservations") == {"reservations": 1}
        with store.transaction() as transaction:
            assert transaction.get_reservation(first.reservation_id) == first
            assert transaction.get_reservation(excess.reservation_id) is None


@pytest.mark.parametrize("state", ["settled", "released"])
def test_unknown_usage_cannot_be_reconciled_as_fabricated_zero(
    tmp_path: Path, state: str
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    reservation, usage = make_request_accounting(seed)
    reconciled = NOW + timedelta(seconds=1)
    fabricated = reservation.model_copy(
        update={
            "state": state,
            "actual_model_calls": 0,
            "actual_tokens": 0,
            "reconciled_at": reconciled,
            "released_at": reconciled if state == "released" else None,
        }
    )
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(reservation)
            transaction.record_usage(usage)
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_reservation(fabricated)
        with store.transaction() as transaction:
            assert (
                transaction.get_reservation(reservation.reservation_id) == reservation
            )
        with closing(sqlite3.connect(path)) as connection:
            observed = Usage.model_validate_json(
                connection.execute("SELECT data FROM usage").fetchone()[0]
            )
        assert observed == usage
        assert observed.total_tokens is None


def test_cyclic_allocations_cannot_bypass_the_root_budget(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    reservation, _ = make_request_accounting(seed)
    first = reservation.model_copy(
        update={
            "kind": "child_allocation",
            "request_id": None,
            "parent_reservation_id": entity_id("reservation", 1),
            "reserved_maximum": BudgetRequest(max_model_calls=20, max_tokens=2000),
        }
    )
    second = first.model_copy(
        update={
            "reservation_id": entity_id("reservation", 1),
            "parent_reservation_id": first.reservation_id,
        }
    )
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_reservation(first)
            transaction.put_reservation(second)
        assert table_counts(path, "reservations") == {"reservations": 0}
