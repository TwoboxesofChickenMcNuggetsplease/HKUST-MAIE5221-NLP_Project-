"""Durable extension claims, membership boundaries and idempotent discussion."""

import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from macp.storage.sqlite_store import SQLiteStore
from macp.workspace.models import (
    CancelWorkItem,
    ClaimWorkItem,
    PostMessage,
    SubmitWorkItem,
)
from macp.workspace.store import (
    WorkspaceAuthorizationError,
    WorkspaceConflictError,
    WorkspaceStore,
)


@pytest.fixture
def workspace(tmp_path):
    path = tmp_path / "workspace.sqlite3"
    with SQLiteStore(path) as runtime, WorkspaceStore(path) as store:
        setup = store.bootstrap()
        yield path, runtime, store, setup


def submit(store, setup):
    member = setup.members[0]
    message = store.post(
        member,
        PostMessage(
            thread_id=setup.thread.thread_id,
            body="Repair the sum.",
            idempotency_key="message-1",
        ),
    )
    return store.submit(
        member,
        SubmitWorkItem(
            source_message_id=message.message_id,
            objective="Repair the sum.",
            idempotency_key="submit-1",
        ),
    )


def test_discussion_precedes_run_and_tokens_are_hash_only(workspace):
    path, _, store, setup = workspace
    assert len(set(setup.tokens.values())) == 2
    for member in setup.members:
        assert store.authenticate(setup.tokens[member.user_id]) == member
        store.post(
            member,
            PostMessage(
                thread_id=setup.thread.thread_id,
                body="/approve @Coder claim this",
                idempotency_key=f"post-{member.user_id}",
            ),
        )
    assert len(store.list_messages(setup.members[0], setup.thread.thread_id)) == 2
    assert store.list_items(setup.members[0], setup.workspace.workspace_id) == ()
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
        credentials = db.execute("SELECT digest FROM collab_credentials").fetchall()
    assert {item[0] for item in credentials} == {
        hashlib.sha256(token.encode()).hexdigest() for token in setup.tokens.values()
    }
    assert store.bootstrap().tokens == {}
    assert store.describe(setup.members[0]).tokens == {}
    with pytest.raises(WorkspaceAuthorizationError):
        store.authenticate("x" * 43)


def test_replayed_post_and_submit_return_same_record(workspace):
    _, _, store, setup = workspace
    item = submit(store, setup)
    assert submit(store, setup) == item
    assert len(store.list_items(setup.members[0], setup.workspace.workspace_id)) == 1
    assert len(store.list_messages(setup.members[1], setup.thread.thread_id)) == 1
    with pytest.raises(WorkspaceConflictError):
        store.post(
            setup.members[0],
            PostMessage(
                thread_id=setup.thread.thread_id,
                body="Changed",
                idempotency_key="message-1",
            ),
        )


def test_claim_is_one_atomic_owner_and_fixed_budget(workspace):
    path, _, store, setup = workspace
    item = submit(store, setup)
    request = ClaimWorkItem(
        work_item_id=item.work_item_id, expected_revision=1, idempotency_key="claim-1"
    )
    first = store.claim(setup.members[0], request)
    assert store.claim(setup.members[0], request) == first
    assert first.deadline_at == store.command(first.command_id).deadline_at
    assert store.work_item(item.work_item_id).owner_id == setup.members[0].user_id
    with pytest.raises(WorkspaceConflictError):
        store.claim(setup.members[1], request)
    with pytest.raises(WorkspaceConflictError):
        store.claim(
            setup.members[0], request.model_copy(update={"deadline_seconds": 300})
        )
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM collab_commands").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM collab_assignments").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


def test_two_simultaneous_claims_have_one_winner(workspace):
    path, _, store, setup = workspace
    item = submit(store, setup)
    barrier = Barrier(2)

    def compete(member):
        with WorkspaceStore(path) as contender:
            barrier.wait(timeout=10)
            try:
                return contender.claim(
                    member,
                    ClaimWorkItem(
                        work_item_id=item.work_item_id,
                        expected_revision=1,
                        idempotency_key=f"claim-{member.user_id}",
                    ),
                )
            except WorkspaceConflictError:
                return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        winners = tuple(workers.map(compete, setup.members))
    assert sum(winner is not None for winner in winners) == 1
    winner = next(winner for winner in winners if winner is not None)
    assert store.work_item(item.work_item_id).owner_id == winner.actor_id
    assert len(store.pending_commands()) == 1


