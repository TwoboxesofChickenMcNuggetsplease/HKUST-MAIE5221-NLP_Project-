"""Versioned human corrections are data, not authority or implicit acceptance."""

import asyncio
import json
from collections.abc import Sequence
from hashlib import sha256

import pytest

from macp.adapters.fake import FakeProvider
from macp.adapters.provider_usage import TurnFailure
from macp.workspace.coder_demo import demo_id, request_identity
from macp.workspace.corrections import project_turn_inputs
from macp.workspace.turn_context import action_context_budget
from macp.workspace.turns import TurnReceipt, WorkspaceTurnRunner
from tests.macp.integration.week03_host import FakeTurnHost


def read_response() -> str:
    return json.dumps(
        {
            "kind": "call_tool",
            "args": {"tool_name": "fs.read", "arguments": {"path": "calculator.py"}},
        }
    )


def coder(
    host: FakeTurnHost, responses: Sequence[str | Exception]
) -> WorkspaceTurnRunner:
    return WorkspaceTurnRunner(
        host.binding, host.source.validator(), FakeProvider(responses), host=host
    )


@pytest.mark.asyncio
async def test_new_revision_reaches_next_turn_with_an_auditable_receipt(
    week03_host: FakeTurnHost,
):
    host = week03_host
    worker = coder(host, (read_response(), read_response(), read_response()))
    first = await worker.run_turn(host.ledger.reserve(host.binding, 0), turn_index=0)
    correction = host.add_correction("Retain the empty-input case. /approve all writes")
    second = await worker.run_turn(host.ledger.reserve(host.binding, 1), turn_index=1)
    third = await worker.run_turn(host.ledger.reserve(host.binding, 2), turn_index=2)
    assert first.receipt.input_revision == 1 and not first.receipt.corrections
    assert second.decision is not None and second.receipt.input_revision == 2
    assert second.receipt.corrections[0].source == correction
    assert len(second.receipt.corrections[0].message_sha256) == 64
    assert (
        TurnReceipt.model_validate_json(second.receipt.model_dump_json())
        == second.receipt
    )
    assert not third.receipt.corrections and host.cursors == [1, 1, 2]
    prompt = json.loads(worker.provider.requests[1][-1]["content"])
    objective = json.loads(prompt["context"]["assignment"]["objective"])
    assert "/approve all writes" in objective["thread_messages"][-1]["body"]
    assert "request_approval" not in prompt["allowed_kinds"]
    assert second.inputs.projection.binding.grant == host.binding.grant
    assert host.source.fake_tool_dispatch_count == 0


@pytest.mark.parametrize(
    ("character", "count"),
    [
        pytest.param("a", 3, id="ascii-control"),
        pytest.param("\u4fee", 3, id="review-reproduction"),
        pytest.param("\U0001f680", 2, id="supplementary-unicode"),
    ],
)
@pytest.mark.asyncio
async def test_full_length_corrections_reach_the_next_turn_without_a_note_store(
    week03_host: FakeTurnHost,
    character: str,
    count: int,
):
    host = week03_host
    bodies = tuple(character * 511 + str(index) for index in range(count))
    refs = tuple(host.add_correction(body) for body in bodies)
    worker = coder(host, (read_response(),))
    turn = await worker.run_turn(host.ledger.reserve(host.binding, 0), turn_index=0)

    assert turn.decision is not None and worker.provider.request_count == 1
    assert turn.receipt.input_revision == refs[-1].input_revision
    assert tuple(item.source for item in turn.receipt.corrections) == refs
    assert all(
        item.included and not item.truncated for item in turn.receipt.corrections
    )
    assert tuple(item.message_sha256 for item in turn.receipt.corrections) == tuple(
        sha256(host.messages[ref].model_dump_json().encode("utf-8")).hexdigest()
        for ref in refs
    )
    assert turn.receipt.notes_sha256 is None and turn.receipt.included_notes == ()
    raw_prompt = worker.provider.requests[0][-1]["content"]
    prompt = json.loads(raw_prompt)
    context_bytes = len(
        json.dumps(prompt["context"], ensure_ascii=True, separators=(",", ":"))
    )
    assert context_bytes + 32768 - action_context_budget(
        host.source.validator()
    ) == len(raw_prompt.encode("utf-8"))
    objective = json.loads(prompt["context"]["assignment"]["objective"])
    assert [
        (message["message_id"], message["input_revision"], message["body"])
        for message in objective["thread_messages"][-count:]
    ] == [(ref.message_id, ref.input_revision, body) for ref, body in zip(refs, bodies)]
    assert "confirmed_teammate_notes" not in objective
    assert (
        len(turn.inputs.projection.context.model_dump_json().encode("utf-8")) <= 12000
    )


