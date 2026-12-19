"""A newer human input must not inherit an older tool effect or delivery evidence."""

from __future__ import annotations

from threading import Event

import pytest

from macp.contracts.domain import derive_operation_id
from macp.runtime.coder_proposals import read_handoff, read_patch
from macp.runtime.evidence import CheckOrigin
from macp.runtime.host_wait import servicing_controls
from macp.workspace.fixture_host import _FixtureWorkspaceService
from macp.workspace.service import APIError
from tests.macp.integration.test_fixture_host import BoundaryDouble, submit
from tests.macp.integration.test_workspace_service import api_action

CORRECTION = "Use the revised input."


def _host(tmp_path, sandbox):
    return _FixtureWorkspaceService(
        tmp_path / "database",
        tmp_path / "execution",
        sandbox,
        CheckOrigin(backend="test_double"),
        review_mode="accept",
    )


def _get(host, token, endpoint, work_id):
    return host.request(token, "GET", f"/v1/{endpoint}?work_item_id={work_id}")["data"]


def _form(host, token, work_id, key):
    return {
        "work_item_id": work_id,
        "expected_revision": _get(host, token, "item", work_id)["revision"],
        "idempotency_key": key,
    }


def _successor(host, token, previous):
    messages = host.request(
        token, "GET", f"/v1/messages?thread_id={previous['thread_id']}"
    )["data"]
    (revised_source,) = (m["message_id"] for m in messages if m["body"] == CORRECTION)
    return api_action(
        host,
        "/v1/items",
        {
            "source_message_id": revised_source,
            "objective": previous["objective"],
            "acceptance_criteria": previous["acceptance_criteria"],
            "predecessor_id": previous["work_item_id"],
            "idempotency_key": "new-work-item",
        },
        token=token,
    )


def _old_evidence(host, receipt):
    """Read actual old references, without inventing a completed independent check."""
    controller = host.bridge.controller
    graph = controller.load(receipt)
    (export,) = controller.committed_exports(receipt)
    assert export.source_input_revision == 1
    (source,) = export.artifacts
    patch = read_patch(host.runtime, graph)
    handoff = read_handoff(host.runtime, graph)
    check = derive_operation_id(graph.attempt.attempt_id, 2, 0)
    root_slot = derive_operation_id(graph.root_attempt.attempt_id, 0, 0)
    operation = host.runtime.get_operation(check)
    assert operation is not None and host.runtime.get_operation(root_slot) is None
    return (
        {
            "candidate_sha256": (patch[0] if patch else source.artifact).content_hash,
            "snapshot_sha256": export.output_snapshot.content_hash,
            "check_operation_ids": [check, root_slot],
        },
        patch is not None,
        handoff is not None,
        operation,
    )


def _unavailable(host, token, work_id, reason):
    status = _get(host, token, "status", work_id)
    assert status["input_revision"] == 2 and status["acknowledged_input_revision"] == 1
    assert not status["input_acknowledged"]
    assert status["item"]["waiting_reason"] == reason
    assert (
        status["item"]["delivery_state"] == "in_progress"
        and not status["item"]["delivery_accepted"]
    )
    assert status["checks"] == {"coding": [], "root": []}
    assert status["delivery_target"] is None and status["last_delivery_review"] is None
    evidence = _get(host, token, "evidence", work_id)
    assert not evidence["available"] and not evidence["coding_stages"]
    assert not evidence.get("root_checks")  # an unpublished root check has no reference
    return status


def _reject_review(host, token, post, work_id, refs):
    # Passing the current board revision does not resurrect old bytes, even when
    # someone explicitly re-labels them as belonging to the newest human input.
    for input_revision in (1, 2):
        with pytest.raises(APIError) as denied:
            post(
                "delivery-reviews",
                **_form(host, token, work_id, f"accept-{input_revision}"),
                **refs,
                input_revision=input_revision,
                decision="accept",
            )
        assert denied.value.status == 409