def test_private_thread_denial_and_join_does_not_release_history(workspace):
    _, _, store, setup = workspace
    alice, bob = setup.members
    thread = store.create_thread(alice, "Restricted")
    old = store.post(
        alice,
        PostMessage(
            thread_id=thread.thread_id,
            body="Private old content",
            idempotency_key="private-1",
        ),
    )
    with pytest.raises(WorkspaceAuthorizationError):
        store.list_messages(bob, thread.thread_id)
    assert all(
        event.thread_id != thread.thread_id
        for event in store.list_events(bob, bob.workspace_id)["events"]
    )
    store.set_thread_member(alice, thread.thread_id, bob.user_id, True)
    assert store.list_messages(bob, thread.thread_id) == ()
    with pytest.raises(WorkspaceAuthorizationError):
        store.submit(
            bob,
            SubmitWorkItem(
                source_message_id=old.message_id,
                objective="Steal",
                idempotency_key="steal",
            ),
        )
    with pytest.raises(WorkspaceAuthorizationError):
        store.post(
            bob,
            PostMessage(
                thread_id=thread.thread_id,
                body="Reply",
                reply_to=old.message_id,
                idempotency_key="reply",
            ),
        )
    new = store.post(
        bob,
        PostMessage(
            thread_id=thread.thread_id,
            body="New shared content",
            idempotency_key="private-2",
        ),
    )
    assert store.list_messages(bob, thread.thread_id) == (new,)


def test_revocation_rechecked_for_existing_identity_and_commands(workspace):
    _, _, store, setup = workspace
    item = submit(store, setup)
    command = store.claim(
        setup.members[1],
        ClaimWorkItem(
            work_item_id=item.work_item_id, expected_revision=1, idempotency_key="claim"
        ),
    )
    assert store.authorize_command(command.command_id)
    store.set_member_enabled(setup.members[0], setup.members[1].user_id, False)
    assert not store.authorize_command(command.command_id)
    with pytest.raises(WorkspaceAuthorizationError):
        store.list_items(setup.members[1], setup.workspace.workspace_id)
    with pytest.raises(WorkspaceAuthorizationError):
        store.authenticate(setup.tokens[setup.members[1].user_id])


def test_cancel_blocks_dispatch_and_does_not_invent_cleanup(workspace):
    _, _, store, setup = workspace
    item = submit(store, setup)
    command = store.claim(
        setup.members[0],
        ClaimWorkItem(
            work_item_id=item.work_item_id, expected_revision=1, idempotency_key="claim"
        ),
    )
    request = CancelWorkItem(
        work_item_id=item.work_item_id, expected_revision=2, idempotency_key="cancel"
    )
    cancelled = store.cancel(setup.members[0], request)
    assert store.cancel(setup.members[0], request) == cancelled
    assert not store.authorize_command(command.command_id)
    assert cancelled.cleanup_status == "pending"
    assert cancelled.delivery_state == "in_progress"
    assert store.pending_commands() == ()
    assert store.command(command.command_id).state == "cancelled"


def test_polling_backfills_without_duplicate_events(workspace):
    _, _, store, setup = workspace
    submit(store, setup)
    first = store.list_events(setup.members[0], setup.workspace.workspace_id, limit=1)
    second = store.list_events(
        setup.members[0],
        setup.workspace.workspace_id,
        after=first["next_cursor"],
        limit=1,
    )
    assert len(first["events"]) == len(second["events"]) == 1
    assert first["events"][0].event_id != second["events"][0].event_id
    assert second["next_cursor"] > first["next_cursor"]
    assert (
        store.list_events(
            setup.members[0], setup.workspace.workspace_id, after=second["next_cursor"]
        )["events"]
        == ()
    )


def test_extension_migration_does_not_alter_v1(workspace):
    path, runtime, store, _ = workspace
    with sqlite3.connect(path) as db:
        v1 = tuple(
            db.execute(
                "SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'collab_%' ORDER BY name"
            )
        )
    store.close()
    with WorkspaceStore(runtime.path) as reopened:
        assert reopened.bootstrap().tokens == {}
    with sqlite3.connect(path) as db:
        after = tuple(
            db.execute(
                "SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'collab_%' ORDER BY name"
            )
        )
        assert v1 == after
        from macp.workspace.store import _SCHEMA_HASH, _START_SCHEMA_HASH

        assert tuple(db.execute("SELECT * FROM collab_schema_migrations ORDER BY version")) == (
            (1, _SCHEMA_HASH), (2, _START_SCHEMA_HASH),
        )
