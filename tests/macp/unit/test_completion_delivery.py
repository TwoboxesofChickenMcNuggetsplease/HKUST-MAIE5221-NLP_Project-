"""Collaboration-side delivery CAS and receipts; the resolver here is synthetic.

These tests cannot prove that a real candidate passed independent execution.
That belongs to the pipeline integration; no public route accepts DeliveryTarget.
"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from pydantic import ValidationError

from macp.workspace.models import ClarifyWorkItem, DeliveryTarget, ReviewDelivery
from macp.workspace.store import (
    WorkspaceAuthorizationError,
    WorkspaceConflictError,
    WorkspaceStore,
    new_id,
)
from tests.macp.integration.test_workspace_recovery import admitted


@pytest.fixture
def target_and_request(tmp_path):
    path = tmp_path / "delivery.sqlite"
    alice, bob, item, _, binding = admitted(path)
    target = DeliveryTarget(
        work_item_id=item.work_item_id,
        run_id=binding.run_id,
        claim_revision=item.claim_revision,
        input_revision=1,
        candidate_sha256="2" * 64,
        snapshot_sha256="3" * 64,
        coder_check_operation_ids=("operation_" + "a" * 64,),
        root_check_operation_ids=("operation_" + "b" * 64,),
        reviewer_task_id=new_id("task"),
        reviewer_attempt_id=new_id("attempt"),
        review_request_id=new_id("request"),
    )
    request = ReviewDelivery(
        work_item_id=item.work_item_id,
        expected_revision=item.revision,
        input_revision=1,
        candidate_sha256=target.candidate_sha256,
        snapshot_sha256=target.snapshot_sha256,
        check_operation_ids=target.coder_check_operation_ids
        + target.root_check_operation_ids,
        decision="accept",
        idempotency_key="accept-delivery",
    )
    return path, alice, bob, item, binding, target, request


def test_exact_versioned_delivery_races_once_and_survives_restart(target_and_request):
    path, alice, bob, item, binding, target, request = target_and_request
    barrier = Barrier(2)

    def review(member):
        with WorkspaceStore(path) as s:

            def resolve(actor, work):
                assert work == item.work_item_id and actor == member
                barrier.wait(timeout=10)
                return target

            try:
                return s.review_delivery(member, request, resolve_target=resolve)
            except WorkspaceConflictError:
                return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        receipts = tuple(r for r in workers.map(review, (alice, bob)) if r is not None)
    assert len(receipts) == 1
    (receipt,) = receipts
    actor = alice if receipt.actor_id == alice.user_id else bob
    with WorkspaceStore(path) as s:
        assert (
            s.review_delivery(actor, request, resolve_target=lambda *_: target)
            == receipt
        )
        assert (
            s.control_status(actor, item.work_item_id)["input_sha256"]
            == receipt.input_sha256
        )
        assert s.get_item(actor, item.work_item_id).delivery_accepted
        assert s.get_item(actor, item.work_item_id).delivery_state == "done"
        events = s.list_events(alice, item.workspace_id)["events"]
        decisions = [e for e in events if e.kind == "delivery_reviewed"]
        assert (
            len(decisions) == 1
            and target.candidate_sha256 not in decisions[0].model_dump_json()
        )
        with pytest.raises(WorkspaceAuthorizationError):
            s.project(binding, "after-done", "runtime_message", {"new": True})
        # Retry never bypasses fresh artifact ACL or resurrects a revoked reviewer.
        with pytest.raises(WorkspaceConflictError):
            s.review_delivery(actor, request, resolve_target=lambda *_: None)
        s.set_thread_member(alice, item.thread_id, actor.user_id, False)
        with pytest.raises(WorkspaceAuthorizationError):
            s.review_delivery(actor, request, resolve_target=lambda *_: target)


@pytest.mark.parametrize(
    "change",
    ["candidate", "snapshot", "operation", "input_hash", "root", "input_revision"],
)
def test_untrusted_or_stale_claim_does_not_accept(target_and_request, change):
    path, alice, bob, item, _, target, request = target_and_request
    with WorkspaceStore(path) as s:
        if change == "candidate":
            request = request.model_copy(update={"candidate_sha256": "0" * 64})
        elif change == "snapshot":
            request = request.model_copy(update={"snapshot_sha256": "0" * 64})
        elif change == "operation":
            request = request.model_copy(
                update={
                    "check_operation_ids": (
                        *request.check_operation_ids[:-1],
                        "operation_" + "c" * 64,
                    )
                }
            )
        elif change == "input_hash":
            request = request.model_copy(update={"input_sha256": "0" * 64})
        elif change == "root":
            target = target.model_copy(update={"run_id": new_id("run")})
        else:
            updated = s.clarify(
                bob,
                ClarifyWorkItem(
                    work_item_id=item.work_item_id,
                    expected_revision=item.revision,
                    body="Changed requirement",
                    idempotency_key="change",
                ),
            )
            request = request.model_copy(update={"expected_revision": updated.revision})
        with pytest.raises((WorkspaceConflictError, WorkspaceAuthorizationError)):
            s.review_delivery(alice, request, resolve_target=lambda *_: target)
        assert not s.get_item(alice, item.work_item_id).delivery_accepted


def test_review_prose_or_a_single_check_is_not_independent_evidence(target_and_request):
    path, alice, _, item, binding, target, request = target_and_request
    with WorkspaceStore(path) as s:
        with pytest.raises(ValidationError):
            target.model_copy(
                update={"root_check_operation_ids": target.coder_check_operation_ids}
            )
        with pytest.raises(ValidationError):
            request.model_copy(
                update={"check_operation_ids": target.coder_check_operation_ids}
            )
        with pytest.raises(WorkspaceConflictError):
            s.review_delivery(alice, request, resolve_target=lambda *_: None)
        with pytest.raises(WorkspaceConflictError):
            s.project(
                binding,
                "prose",
                "review_report",
                {"claim": "completed"},
                delivery_state="done",
            )
        rejected = s.review_delivery(
            alice,
            request.model_copy(update={"decision": "reject"}),
            resolve_target=lambda *_: target,
        )
        assert rejected.decision == "reject"
        observed = s.get_item(alice, item.work_item_id)
        assert (
            observed.execution_outcome == "succeeded" and not observed.delivery_accepted
        )
        assert (
            observed.delivery_state == "in_review"
            and observed.waiting_reason == "delivery_rejected"
        )
