"""The private Coder proposal mailbox is not a handoff, a job, or a grant."""

import hashlib
import json

import pytest

from macp.contracts.domain import derive_operation_id
from macp.runtime.coder_proposals import is_proposal_message, read_handoff, read_patch
from macp.runtime.engine import stable_id
from macp.runtime.evidence import EvidenceBlocked
from macp.storage.sqlite_store import SQLiteTransaction
from tests.macp.integration.test_fixture_host import BoundaryDouble, _host, submit


@pytest.fixture
def sealed(tmp_path):
    with _host(tmp_path, BoundaryDouble(code=1)) as host:
        post, start, _ = submit(host, next(iter(host.setup.tokens.values())))
        result = post("start", **start)
        assert result["command"]["model_requests"] == 6, result
        command = host.workspace.command_for_item(start["work_item_id"])
        receipt = host.bridge._receipt(command)
        yield host, host.bridge.controller.load(receipt)


def test_private_intent_has_distinct_identity_and_not_an_execution_job(sealed):
    host, graph = sealed
    artifact, publish = read_patch(host.runtime, graph)
    handoff = read_handoff(host.runtime, graph)
    assert (
        artifact.content_hash
        == hashlib.sha256(publish.args.text.encode("utf-8")).hexdigest()
    )
    assert handoff.args.artifact_ids == (artifact.artifact_id,)
    assert handoff.args.target_agent_id == graph.root_session.agent_id
    assert handoff.args.target_task_id == graph.root_task.task_id
    items = host.runtime.list_outbox(graph.run.run_id)
    intents = [i for i in items if is_proposal_message(i, graph)]
    assert len(intents) == 2 and len({i.operation_id for i in intents}) == 2
    for item in intents:
        op = host.runtime.get_operation(item.operation_id)
        assert (item.destination_id, item.payload.recipient_ids) == (
            graph.root_session.agent_id,
            (graph.root_session.agent_id,),
        )
        assert op.job_id is None and op.state == "completed"
        assert op.result.exit_code is None and op.result.stdout is None
        assert all(
            i.kind != "execute" for i in items if i.operation_id == item.operation_id
        )
        assert all(
            i.kind != "deliver_handoff"
            for i in items
            if i.operation_id == item.operation_id
        )
    assert (
        len({i.payload.handoff_id for i in items if i.kind == "deliver_handoff"}) == 1
    )
    with host.runtime.transaction() as tx:
        assert read_patch(host.runtime, graph, tx=tx) == (artifact, publish)
        assert read_handoff(host.runtime, graph, tx=tx) == handoff


def test_patch_is_not_visible_as_a_success_or_delivery_at_submission(
    tmp_path, monkeypatch
):
    """The host must commit the proposal without ending the still-running child."""
    from macp.runtime import coder_proposals

    commit = coder_proposals.commit_proposal
    captured = []

    def inspect(controller, receipt, graph, outcome, operation, authorize):
        result = commit(controller, receipt, graph, outcome, operation, authorize)
        if outcome.decision.kind == "submit_handoff":
            live = controller.load(receipt)
            assert (
                live.task.state == live.attempt.state == "running"
                and live.run.state == "active"
            )
            assert (
                live.attempt.exit_reason is None
                and live.attempt.last_durable_turn == outcome.turn_index
            )
            assert read_handoff(controller.store, live) == outcome.decision
            assert not controller.committed_handoffs(
                receipt
            ) and not controller.committed_stage_records(receipt)
            captured.append(operation.identity.operation_id)
        return result

    monkeypatch.setattr(coder_proposals, "commit_proposal", inspect)
    with _host(tmp_path, BoundaryDouble(code=1)) as host:
        post, start, _ = submit(host, next(iter(host.setup.tokens.values())))
        assert post("start", **start)["command"]["model_requests"] == 6
        assert len(captured) == 1


def test_a_failed_private_patch_receipt_rolls_back_turn_patch_and_operation(
    tmp_path, monkeypatch
):
    put = SQLiteTransaction.put_message
    attempted = []

    def fail(tx, message):
        if message.sender_kind == "system" and '"write_operation_id"' in message.body:
            parsed = json.loads(message.body)
            if parsed["decision"]["kind"] == "publish_artifact":
                attempted.append(parsed["patch"]["artifact_id"])
                raise EvidenceBlocked("injected_patch_receipt_failure")
        return put(tx, message)

    monkeypatch.setattr(SQLiteTransaction, "put_message", fail)
    with _host(tmp_path, BoundaryDouble()) as host:
        post, start, _ = submit(host, next(iter(host.setup.tokens.values())))
        response = post("start", **start)
        command = host.workspace.command_for_item(start["work_item_id"])
        graph = host.bridge.controller.load(host.bridge._receipt(command))
        index = 3  # The first three operations are the frozen read/write/check.
        operation = host.runtime.get_operation(
            derive_operation_id(graph.attempt.attempt_id, index, 0)
        )
        assert len(attempted) == 1
        with host.runtime.transaction() as tx:
            assert tx.get_artifact(attempted[0]) is None
        assert operation is None or operation.state != "completed"
        assert (
            read_patch(host.runtime, graph) is None
            and read_handoff(host.runtime, graph) is None
        )
        assert all(
            i.kind != "deliver_handoff"
            for i in host.runtime.list_outbox(graph.run.run_id)
        )
        assert post("start", **start) == response and len(attempted) == 1


@pytest.mark.parametrize(
    "tamper",
    [
        "root",
        "recipient",
        "dispatch",
        "event",
        "duplicate",
        "foreign_op",
        "withdrawn",
        "narrative",
        "check",
    ],
)
def test_unbound_handoff_envelopes_never_authorize_publication(
    sealed, monkeypatch, tamper
):
    host, graph = sealed
    original = host.runtime.list_outbox(graph.run.run_id)
    item = next(
        i
        for i in original
        if is_proposal_message(i, graph) and "submit_handoff" in i.payload.body
    )
    parsed = json.loads(item.payload.body)
    if tamper == "duplicate":
        dirty = (*original, item)
    else:
        if tamper == "root":
            changed = item.model_copy(update={"destination_id": graph.run.owner_id})
        elif tamper == "recipient":
            msg = item.payload.model_copy(
                update={"recipient_ids": (graph.run.owner_id,)}
            )
            changed = item.model_copy(update={"payload": msg})
        elif tamper in {"dispatch", "event"}:
            changed = item.model_copy(
                update={tamper + "_id": stable_id(tamper, "mismatching-envelope")}
            )
        elif tamper == "foreign_op":
            changed = item.model_copy(
                update={
                    "operation_id": derive_operation_id(graph.attempt.attempt_id, 0, 0)
                }
            )
        elif tamper == "withdrawn":
            changed = item.model_copy(update={"state": "withdrawn"})
        else:
            if tamper == "narrative":
                parsed["decision"]["args"]["summary"] = "Forged."
            else:
                parsed["checks"] = [derive_operation_id(graph.attempt.attempt_id, 0, 0)]
            changed = item.model_copy(
                update={
                    "payload": item.payload.model_copy(
                        update={"body": json.dumps(parsed)}
                    )
                }
            )
        dirty = tuple(changed if i == item else i for i in original)
    monkeypatch.setattr(host.runtime, "list_outbox", lambda _: dirty)
    with pytest.raises(EvidenceBlocked):
        read_handoff(host.runtime, graph)
