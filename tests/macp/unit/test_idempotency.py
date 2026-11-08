"""Durable replay and at-least-once delivery checks using isolated SQLite files."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from test_store import (
    NOW,
    admit,
    entity_id,
    make_command,
    make_request_accounting,
    make_seed,
    message_decision,
    run_subprocess,
    start_attempt,
    table_counts,
)

from macp.contracts.handoff import OperationObservation
from macp.contracts.ports import ConsumptionReceipt
from macp.storage.sqlite_store import (
    ConflictError,
    InvalidTransitionError,
    SQLiteStore,
    StoreError,
    canonical_arguments_hash,
)


def test_repeated_client_request_reuses_original_graph(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    fresh_proposal = make_seed(1)
    with SQLiteStore(path) as store:
        original = admit(store, seed)
        replay = admit(store, fresh_proposal, external_event_id="event-2")
        assert replay == original
        assert store.get_task(fresh_proposal.task.task_id) is None
        assert table_counts(path, "runs", "tasks", "sessions", "grants", "intake") == {
            "runs": 1,
            "tasks": 1,
            "sessions": 1,
            "grants": 1,
            "intake": 1,
        }


def test_external_event_replay_reuses_original_intake(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    fresh_proposal = make_seed(1)
    with SQLiteStore(path) as store:
        original = admit(store, seed)
        assert admit(store, fresh_proposal) == original
        assert table_counts(path, "runs", "tasks", "ingress") == {
            "runs": 1,
            "tasks": 1,
            "ingress": 1,
        }


def test_external_event_cannot_be_rebound_to_another_client_request(
    tmp_path: Path,
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    alternate_key = make_seed(1, client_request_id="request-2")
    with SQLiteStore(path) as store:
        admit(store, seed)
        with pytest.raises(ConflictError):
            admit(store, alternate_key)
        assert table_counts(path, "runs", "tasks", "ingress") == {
            "runs": 1,
            "tasks": 1,
            "ingress": 1,
        }


@pytest.mark.parametrize("same_external_event", [False, True])
def test_intake_replay_rejects_changed_request_hash(
    tmp_path: Path, same_external_event: bool
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    different = make_seed(1)
    different = replace(
        different, intake=different.intake.model_copy(update={"request_hash": "b" * 64})
    )
    with SQLiteStore(path) as store:
        admit(store, seed)
        with pytest.raises(ConflictError):
            admit(
                store,
                different,
                external_event_id="event-1" if same_external_event else "event-2",
            )
        assert table_counts(path, "runs", "tasks", "intake", "ingress") == {
            "runs": 1,
            "tasks": 1,
            "intake": 1,
            "ingress": 1,
        }


def test_committed_command_replay_returns_same_receipt(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    command = make_command(seed)
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        receipt = command.commit(store)
        assert command.commit(store) == receipt
    with SQLiteStore(path) as reopened:
        assert command.commit(reopened) == receipt
        assert reopened.get_task(seed.task.task_id).revision == 1
        assert table_counts(
            path, "operations", "events", "messages", "outbox", "commits"
        ) == {
            "operations": 1,
            "events": 1,
            "messages": 1,
            "outbox": 1,
            "commits": 1,
        }


def test_operation_identity_rejects_changed_argument_fingerprint(
    tmp_path: Path,
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    command = make_command(seed)
    altered = command.operation.model_copy(
        update={
            "identity": command.operation.identity.model_copy(
                update={"arguments_hash": "b" * 64}
            ),
        }
    )
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        command.commit(store)
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_operation(altered)
        assert (
            store.get_operation(command.operation.identity.operation_id)
            == command.operation
        )


def test_operation_fingerprint_must_match_its_durable_turn(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    command = make_command(seed)
    altered = command.operation.model_copy(
        update={
            "identity": command.operation.identity.model_copy(
                update={"arguments_hash": "b" * 64}
            ),
        }
    )
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_operation(altered)
        assert table_counts(path, "operations") == {"operations": 0}


def test_identical_operation_replay_returns_old_receipt_without_effects(
    tmp_path: Path,
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    command = make_command(seed)
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        command.commit(store)
        before = table_counts(path, "operations", "events", "outbox", "commits")
        with store.transaction() as transaction:
            assert transaction.put_operation(command.operation) == command.operation
            assert transaction.put_operation(command.operation) == command.operation
        assert table_counts(path, "operations", "events", "outbox", "commits") == before
        assert store.list_outbox(seed.run.run_id) == command.outbox
        assert store.get_task(seed.task.task_id) == command.task


def test_operation_completion_is_durable_and_terminal_result_is_immutable(
    tmp_path: Path,
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    command = make_command(seed)
    running = command.operation.model_copy(
        update={"state": "running", "job_id": entity_id("job")}
    )
    result = OperationObservation(
        operation_id=command.operation.identity.operation_id,
        ok=True,
        error_code=None,
        stdout="Observed completion.",
        stderr="",
        exit_code=0,
        timed_out=False,
        duration_ms=2,
    )
    completed = running.model_copy(update={"state": "completed", "result": result})
    conflicting = completed.model_copy(
        update={
            "result": result.model_copy(update={"stdout": "A different observation."}),
        }
    )
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        original_commit = command.commit(store)
        with store.transaction() as transaction:
            assert transaction.put_operation(running) == running
        with store.transaction() as transaction:
            assert transaction.put_operation(completed) == completed
    with SQLiteStore(path) as reopened:
        assert reopened.get_operation(completed.identity.operation_id) == completed
        with reopened.transaction() as transaction:
            assert transaction.put_operation(command.operation) == completed
            assert transaction.put_operation(completed) == completed
        with pytest.raises(ConflictError), reopened.transaction() as transaction:
            transaction.put_operation(conflicting)
        assert command.commit(reopened) == original_commit
        assert reopened.get_operation(completed.identity.operation_id) == completed
        assert table_counts(path, "operations", "outbox", "commits") == {
            "operations": 1,
            "outbox": 1,
            "commits": 1,
        }


def test_request_identity_cannot_acquire_a_second_reservation(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    reservation, _ = make_request_accounting(seed)
    duplicate = reservation.model_copy(
        update={"reservation_id": entity_id("reservation", 1)}
    )
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(reservation)
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_reservation(duplicate)
        assert table_counts(path, "reservations") == {"reservations": 1}
        with store.transaction() as transaction:
            assert (
                transaction.get_reservation(reservation.reservation_id) == reservation
            )
            assert transaction.get_reservation(duplicate.reservation_id) is None


def test_canonical_fingerprint_ignores_mapping_key_order() -> None:
    first = {"kind": "send_message", "args": {"body": "Ready.", "recipients": []}}
    second = {"args": {"recipients": [], "body": "Ready."}, "kind": "send_message"}
    changed = {"args": {"recipients": [], "body": "Changed."}, "kind": "send_message"}
    assert canonical_arguments_hash(first) == canonical_arguments_hash(second)
    assert canonical_arguments_hash(first) != canonical_arguments_hash(changed)


def test_commit_replay_rejects_changed_command_even_with_same_operation(
    tmp_path: Path,
) -> None:
    seed = make_seed()
    command = make_command(seed)
    altered = replace(
        command,
        event=command.event.model_copy(update={"safe_summary": "Different event."}),
    )
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        command.commit(store)
        with pytest.raises(ConflictError):
            altered.commit(store)
        assert store.get_task(seed.task.task_id) == command.task


def test_turn_replay_is_idempotent_but_different_decision_fails(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.record_turn(seed.fence, 0, message_decision(), ())
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.record_turn(seed.fence, 0, message_decision("Changed."), ())
        assert table_counts(path, "turns") == {"turns": 1}
        assert store.get_attempt(seed.attempt.attempt_id).last_durable_turn == 0


def test_task_generation_has_one_attempt(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    another = seed.attempt.model_copy(update={"attempt_id": entity_id("attempt", 99)})
    another_fence = seed.fence.model_copy(update={"attempt_id": another.attempt_id})
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with pytest.raises(StoreError), store.transaction() as transaction:
            transaction.put_attempt(another, another_fence)
        assert table_counts(path, "attempts") == {"attempts": 1}


def test_crash_after_commit_before_dispatch_recovers_one_pending_intent(
    tmp_path: Path,
) -> None:
    """Test durable intent and consumer state, not exactly-once external effects."""
    path = tmp_path / "crashed.sqlite3"
    script = """
