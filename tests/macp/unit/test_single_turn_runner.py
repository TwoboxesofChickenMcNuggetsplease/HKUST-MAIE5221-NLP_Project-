"""The runner yields proposals and records charges without executing effects."""

import asyncio

import pytest

from macp.adapters.fake import FakeProvider
from macp.adapters.provider_usage import TurnFailure
from macp.agents.runner import SingleTurnRunner
from macp.workspace.coder_demo import request_identity
from macp.workspace.context_adapter import project_workspace_context


def projection(demo):
    return project_workspace_context(
        demo.binding, host=demo.host, messages=(demo.host.source,)
    )


def test_fake_runner_cannot_masquerade_as_a_live_run(workspace_demo):
    demo = workspace_demo
    binding = demo.binding.model_copy(
        update={
            "run": demo.binding.run.model_copy(update={"provider": "deepseek"}),
        }
    )
    context = projection(demo).model_copy(update={"binding": binding})
    with pytest.raises(TurnFailure, match="unsupported_provider"):
        SingleTurnRunner(binding, context, demo.worker.provider, demo.host.validator())
    assert demo.worker.provider.request_count == 0


@pytest.mark.asyncio
async def test_one_turn_returns_proposal_and_dispatches_no_tool(workspace_demo):
    demo = workspace_demo
    result = await demo.worker.run_turn(
        projection(demo),
        request_identity(demo.binding, 0),
        turn_index=0,
        authorize=demo.host.authorize_turn,
    )
    assert result.decision.kind == "call_tool"
    assert result.request_record.request_attempts == 1
    assert demo.host.fake_tool_dispatch_count == 0
    assert demo.host.files["calculator.py"] == demo.host.initial
    assert result.projection.messages[0].source.input_revision == 1


@pytest.mark.parametrize("answer", [False, None, 1])
@pytest.mark.asyncio
async def test_missing_or_inexact_authority_prevents_model_request(
    workspace_demo, answer
):
    demo = workspace_demo
    with pytest.raises(TurnFailure, match="turn_unauthorized"):
        await demo.worker.run_turn(
            projection(demo),
            request_identity(demo.binding, 0),
            turn_index=0,
            authorize=lambda *_: answer,
        )
    assert demo.worker.provider.request_count == 0


@pytest.mark.asyncio
async def test_authority_outage_is_bounded_and_sanitized(workspace_demo):
    demo = workspace_demo

    def unavailable(*_):
        raise RuntimeError("private-reservation-detail")

    with pytest.raises(TurnFailure, match="turn_authorization_unavailable") as error:
        await demo.worker.run_turn(
            projection(demo),
            request_identity(demo.binding, 0),
            turn_index=0,
            authorize=unavailable,
        )
    assert "private-reservation-detail" not in str(error.value)
    assert demo.worker.provider.request_count == 0


@pytest.mark.parametrize("field", ["task_id", "session_id", "agent_id", "generation"])
@pytest.mark.asyncio
async def test_wrong_request_binding_is_rejected_before_model_call(
    workspace_demo, field
):
    from macp.workspace.coder_demo import demo_id

    demo = workspace_demo
    replacement = 1 if field == "generation" else demo_id(field.removesuffix("_id"), 99)
    identity = request_identity(demo.binding, 0).model_copy(update={field: replacement})
    with pytest.raises(TurnFailure, match="request_binding_mismatch"):
        await demo.worker.run_turn(
            projection(demo), identity, turn_index=0, authorize=demo.host.authorize_turn
        )
    assert demo.worker.provider.request_count == 0


@pytest.mark.asyncio
async def test_duplicate_turn_has_no_second_request(workspace_demo):
    demo = workspace_demo
    context, identity = projection(demo), request_identity(demo.binding, 0)
    await demo.worker.run_turn(
        context, identity, turn_index=0, authorize=demo.host.authorize_turn
    )
    with pytest.raises(TurnFailure, match="unexpected_turn_index"):
        await demo.worker.run_turn(
            context, identity, turn_index=0, authorize=demo.host.authorize_turn
        )
    assert demo.worker.provider.request_count == 1