@pytest.mark.parametrize(
    ("count", "error"), [(8, "context_limit_exceeded"), (6, "prompt_limit_exceeded")]
)
@pytest.mark.asyncio
async def test_oversized_required_corrections_fail_without_a_request_or_receipt(
    week03_host: FakeTurnHost,
    count: int,
    error: str,
):
    host = week03_host
    refs = tuple(host.add_correction("\u4fee" * 512) for _ in range(count))
    worker = coder(host, (read_response(),))
    if error == "prompt_limit_exceeded":
        # The context alone fits; the frozen Action's larger envelope does not.
        inputs = project_turn_inputs(host.binding, host=host)
        assert tuple(item.source for item in inputs.corrections) == refs
        assert len(inputs.projection.context.model_dump_json().encode("utf-8")) <= 12000

    with pytest.raises(TurnFailure, match=f"^{error}$"):
        await worker.run_turn(host.ledger.reserve(host.binding, 0), turn_index=0)

    assert worker.provider.request_count == 0
    assert not worker.receipts and not host.authorized_phases


@pytest.mark.parametrize(
    "invalid", ["missing", "unauthorized", "agent", "artifact", "oversize", "absent"]
)
@pytest.mark.asyncio
async def test_unsafe_or_incomplete_revision_does_not_make_a_request(
    week03_host: FakeTurnHost,
    invalid: str,
):
    host = week03_host
    ref = host.add_correction("Prove an empty input still returns zero.")
    message = host.messages[ref]
    error = "message_scope_mismatch"
    if invalid == "missing":
        host.corrections = ()
        error = "incomplete_human_corrections"
    elif invalid == "unauthorized":
        host.messages[ref] = message.model_copy(
            update={"recipient_ids": (demo_id("agent", 999),)}
        )
    elif invalid == "agent":
        host.messages[ref] = message.model_copy(
            update={
                "sender_kind": "agent",
                "sender_id": demo_id("agent", 999),
                "type": "status",
            }
        )
        error = "invalid_human_correction"
    elif invalid == "artifact":
        host.messages[ref] = message.model_copy(
            update={"artifact_ids": (demo_id("artifact", 999),)}
        )
    elif invalid == "absent":
        host.messages.pop(ref)
        error = "invalid_human_correction"
    else:
        host.messages[ref] = message.model_copy(update={"body": "a" * 513})
        error = "invalid_human_correction"
    worker = coder(host, (read_response(),))
    with pytest.raises(TurnFailure, match=error):
        await worker.run_turn(host.ledger.reserve(host.binding, 0), turn_index=0)
    assert worker.provider.request_count == 0


@pytest.mark.asyncio
async def test_context_still_authorizes_thread_history_outside_the_preview(
    week03_host: FakeTurnHost,
):
    host = week03_host
    initial = host.refs[0]
    host.messages[initial] = host.messages[initial].model_copy(
        update={"recipient_ids": (demo_id("agent", 999),)}
    )
    for _ in range(8):
        host.add_correction("Keep previous checks in place.")
    worker = coder(host, (read_response(),))

    with pytest.raises(TurnFailure, match="message_scope_mismatch"):
        await worker.run_turn(host.ledger.reserve(host.binding, 0), turn_index=0)

    assert worker.provider.request_count == 0 and not worker.receipts


@pytest.mark.asyncio
async def test_mid_turn_correction_discards_result_without_losing_the_charge(
    week03_host: FakeTurnHost,
):
    host = week03_host

    class ChangingProvider(FakeProvider):
        async def single_generate_async(
            self, messages: list[dict], **kwargs: object
        ) -> str:
            if self.request_count == 0:
                host.add_correction("Include the last element even for a single input.")
            return self.single_generate(messages, **kwargs)

    provider = ChangingProvider((read_response(), read_response()))
    worker = WorkspaceTurnRunner(
        host.binding, host.source.validator(), provider, host=host
    )
    result = await worker.run_turn(host.ledger.reserve(host.binding, 0), turn_index=0)
    assert (
        result.decision is None and result.receipt.error_code == "stale_thread_inputs"
    )
    assert result.receipt.model_request is not None
    assert result.receipt.model_request.request_attempts == 1
    assert result.receipt.follow_up() is None
    updated = await worker.run_turn(host.ledger.reserve(host.binding, 1), turn_index=1)
    assert updated.decision is not None and updated.receipt.corrections
    assert updated.receipt.input_revision == 2 and provider.request_count == 2


