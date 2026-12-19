"""Adversarial store-only checks; synthetic bindings are not runtime evidence."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from pydantic import ValidationError

from macp.workspace.models import (
    CancelWorkItem,
    ClaimWorkItem,
    ExecutionBinding,
    PostMessage,
    SubmitWorkItem,
)
from macp.workspace.store import (
    WorkspaceAuthorizationError,
    WorkspaceConflictError,
    WorkspaceStore,
    new_id,
)


@pytest.fixture
def claimed_workspace(tmp_path):
    path = tmp_path / "security.sqlite3"
    with WorkspaceStore(path) as store:
        setup = store.bootstrap()
        alice, bob = setup.members
        post = PostMessage(
            thread_id=setup.thread.thread_id, body="Repair the calculator.",
            idempotency_key="security-post",
        )
        message = store.post(alice, post)
        submission = SubmitWorkItem(
            source_message_id=message.message_id, objective="Repair the calculator.",
            idempotency_key="security-submit",
        )
        item = store.submit(alice, submission)
        claim = ClaimWorkItem(
            work_item_id=item.work_item_id, expected_revision=item.revision,
            idempotency_key="security-claim",
        )
        command = store.claim(bob, claim)
        binding = ExecutionBinding(
            binding_id=new_id("binding"), workspace_id=item.workspace_id,
            work_item_id=item.work_item_id, command_id=command.command_id,
            teammate_id=item.teammate_id, claim_revision=command.claim_revision,
            input_revision=command.input_revision, intake_key=command.intake_key,
            run_id=new_id("run"), root_task_id=new_id("task"), task_id=new_id("task"),
            session_id=new_id("session"), agent_id=new_id("agent"),
            grant_id=new_id("grant"), attempt_id=new_id("attempt"),
        )
        store.bind(command.command_id, binding)
        yield path, store, setup, item, command, binding, post, submission, claim


def test_projection_receipt_replay_is_immutable_and_atomic(claimed_workspace):
    _, store, setup, item, _, binding, *_ = claimed_workspace
    payload = {"summary": "Captured failure", "checks": [{"passed": False}]}
    assert store.project(binding, "source-one", "execution_observed", payload, execution_outcome="failed")
    snapshot = store.get_item(setup.members[0], item.work_item_id)
    events = store.list_events(setup.members[0], item.workspace_id)
    assert not store.project(binding, "source-one", "execution_observed", payload, execution_outcome="failed")
    assert store.get_item(setup.members[0], item.work_item_id) == snapshot
    assert store.list_events(setup.members[0], item.workspace_id) == events
    with pytest.raises(WorkspaceConflictError):
        store.project(binding, "source-one", "execution_observed", payload, execution_outcome="succeeded")
    assert store.get_item(setup.members[0], item.work_item_id) == snapshot
    assert store.list_events(setup.members[0], item.workspace_id) == events
    payload["checks"][0]["passed"] = True
    assert store.list_events(setup.members[0], item.workspace_id)["events"][-1].payload["checks"] == [{"passed": False}]


def test_competing_projection_consumers_create_one_receipt(claimed_workspace):
    path, store, setup, item, _, binding, *_ = claimed_workspace
    barrier = Barrier(2)
    before = store.get_item(setup.members[0], item.work_item_id)

    def project_once(_):
        with WorkspaceStore(path) as consumer:
            barrier.wait(timeout=10)
            return consumer.project(binding, "source-race", "execution_observed", {"outcome": "failed"}, execution_outcome="failed")

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(project_once, range(2))) == [False, True]
    events = store.list_events(setup.members[0], item.workspace_id)["events"]
    assert sum(event.kind == "execution_observed" for event in events) == 1
    assert store.get_item(setup.members[0], item.work_item_id).revision == before.revision + 1


def test_message_projection_does_not_erase_recorded_waiting_state(claimed_workspace):
    _, store, setup, item, _, binding, *_ = claimed_workspace
    store.project(
        binding, "waiting-state", "runtime_state", {"state": "waiting_for_human"},
        execution_outcome="waiting_for_human", waiting_reason="waiting_for_human",
    )
    store.project(binding, "late-message", "runtime_message", {"body": "Question"})
    current = store.get_item(setup.members[0], item.work_item_id)
    assert current.waiting_reason == "waiting_for_human"
    assert current.execution_outcome == "waiting_for_human"
    assert not store.project(
        binding, "waiting-state", "runtime_state", {"state": "waiting_for_human"},
        execution_outcome="waiting_for_human", waiting_reason="waiting_for_human",
    )
    assert store.get_item(setup.members[0], item.work_item_id).waiting_reason == "waiting_for_human"


@pytest.mark.parametrize("field,prefix", [
    ("binding_id", "binding"), ("run_id", "run"), ("root_task_id", "task"),
    ("task_id", "task"), ("agent_id", "agent"), ("session_id", "session"),
    ("grant_id", "grant"), ("attempt_id", "attempt"),
])
def test_forged_binding_cannot_project(claimed_workspace, field, prefix):
    _, store, setup, item, _, binding, *_ = claimed_workspace
    forged = binding.model_copy(update={field: new_id(prefix)})
    before = store.get_item(setup.members[0], item.work_item_id)
    with pytest.raises(WorkspaceAuthorizationError):
        store.project(forged, "source-forged", "execution_observed", {})
    assert store.get_item(setup.members[0], item.work_item_id) == before


def test_expired_dispatch_still_projects_captured_timeout(claimed_workspace, monkeypatch):
    _, store, setup, item, command, binding, *_ = claimed_workspace
    monkeypatch.setattr("macp.workspace.store.utc_now", lambda: command.deadline_at + timedelta(seconds=1))
    assert not store.authorize_command(command.command_id)
    assert store.authorize_command(command.command_id, for_dispatch=False)
    assert store.project(binding, "source-timeout", "execution_observed", {"reason": "deadline"}, execution_outcome="timed_out", waiting_reason="deadline_exhausted")
    observed = store.get_item(setup.members[0], item.work_item_id)
    assert observed.execution_outcome == "timed_out"
    assert observed.waiting_reason == "deadline_exhausted"
    assert observed.delivery_state != "done"


@pytest.mark.parametrize("revoke", ["workspace", "thread"])
def test_revocation_stops_projection_and_read_even_with_cached_member(claimed_workspace, revoke):
    _, store, setup, item, command, binding, *_ = claimed_workspace
    alice, bob = setup.members
    if revoke == "workspace":
        store.set_member_enabled(alice, bob.user_id, False)
    else:
        store.set_thread_member(alice, setup.thread.thread_id, bob.user_id, False)
    before = store.get_item(alice, item.work_item_id)
    assert not store.authorize_command(command.command_id, for_dispatch=False)
    with pytest.raises(WorkspaceAuthorizationError):
        store.project(binding, "source-revoked", "execution_observed", {})
    with pytest.raises(WorkspaceAuthorizationError):
        store.get_item(bob, item.work_item_id)
    with pytest.raises(WorkspaceAuthorizationError):
        store.list_messages(bob, setup.thread.thread_id)
    assert store.get_item(alice, item.work_item_id) == before


def test_cancel_rejects_late_projection_and_replay(claimed_workspace):
    _, store, setup, item, _, binding, *_ = claimed_workspace
    alice, bob = setup.members
    assert store.project(binding, "source-before-cancel", "execution_observed", {})
    current = store.get_item(bob, item.work_item_id)
    cancelled = store.cancel(bob, CancelWorkItem(work_item_id=item.work_item_id, expected_revision=current.revision, idempotency_key="security-cancel"))
    for source in ("source-before-cancel", "source-late"):
        with pytest.raises(WorkspaceAuthorizationError):
            store.project(binding, source, "execution_observed", {})
    assert store.get_item(alice, item.work_item_id) == cancelled
    assert cancelled.cleanup_status == "pending"
    assert cancelled.delivery_state != "closed"
    assert cancelled.delivery_state != "done"


def test_rejoining_cannot_replay_historical_requests_or_claims(claimed_workspace):
    _, store, setup, item, command, _, _, _, claim = claimed_workspace
    alice, bob = setup.members
    old_post = PostMessage(thread_id=setup.thread.thread_id, body="Bob's old reply", idempotency_key="bob-old")
    old_message = store.post(bob, old_post)
    store.set_thread_member(alice, setup.thread.thread_id, bob.user_id, False)
    store.set_thread_member(alice, setup.thread.thread_id, bob.user_id, True)
    assert store.list_messages(bob, setup.thread.thread_id) == ()
    assert store.list_items(bob, item.workspace_id) == ()
    assert store.list_events(bob, item.workspace_id)["events"] == ()
    assert not store.authorize_command(command.command_id)
    with pytest.raises(WorkspaceAuthorizationError):
        store.post(bob, old_post)
    with pytest.raises(WorkspaceAuthorizationError):
        store.claim(bob, claim)
    with pytest.raises(WorkspaceAuthorizationError):
        store.submit(bob, SubmitWorkItem(source_message_id=old_message.message_id, objective="Use old private history", idempotency_key="history-submit"))
    shared = store.post(alice, PostMessage(thread_id=setup.thread.thread_id, body="Visible after rejoin", idempotency_key="fresh-post"))
    assert store.list_messages(bob, setup.thread.thread_id) == (shared,)


def test_new_member_cannot_poll_new_projection_of_restricted_old_item(claimed_workspace):
    _, store, setup, _, _, template_binding, *_ = claimed_workspace
    alice, bob = setup.members
    thread = store.create_thread(alice, "Restricted source")
    message = store.post(alice, PostMessage(thread_id=thread.thread_id, body="Private old source", idempotency_key="restricted-post"))
    item = store.submit(alice, SubmitWorkItem(source_message_id=message.message_id, objective="Private repair", idempotency_key="restricted-submit"))
    command = store.claim(alice, ClaimWorkItem(work_item_id=item.work_item_id, expected_revision=1, idempotency_key="restricted-claim"))
    binding = template_binding.model_copy(update={
        "binding_id": new_id("binding"), "work_item_id": item.work_item_id,
        "command_id": command.command_id, "intake_key": command.intake_key,
        "run_id": new_id("run"), "root_task_id": new_id("task"),
        "task_id": new_id("task"), "session_id": new_id("session"),
        "agent_id": new_id("agent"), "grant_id": new_id("grant"),
        "attempt_id": new_id("attempt"),
    })
    store.bind(command.command_id, binding)
    before_join = store.list_events(bob, item.workspace_id)["next_cursor"]
    store.set_thread_member(alice, thread.thread_id, bob.user_id, True)
    assert store.authorize_command(binding.command_id)
    assert store.project(binding, "old-item-result", "execution_observed", {"restricted_candidate": "private old work item"}, execution_outcome="failed")
    assert item.work_item_id not in {visible.work_item_id for visible in store.list_items(bob, item.workspace_id)}
    with pytest.raises(WorkspaceAuthorizationError):
        store.get_item(bob, item.work_item_id)
    hidden = store.list_events(bob, item.workspace_id, after=before_join, limit=1)
    assert hidden["events"] == ()
    assert hidden["next_cursor"] > before_join
    shared = store.post(alice, PostMessage(thread_id=thread.thread_id, body="New shared message", idempotency_key="new-visible-message"))
    visible = store.list_events(bob, item.workspace_id, after=hidden["next_cursor"], limit=1)
    assert len(visible["events"]) == 1
    assert visible["events"][0].payload == {"message_id": shared.message_id}


def test_changed_request_kind_and_payload_cannot_reuse_receipt(claimed_workspace):
    _, store, setup, item, _, _, post, submission, claim = claimed_workspace
    alice, bob = setup.members
    before = store.get_item(alice, item.work_item_id)
    with pytest.raises(WorkspaceConflictError):
        store.submit(alice, submission.model_copy(update={"objective": "Different objective"}))
    with pytest.raises(WorkspaceConflictError):
        store.submit(alice, submission.model_copy(update={"idempotency_key": post.idempotency_key}))
    with pytest.raises(WorkspaceConflictError):
        store.claim(bob, claim.model_copy(update={"deadline_seconds": 300}))
    assert store.get_item(alice, item.work_item_id) == before


def test_cached_member_cannot_escalate_role(claimed_workspace):
    _, store, setup, *_ = claimed_workspace
    alice, bob = setup.members
    forged = bob.model_copy(update={"role": "owner"})
    with pytest.raises(WorkspaceAuthorizationError):
        store.set_member_enabled(forged, alice.user_id, False)
    with pytest.raises(WorkspaceAuthorizationError):
        store.set_thread_member(forged, setup.thread.thread_id, alice.user_id, False)
    assert store.authenticate(setup.tokens[alice.user_id]) == alice


@pytest.mark.parametrize("payload", [{"value": float("nan")}, {"value": object()}])
def test_non_json_projection_cannot_partially_update(claimed_workspace, payload):
    _, store, setup, item, _, binding, *_ = claimed_workspace
    before = store.get_item(setup.members[0], item.work_item_id)
    events = store.list_events(setup.members[0], item.workspace_id)
    with pytest.raises((TypeError, ValueError)):
        store.project(binding, "source-invalid", "execution_observed", payload)
    assert store.get_item(setup.members[0], item.work_item_id) == before
    assert store.list_events(setup.members[0], item.workspace_id) == events


def test_late_validation_failure_rolls_back_projection(claimed_workspace):
    _, store, setup, item, _, binding, *_ = claimed_workspace
    before = store.get_item(setup.members[0], item.work_item_id)
    events = store.list_events(setup.members[0], item.workspace_id)
    with pytest.raises(ValidationError):
        store.project(binding, "source-invalid", "not a valid event kind", {}, execution_outcome="failed")
    assert store.get_item(setup.members[0], item.work_item_id) == before
    assert store.list_events(setup.members[0], item.workspace_id) == events
    assert store.project(binding, "source-invalid", "execution_observed", {}, execution_outcome="failed")


def test_execution_success_never_substitutes_for_human_acceptance(claimed_workspace):
    _, store, setup, item, _, binding, *_ = claimed_workspace
    assert store.project(binding, "source-success", "execution_observed", {"summary": "Complete"}, execution_outcome="succeeded")
    observed = store.get_item(setup.members[0], item.work_item_id)
    assert observed.execution_outcome == "succeeded"
    assert observed.delivery_state == "in_progress"
