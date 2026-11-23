"""Week 3 host controls on a real admitted work item and independent v1 store."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from macp.storage.sqlite_store import SQLiteStore
from macp.workspace.bridge import WorkspaceBridge
from macp.workspace.models import (
    CancelWorkItem,
    ClaimWorkItem,
    ClarifyWorkItem,
    PostMessage,
    SubmitWorkItem,
)
from macp.workspace.review_control import body_digest
from macp.workspace.store import (
    WorkspaceAuthorizationError,
    WorkspaceConflictError,
    WorkspaceStore,
    new_id,
)


def admitted(path):
    with SQLiteStore(path) as runtime, WorkspaceStore(path) as store:
        setup = store.bootstrap()
        alice, bob = setup.members
        msg = store.post(
            alice,
            PostMessage(
                thread_id=setup.thread.thread_id,
                body="Repair loop",
                idempotency_key="m",
            ),
        )
        item = store.submit(
            alice,
            SubmitWorkItem(
                source_message_id=msg.message_id,
                objective="Repair loop",
                idempotency_key="i",
            ),
        )
        cmd = store.claim(
            alice,
            ClaimWorkItem(
                work_item_id=item.work_item_id,
                expected_revision=1,
                idempotency_key="claim",
            ),
        )
        binding = WorkspaceBridge(runtime, store).reconcile(cmd.command_id)
        return (
            alice,
            bob,
            store.get_item(alice, item.work_item_id),
            store.command(cmd.command_id),
            binding,
        )


def test_restart_retains_authenticated_inputs_and_consumption_without_changing_run(
    tmp_path,
):
    path = tmp_path / "revisions.sqlite"
    alice, bob, item, cmd, binding = admitted(path)
    correction = ClarifyWorkItem(
        work_item_id=item.work_item_id,
        expected_revision=item.revision,
        idempotency_key="unicode",
        body="Keep the upper bound inclusive.",
    )
    with WorkspaceStore(path) as store:
        revised = store.clarify(bob, correction)
        assert revised.input_revision == 2
        assert (
            store.control_status(alice, item.work_item_id)["input_acknowledged"]
            is False
        )
        assert (
            store.revision_inputs(alice, item.work_item_id, 1)[0][1].sender_id
            == bob.user_id
        )
    with WorkspaceStore(path) as store:
        assert store.clarify(bob, correction) == revised
        assert store.command_for_item(item.work_item_id) == cmd
        assert store.bindings(item.work_item_id) == (binding,)
        assert not store.authorize_command(cmd.command_id)
        assert store.authorize_command(cmd.command_id, input_revision=2)
        with pytest.raises(WorkspaceAuthorizationError):
            store.project(
                binding,
                "stale",
                "runtime_state",
                {"run_state": "succeeded"},
                execution_outcome="succeeded",
                root_stage_complete=True,
            )
        ack = {
            "run_id": binding.run_id,
            "task_id": binding.task_id,
            "attempt_id": binding.attempt_id,
            "request_id": new_id("request"),
            "input_revision": 2,
            "message_hashes": (body_digest(correction.body),),
        }
        with pytest.raises(WorkspaceConflictError):
            store.acknowledge_input(
                item.work_item_id, **(ack | {"message_hashes": ("0" * 64,)})
            )
        confirmed = store.acknowledge_input(item.work_item_id, **ack)
    with WorkspaceStore(path) as store:
        assert store.acknowledge_input(item.work_item_id, **ack) == confirmed
        assert (
            store.control_status(bob, item.work_item_id)["input_acknowledged"] is True
        )
        assert store.get_item(alice, item.work_item_id).delivery_state == "in_progress"
        assert store.command(cmd.command_id).budget == cmd.budget
        assert store.command(cmd.command_id).deadline_at == cmd.deadline_at
        events = store.list_events(alice, item.workspace_id)["events"]
        assert [e.kind for e in events].count("input_clarified") == 1
        assert [e.kind for e in events].count("input_acknowledged") == 1


def test_concurrent_correction_receipts_do_not_overwrite_or_double_advance(tmp_path):
    path = tmp_path / "competing.sqlite"
    alice, bob, item, _, binding = admitted(path)
    barrier = Barrier(2)

    def submit_competing(pair):
        member, text = pair
        with WorkspaceStore(path) as store:
            barrier.wait(timeout=10)
            try:
                store.clarify(
                    member,
                    ClarifyWorkItem(
                        work_item_id=item.work_item_id,
                        expected_revision=item.revision,
                        idempotency_key="race",
                        body=text,
                    ),
                )
            except WorkspaceConflictError:
                return False
            return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(
            pool.map(submit_competing, ((alice, "left"), (bob, "right")))
        ) == [False, True]
    with WorkspaceStore(path) as store:
        refs = store.revision_inputs(alice, item.work_item_id, 1)
        assert len(refs) == 1 and refs[0][0] == 2
        new = store.get_item(bob, item.work_item_id)
        current = store.clarify(
            bob,
            ClarifyWorkItem(
                work_item_id=item.work_item_id,
                expected_revision=new.revision,
                idempotency_key="another",
                body="Also check zero.",
            ),
        )
        # The in-flight request saw revision two; the third revision stays pending.
        store.acknowledge_input(
            item.work_item_id,
            run_id=binding.run_id,
            task_id=binding.task_id,
            attempt_id=binding.attempt_id,
            request_id=new_id("request"),
            input_revision=2,
            message_hashes=(body_digest(refs[0][1].body),),
        )
        status = store.control_status(alice, item.work_item_id)
        assert current.input_revision == 3
        assert (
            status["acknowledged_input_revision"] == 2
            and not status["input_acknowledged"]
        )
        with pytest.raises(WorkspaceAuthorizationError):
            store.project(binding, "stale-rev2", "stage", {}, source_input_revision=2)


def test_revocation_blocks_correction_and_implicit_reopen(tmp_path):
    path = tmp_path / "successor.sqlite"
    alice, bob, item, _, binding = admitted(path)
    with WorkspaceStore(path) as store:
        req = ClarifyWorkItem(
            work_item_id=item.work_item_id,
            expected_revision=item.revision,
            idempotency_key="revocation",
            body="/approve never grants authority",
        )
        with pytest.raises(WorkspaceConflictError):
            store.clarify(bob, req, root_state=lambda *_: "succeeded")
        store.set_thread_member(alice, item.thread_id, bob.user_id, False)
        with pytest.raises(WorkspaceAuthorizationError):
            store.clarify(bob, req)
        mid = store.cancel(
            alice,
            CancelWorkItem(
                work_item_id=item.work_item_id,
                expected_revision=item.revision,
                idempotency_key="stop",
            ),
        )
        message = store.post(
            alice,
            PostMessage(
                thread_id=item.thread_id,
                body="Explicit successor",
                idempotency_key="new-source",
            ),
        )
        successor = SubmitWorkItem(
            source_message_id=message.message_id,
            predecessor_id=item.work_item_id,
            objective="Second attempt",
            idempotency_key="new-item",
        )
        with pytest.raises(WorkspaceConflictError):
            store.submit(alice, successor)
        assert mid.cleanup_status == "pending"
        closed = store.acknowledge_cleanup(item.work_item_id, run_id=binding.run_id)
        assert closed.delivery_state == "closed"
        with pytest.raises(WorkspaceConflictError):
            store.clarify(
                alice, req.model_copy(update={"expected_revision": closed.revision})
            )
        new = store.submit(alice, successor)
        assert new.predecessor_id == item.work_item_id and new.owner_id is None
        assert (
            not store.bindings(new.work_item_id)
            and store.command_for_item(new.work_item_id) is None
        )
        assert store.get_item(alice, item.work_item_id) == closed