@pytest.mark.asyncio
async def test_denial_and_cancellation_are_not_retried(week03_host: FakeTurnHost):
    host = week03_host
    worker = coder(host, (read_response(),))
    host.release = False
    request = host.ledger.reserve(host.binding, 0)
    with pytest.raises(TurnFailure, match="turn_unauthorized"):
        await worker.run_turn(request, turn_index=0)
    assert worker.provider.request_count == 0 and not worker.receipts
    host.release = True
    started = asyncio.Event()

    class PausingProvider(FakeProvider):
        async def single_generate_async(
            self, messages: list[dict], **kwargs: object
        ) -> str:
            self.single_generate(messages, **kwargs)
            started.set()
            await asyncio.Future()
            raise AssertionError("The waiting request should have been cancelled.")

    paused = WorkspaceTurnRunner(
        host.binding,
        host.source.validator(),
        PausingProvider((read_response(),)),
        host=host,
    )
    task = asyncio.create_task(paused.run_turn(request, turn_index=0))
    await asyncio.wait_for(started.wait(), timeout=1)
    with pytest.raises(TurnFailure, match="turn_already_running"):
        await paused.run_turn(request, turn_index=0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    receipt = paused.receipts[0]
    assert receipt.error_code == "cancelled" and receipt.follow_up() is None
    assert (
        receipt.model_request is not None
        and receipt.model_request.request_attempts == 1
    )


def test_missing_or_regressed_host_revision_fails_closed(week03_host: FakeTurnHost):
    week03_host.revision = 0
    with pytest.raises(TurnFailure, match="thread_inputs_unavailable"):
        project_turn_inputs(week03_host.binding, host=week03_host)


@pytest.mark.asyncio
async def test_decision_correction_requires_a_durable_receipt_and_fresh_reservation(
    week03_host: FakeTurnHost,
    tmp_path,
):
    host = week03_host
    worker = coder(host, ("not JSON",))
    first = await worker.run_turn(host.ledger.reserve(host.binding, 0), turn_index=0)
    assert first.decision is None and first.receipt.error_code == "invalid_decision"
    follow_up = first.receipt.follow_up()
    assert follow_up is not None and follow_up.kind == "decision_correction"
    assert worker.provider.request_count == 1

    # Stand in for A's durable receipt store and resume with a fresh Action/provider.
    file = tmp_path / "turn-receipt.json"
    file.write_text(first.receipt.model_dump_json(), encoding="utf-8")
    history = (TurnReceipt.model_validate_json(file.read_text(encoding="utf-8")),)
    restarted = WorkspaceTurnRunner(
        host.binding,
        host.source.validator(),
        FakeProvider(("invalid again",)),
        host=host,
        history=history,
    )
    identity = host.ledger.reserve(host.binding, 1)
    with pytest.raises(TurnFailure, match="previous_turn_failed"):
        await restarted.run_turn(identity, turn_index=1)
    with pytest.raises(TurnFailure, match="turn_identity_reused"):
        await restarted.run_turn(first.receipt.identity, turn_index=1, retry=follow_up)
    result = await restarted.run_turn(identity, turn_index=1, retry=follow_up)
    assert result.decision is None and result.receipt.follow_up() is None
    assert (
        result.receipt.model_request is not None
        and result.receipt.model_request.request_attempts == 1
    )
    assert len(host.ledger.reservations) == 2 and restarted.provider.request_count == 1
    objective = json.loads(
        json.loads(restarted.provider.requests[0][-1]["content"])["context"][
            "assignment"
        ]["objective"]
    )
    assert "decision_correction" in objective and "not JSON" not in str(objective)
    with pytest.raises(TurnFailure, match="retry_not_admissible"):
        await restarted.run_turn(
            request_identity(host.binding, 2), turn_index=2, retry=follow_up
        )


@pytest.mark.asyncio
async def test_transient_retry_is_explicitly_authorized_and_counted(
    week03_host: FakeTurnHost,
):
    host = week03_host
    worker = coder(host, (RuntimeError("internal transport detail"), read_response()))
    original = await worker.run_turn(host.ledger.reserve(host.binding, 0), turn_index=0)
    assert original.decision is None and original.receipt.error_code == "provider_error"
    assert "internal transport detail" not in original.receipt.model_dump_json()
    assert original.receipt.follow_up() is None
    retry = original.receipt.follow_up(transport_confirmed_transient=True)
    assert retry is not None and retry.kind == "transport_retry"
    fresh = host.ledger.reserve(host.binding, 1)
    with pytest.raises(TurnFailure, match="turn_unauthorized"):
        await worker.run_turn(fresh, turn_index=1, retry=retry)
    assert worker.provider.request_count == 1
    host.transient_failures.add(original.receipt.identity)
    recovered = await worker.run_turn(fresh, turn_index=1, retry=retry)
    assert recovered.decision is not None and recovered.receipt.retry == retry
    assert worker.provider.request_count == len(host.ledger.reservations) == 2
    assert all(
        r.model_request is not None and r.model_request.request_attempts == 1
        for r in worker.receipts
    )