@pytest.mark.asyncio
async def test_timeout_is_bounded_with_consumed_attempt_retained(workspace_demo):
    demo = workspace_demo

    class WaitingFake(FakeProvider):
        async def single_generate_async(self, messages, **kwargs):
            self.single_generate(messages)
            await asyncio.Future()

    worker = SingleTurnRunner(
        demo.binding,
        projection(demo),
        WaitingFake(demo.responses),
        demo.host.validator(),
    )
    result = await worker.run_turn(
        projection(demo),
        request_identity(demo.binding, 0),
        turn_index=0,
        authorize=demo.host.authorize_turn,
        timeout_seconds=0.02,
    )
    assert result.error_code == "model_timeout" and result.decision is None
    assert result.request_record.status == "cancelled"
    assert result.request_record.request_attempts == 1
    assert worker.provider.request_count == 1


@pytest.mark.parametrize("timeout", [True, 0, -1, float("inf"), float("nan"), 301])
@pytest.mark.asyncio
async def test_invalid_timeout_never_starts_a_request(workspace_demo, timeout):
    demo = workspace_demo
    with pytest.raises(TurnFailure, match="invalid_turn_timeout"):
        await demo.worker.run_turn(
            projection(demo),
            request_identity(demo.binding, 0),
            turn_index=0,
            authorize=demo.host.authorize_turn,
            timeout_seconds=timeout,
        )
    assert demo.worker.provider.request_count == 0


@pytest.mark.asyncio
async def test_unexpected_backend_error_is_typed_and_sanitized(
    workspace_demo, monkeypatch
):
    demo = workspace_demo

    async def fail(*args, **kwargs):
        raise RuntimeError("private-backend-detail")

    monkeypatch.setattr(type(demo.worker.agent), "async_execute", fail)
    result = await demo.worker.run_turn(
        projection(demo),
        request_identity(demo.binding, 0),
        turn_index=0,
        authorize=demo.host.authorize_turn,
    )
    assert result.error_code == "worker_error"
    assert result.decision is None and result.request_record is None
    assert "private-backend-detail" not in str(result)


@pytest.mark.asyncio
async def test_overlapping_turn_and_cancellation_retain_observed_request(
    workspace_demo,
):
    demo = workspace_demo
    entered = asyncio.Event()

    class WaitingFake(FakeProvider):
        async def single_generate_async(self, messages, **kwargs):
            self.single_generate(messages)
            entered.set()
            await asyncio.Future()

    worker = SingleTurnRunner(
        demo.binding,
        projection(demo),
        WaitingFake(demo.responses),
        demo.host.validator(),
    )
    pending = asyncio.create_task(
        worker.run_turn(
            projection(demo),
            request_identity(demo.binding, 0),
            turn_index=0,
            authorize=demo.host.authorize_turn,
        )
    )
    await entered.wait()
    try:
        with pytest.raises(TurnFailure, match="turn_already_running"):
            await worker.run_turn(
                projection(demo),
                request_identity(demo.binding, 1),
                turn_index=1,
                authorize=demo.host.authorize_turn,
            )
    finally:
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
    assert worker.provider.request_count == 1
    assert worker.turns[0].error_code == worker.request_records[0].status == "cancelled"
    assert worker.turns[0].decision is None


@pytest.mark.parametrize(
    "case", ["cancelled_run", "revoked_grant", "expired_lease", "ended_attempt"]
)
@pytest.mark.asyncio
async def test_static_nonrunnable_assignment_never_calls_provider(workspace_demo, case):
    from datetime import UTC, datetime, timedelta

    demo = workspace_demo
    original = demo.binding
    updates = {
        "cancelled_run": {
            "run": original.run.model_copy(update={"state": "cancelled"})
        },
        "revoked_grant": {
            "grant": original.grant.model_copy(
                update={
                    "revocation_state": "revoked",
                    "revoked_at": datetime.now(UTC),
                }
            )
        },
        "expired_lease": {
            "attempt": original.attempt.model_copy(
                update={
                    "lease_expires_at": datetime.now(UTC) - timedelta(seconds=1),
                }
            )
        },
        "ended_attempt": {
            "attempt": original.attempt.model_copy(
                update={
                    "state": "ended",
                    "exit_reason": "completed",
                }
            )
        },
    }[case]
    binding = original.model_copy(update=updates)
    context = projection(demo).model_copy(update={"binding": binding})
    worker = SingleTurnRunner(
        binding, context, FakeProvider(demo.responses), demo.host.validator()
    )
    with pytest.raises(TurnFailure, match="worker_not_runnable"):
        await worker.run_turn(
            context,
            request_identity(binding, 0),
            turn_index=0,
            authorize=lambda *_: True,
        )
    assert worker.provider.request_count == 0