@pytest.mark.parametrize(
    "turn", [3, 4, 5], ids=["before-publish", "before-handoff", "before-report"]
)
def test_clarification_after_coder_check_fails_closed_before_next_turn(
    tmp_path,
    week02_no_network,
    monkeypatch,
    turn,
):
    sandbox = BoundaryDouble()
    reason = "corrected_workflow_requires_new_item"
    with _host(tmp_path, sandbox) as host:
        token = next(iter(host.setup.tokens.values()))
        post, start, _ = submit(host, token, model_budget=14)
        work_id = start["work_item_id"]
        receipt = host.bridge._receipt(host.workspace.command_for_item(work_id))
        original_start = host.bridge.start
        captured = []

        def clarify_before_admission(work_id):
            graph = host.bridge.controller.load(receipt)
            if not captured and graph.attempt.last_durable_turn == turn - 1:
                captured.append(_old_evidence(host, receipt))
                post(
                    "clarifications",
                    **_form(host, token, work_id, "clarify"),
                    body=CORRECTION,
                )
            return original_start(work_id)

        monkeypatch.setattr(host.bridge, "start", clarify_before_admission)
        started = post("start", **start)
        ((refs, has_patch, has_handoff, check),) = captured
        assert (has_patch, has_handoff) == (turn >= 4, turn >= 5)
        assert check.state == "completed" and check.result.ok
        assert (
            started["command"]["model_requests"] == turn
        )  # the stale next turn was never sent
        assert _unavailable(host, token, work_id, reason)["root_state"] == "failed"
        _reject_review(host, token, post, work_id, refs)

    with _host(tmp_path, sandbox) as reopened:
        status = _unavailable(reopened, token, work_id, reason)
        assert status["root_state"] == "failed"
        successor = _successor(reopened, token, status["item"])
        assert successor["predecessor_id"] == work_id and successor["owner_id"] is None
    assert len(sandbox.calls) == 1  # neither a root check nor a replay


class _PausedCheck(BoundaryDouble):
    def __init__(self, *, cleanup):
        # A provisional zero exit code is common to both cases. Only an explicit
        # cleanup confirmation allows a successor to replace the stopped work.
        super().__init__(cleanup=cleanup)
        self.entered, self.release = Event(), Event()

    def run(self, request, *, cancellation=None):
        self.entered.set()
        if not self.release.wait(8):
            raise RuntimeError("Test did not release the in-flight check.")
        return super().run(request, cancellation=cancellation)


@pytest.mark.parametrize(
    ("cleanup", "operation_state", "root_state", "reason"),
    [
        (False, "uncertain", "active", "superseded_tool_requires_reconciliation"),
        (True, "cancelled", "failed", "corrected_workflow_requires_new_item"),
    ],
    ids=["cleanup-unconfirmed", "cleanup-confirmed"],
)
def test_clarification_during_tool_fences_result_and_gates_successor_on_cleanup(
    tmp_path, week02_no_network, cleanup, operation_state, root_state, reason
):
    sandbox = _PausedCheck(cleanup=cleanup)
    with _host(tmp_path, sandbox) as host:
        token = next(iter(host.setup.tokens.values()))
        post, start, _ = submit(host, token, model_budget=14)
        work_id = start["work_item_id"]
        receipt = host.bridge._receipt(host.workspace.command_for_item(work_id))
        captured = []

        def clarify_during_execution():
            if sandbox.entered.is_set() and not captured:
                try:
                    captured.append(_old_evidence(host, receipt))
                    post(
                        "clarifications",
                        **_form(host, token, work_id, "clarify"),
                        body=CORRECTION,
                    )
                finally:
                    sandbox.release.set()

        with servicing_controls(clarify_during_execution):
            started = post("start", **start)
        ((refs, has_patch, has_handoff, running),) = captured
        assert not has_patch and not has_handoff and running.state == "running"
        assert len(sandbox.calls) == 1 and started["command"]["model_requests"] == 3
        if cleanup:
            assert started["command"]["error_code"] == reason
        old = host.runtime.get_operation(refs["check_operation_ids"][0])
        assert old.state == operation_state and old.result is None
        assert _unavailable(host, token, work_id, reason)["root_state"] == root_state
        _reject_review(host, token, post, work_id, refs)
        with pytest.raises(APIError) as denied:
            post("resume", **_form(host, token, work_id, "resume"))
        assert denied.value.status == 409

    with _host(tmp_path, sandbox) as reopened:
        status = _unavailable(reopened, token, work_id, reason)
        assert status["root_state"] == root_state
        if cleanup:
            successor = _successor(reopened, token, status["item"])
            assert (
                successor["predecessor_id"] == work_id and successor["owner_id"] is None
            )
        else:
            cancelled = api_action(
                reopened,
                "/v1/cancel",
                _form(reopened, token, work_id, "cancel"),
                token=token,
            )
            assert (
                cancelled["cancel_requested"]
                and cancelled["cleanup_status"] == "pending"
            )
            assert not cancelled["delivery_accepted"]
            with pytest.raises(APIError) as needs_cleanup:
                _successor(reopened, token, cancelled)
            assert needs_cleanup.value.status == 409
    assert len(sandbox.calls) == 1