import os
import sys
from pathlib import Path
from test_store import SQLiteStore, admit, make_seed, make_command, start_attempt
seed = make_seed()
store = SQLiteStore(Path(sys.argv[1]))
admit(store, seed)
start_attempt(store, seed)
make_command(seed).commit(store)
os._exit(23)
"""
    result = run_subprocess(script, path)
    assert result.returncode == 23, result.stderr
    seed = make_seed()
    command = make_command(seed)
    with SQLiteStore(path) as recovered:
        pending = recovered.list_outbox(seed.run.run_id)
        assert pending == command.outbox
        assert pending[0].state == "pending"
        replay_receipt = command.commit(recovered)
        assert replay_receipt.dispatch_ids == (pending[0].dispatch_id,)
        assert table_counts(path, "operations", "outbox", "commits") == {
            "operations": 1,
            "outbox": 1,
            "commits": 1,
        }
        receipt = ConsumptionReceipt(
            consumer_id=seed.run.owner_id,
            message_id=command.message.message_id,
            consumed_at=NOW,
        )
        with recovered.transaction() as transaction:
            assert transaction.record_consumption(receipt) is True
            current = transaction.get_task(seed.task.task_id)
            assert current is not None
            transaction.put_task(
                current.model_copy(
                    update={
                        "state": "waiting_for_message",
                        "revision": 2,
                    }
                ),
                1,
                seed.fence,
            )
    with SQLiteStore(path) as reopened:
        with reopened.transaction() as transaction:
            assert transaction.record_consumption(receipt) is False
        assert reopened.get_task(seed.task.task_id).revision == 2
        assert table_counts(path, "consumptions") == {"consumptions": 1}


def test_consumption_and_state_effect_roll_back_together(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    command = make_command(seed)
    receipt = ConsumptionReceipt(
        consumer_id=seed.run.owner_id,
        message_id=command.message.message_id,
        consumed_at=NOW,
    )
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        command.commit(store)
        with (
            pytest.raises(RuntimeError, match="crash before commit"),
            store.transaction() as transaction,
        ):
            assert transaction.record_consumption(receipt) is True
            transaction.put_task(
                command.task.model_copy(
                    update={
                        "state": "waiting_for_message",
                        "revision": 2,
                    }
                ),
                1,
                seed.fence,
            )
            raise RuntimeError("crash before commit")
        assert table_counts(path, "consumptions") == {"consumptions": 0}
        assert store.get_task(seed.task.task_id) == command.task
        with store.transaction() as transaction:
            assert transaction.record_consumption(receipt) is True


@pytest.mark.parametrize("gate", ["paused", "cancelling", "cancelled", "revoked"])
def test_fresh_notification_cannot_reuse_an_operation_after_authority_stops(
    tmp_path: Path, gate: str
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    command = make_command(seed)
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        command.commit(store)
        current = command.task
        if gate == "revoked":
            with store.transaction() as transaction:
                transaction.put_grant(
                    seed.grant.model_copy(
                        update={
                            "revocation_state": "revoked",
                            "revoked_at": NOW,
                        }
                    )
                )
        else:
            transitions = (
                ("cancelling", "cancelled") if gate == "cancelled" else (gate,)
            )
            for target in transitions:
                updated = current.model_copy(
                    update={
                        "state": target,
                        "revision": current.revision + 1,
                    }
                )
                with store.transaction() as transaction:
                    transaction.put_task(updated, current.revision, seed.fence)
                current = updated
        fresh_event = command.event.model_copy(
            update={
                "event_id": entity_id("event", 1),
                "sequence": 2,
                "aggregate_revision": current.revision,
            }
        )
        fresh_message = command.message.model_copy(
            update={
                "message_id": entity_id("message", 1),
                "channel_sequence": 2,
                "body": "Unrelated publication after authority stopped.",
            }
        )
        fresh_dispatch = command.outbox[0].model_copy(
            update={
                "dispatch_id": entity_id("dispatch", 1),
                "event_id": fresh_event.event_id,
                "payload": fresh_message,
            }
        )
        before = table_counts(path, "operations", "events", "messages", "outbox")
        with pytest.raises(InvalidTransitionError), store.transaction() as transaction:
            assert transaction.put_operation(command.operation) == command.operation
            transaction.append_event(fresh_event)
            transaction.put_message(fresh_message)
            transaction.enqueue(fresh_dispatch)
        assert (
            table_counts(path, "operations", "events", "messages", "outbox") == before
        )
        assert store.get_task(seed.task.task_id) == current
        assert store.list_outbox(seed.run.run_id) == command.outbox


def test_final_notification_commits_with_its_terminal_transition_and_event(
    tmp_path: Path,
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    command = make_command(seed)
    observed = OperationObservation(
        operation_id=command.operation.identity.operation_id,
        ok=True,
        error_code=None,
        stdout="Observed completion.",
        stderr="",
        exit_code=0,
        timed_out=False,
        duration_ms=2,
    )
    completed = command.operation.model_copy(
        update={"state": "completed", "result": observed}
    )
    validating = command.task.model_copy(update={"state": "validating", "revision": 2})
    terminal = validating.model_copy(update={"state": "succeeded", "revision": 3})
    final_event = command.event.model_copy(
        update={
            "event_id": entity_id("event", 1),
            "sequence": 2,
            "aggregate_revision": terminal.revision,
            "event_type": "task_succeeded",
        }
    )
    final_message = command.message.model_copy(
        update={
            "message_id": entity_id("message", 1),
            "channel_sequence": 2,
            "body": "The host accepted the completed task.",
        }
    )
    final_dispatch = command.outbox[0].model_copy(
        update={
            "dispatch_id": entity_id("dispatch", 1),
            "event_id": final_event.event_id,
            "payload": final_message,
        }
    )
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        command.commit(store)
        with store.transaction() as transaction:
            transaction.put_operation(completed)
            transaction.put_task(validating, command.task.revision, seed.fence)
        with store.transaction() as transaction:
            transaction.put_task(terminal, validating.revision, seed.fence)
            assert transaction.put_operation(completed) == completed
            transaction.append_event(final_event)
            transaction.put_message(final_message)
            transaction.enqueue(final_dispatch)
        assert store.get_task(seed.task.task_id) == terminal
        assert table_counts(path, "operations", "events", "messages", "outbox") == {
            "operations": 1,
            "events": 2,
            "messages": 2,
            "outbox": 2,
        }
    with SQLiteStore(path) as reopened:
        assert reopened.list_outbox(seed.run.run_id) == (
            *command.outbox,
            final_dispatch,
        )
        with reopened.transaction() as transaction:
            claim = transaction.claim_delivery(
                final_dispatch.dispatch_id,
                entity_id("host"),
                NOW,
                NOW + timedelta(seconds=5),
            )
        assert claim is not None
        with reopened.transaction() as transaction:
            transaction.mark_delivered(claim, NOW + timedelta(seconds=1))
        delivered = reopened.list_outbox(seed.run.run_id)[1]
        assert delivered.state == "delivered"
        assert delivered.payload == final_message
        assert reopened.get_task(seed.task.task_id) == terminal


@pytest.mark.parametrize("state", ["succeeded", "failed", "cancelled"])
def test_committed_notification_remains_deliverable_after_sender_finishes(
    tmp_path: Path, state: str
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    command = make_command(seed)
    transitions = {
        "succeeded": ("validating", "succeeded"),
        "failed": ("failed",),
        "cancelled": ("cancelling", "cancelled"),
    }[state]
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        command.commit(store)
        current = command.task
        for target in transitions:
            updated = current.model_copy(
                update={"state": target, "revision": current.revision + 1}
            )
            with store.transaction() as transaction:
                transaction.put_task(updated, current.revision, seed.fence)
            current = updated
        attempt = store.get_attempt(seed.attempt.attempt_id)
        assert attempt is not None
        reason = "completed" if state == "succeeded" else state
        with store.transaction() as transaction:
            transaction.put_attempt(
                attempt.model_copy(update={"state": "ended", "exit_reason": reason}),
                seed.fence,
            )
        with store.transaction() as transaction:
            claim = transaction.claim_delivery(
                command.outbox[0].dispatch_id,
                entity_id("host"),
                NOW,
                NOW + timedelta(seconds=5),
            )
        assert claim is not None
        with store.transaction() as transaction:
            transaction.mark_delivered(claim, NOW + timedelta(seconds=1))
        delivered = store.list_outbox(seed.run.run_id)[0]
        assert delivered.state == "delivered"
        assert delivered.payload == command.message
        assert store.get_task(seed.task.task_id) == current


def test_expired_delivery_owner_cannot_acknowledge_new_claim(tmp_path: Path) -> None:
    seed = make_seed()
    command = make_command(seed)
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        command.commit(store)
        dispatch_id = command.outbox[0].dispatch_id
        with store.transaction() as transaction:
            old = transaction.claim_delivery(
                dispatch_id, entity_id("host"), NOW, NOW + timedelta(seconds=1)
            )
        assert old is not None
        with store.transaction() as transaction:
            assert (
                transaction.claim_delivery(
                    dispatch_id, entity_id("host", 1), NOW, NOW + timedelta(seconds=5)
                )
                is None
            )
        later = NOW + timedelta(seconds=2)
        with store.transaction() as transaction:
            new = transaction.claim_delivery(
                dispatch_id, entity_id("host", 1), later, later + timedelta(seconds=5)
            )
        assert new is not None and new.claim_revision > old.claim_revision
        with pytest.raises(StoreError), store.transaction() as transaction:
            transaction.mark_delivered(old, later)
        with store.transaction() as transaction:
            transaction.mark_delivered(new, later)
        assert store.list_outbox(seed.run.run_id)[0].state == "delivered"
