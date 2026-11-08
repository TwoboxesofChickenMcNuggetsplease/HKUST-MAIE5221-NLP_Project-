"""One request, strict decisions, safe failure and real Agent/Action integration."""

import asyncio
import json

import pytest
from pydantic import ValidationError

from evoagentx.actions.action import Action, ActionOutput
from evoagentx.agents.agent import Agent
from macp.adapters.fake import FakeProvider
from macp.adapters.provider_usage import DecisionValidationError, TurnFailure
from macp.agents.decisions import SCHEMA_VERSION, DecisionValidator
from macp.agents.turn_action import DurableTurnAction
from macp.contracts.decisions import ReportResultDecision
from macp.contracts.domain import ModelProposal, RelativePath

pytestmark = pytest.mark.usefixtures("deny_network")


@pytest.mark.asyncio
async def test_real_agent_returns_one_shared_decision_and_prompt(turn_factory):
    agent, provider, inputs = turn_factory()
    message = await agent.async_execute(action_name="DurableTurnAction", action_input_data=inputs)
    assert isinstance(agent, Agent)
    action = agent.get_action("DurableTurnAction")
    assert isinstance(action, Action)
    assert not isinstance(message.content, ActionOutput)
    assert message.content.kind == "report_result"
    assert isinstance(message.content, ReportResultDecision)
    assert message.content.args.check_operation_ids == ()
    assert provider.request_count == 1
    assert json.loads(message.prompt)["schema_version"] == SCHEMA_VERSION
    record, = action.request_records
    assert record.identity == inputs["identity"]
    assert record.status == "validated"
    assert record.elapsed_ms >= 0
    assert record.request_attempts == 1
    assert record.total_tokens is None and record.cost is None
    assert record.usage_source == "unavailable"


@pytest.mark.parametrize("raw", [
    "not JSON", "[]", "null", "{}", "{\"kind\":\"unknown\",\"args\":{}}",
    '{"kind":"report_result","args":{"summary":"ok","artifact_ids":[]}}',
    '{"kind":"report_result","args":{"summary":"ok","artifact_ids":[],"check_operation_ids":[],"remaining_issues":[],"claimed_outcome":"maybe"}}',
    '{"kind":"report_result","args":{"summary":42,"artifact_ids":[],"check_operation_ids":[],"remaining_issues":[],"claimed_outcome":"partial"}}',
    '{"kind":"report_result","args":{"summary":"ok","artifact_ids":[],"check_operation_ids":[],"remaining_issues":[],"claimed_outcome":"partial","grant_id":"extra"}}',
    '{"kind":"report_result","kind":"report_result","args":{}}',
    '{"kind":"call_tool","args":{"tool_name":"python.exec","arguments":{"value":NaN}}}',
    '```json\n{"kind":"report_result","args":{}}\n```',
    '{"kind":"report_result","args":{"summary":"ok","artifact_ids":[],"check_operation_ids":[],"remaining_issues":[],"claimed_outcome":"partial"},"class_name":"Agent"}',
    '{"kind":"report_result","args":{"summary":"ok","artifact_ids":[],"check_operation_ids":[],"remaining_issues":[],"claimed_outcome":"partial"},"operation_id":"forged"}',
    "x" * 16385,
    '\ud800',
    '{"kind":"call_tool","args":{"tool_name":"python.exec","arguments":{"value":1e999}}}',
])
@pytest.mark.asyncio
async def test_invalid_output_is_recorded_without_repair_or_second_request(turn_factory, raw):
    agent, provider, inputs = turn_factory(raw)
    with pytest.raises(DecisionValidationError) as error:
        await agent.async_execute(action_name="DurableTurnAction", action_input_data=inputs)
    assert provider.request_count == 1
    assert error.value.record.status == "invalid_decision"
    assert error.value.record.identity.request_id == "request_00000000000040008000000000000001"
    assert len(agent.get_action("DurableTurnAction").request_records) == 1


class FileReadArgs(ModelProposal):
    path: RelativePath


def message_args(recipient="agent_00000000000040008000000000000001", **updates):
    return {
        "channel_id": "channel_00000000000040008000000000000001",
        "recipient_ids": [recipient], "message_type": "status", "body": "Ready",
        "correlation_id": None, "reply_to": None, "artifact_ids": [], **updates,
    }


@pytest.mark.parametrize(("kind", "args", "expected"), [
    ("call_tool", {"tool_name": "fs.read", "arguments": {"path": "input.txt"}}, None),
    ("call_tool", {"tool_name": "fs.delete", "arguments": {}}, "invalid_decision"),
    ("call_tool", {"tool_name": "FS.READ", "arguments": {}}, "invalid_decision"),
    ("call_tool", {"tool_name": "fs.read", "arguments": {"path": 5}}, "invalid_decision"),
    ("call_tool", {"tool_name": "fs.read", "arguments": {"path": "input.txt", "extra": 1}}, "invalid_decision"),
    ("send_message", message_args(), None),
    ("send_message", message_args("agent_00000000000040008000000000000002"), "invalid_decision"),
    ("send_message", message_args("../agent"), "invalid_decision"),
    ("send_message", message_args(artifact_ids=["artifact_00000000000040008000000000000002"]), "invalid_decision"),
])
@pytest.mark.asyncio
async def test_registry_and_reference_checks_precede_host_dispatch(
    turn_factory, decision_validator_factory, kind, args, expected,
):
    validator = decision_validator_factory(
        tool_argument_models={"fs.read": FileReadArgs},
        tool_reference_validators={"fs.read": lambda *_: True},
        known_reference_ids=frozenset({
            "agent_00000000000040008000000000000001",
            "channel_00000000000040008000000000000001",
        }),
        allowed_kinds=frozenset({"call_tool", "send_message"}),
    )
    agent, provider, inputs = turn_factory(json.dumps({"kind": kind, "args": args}), validator=validator)
    if expected:
        with pytest.raises(DecisionValidationError) as error:
            await agent.async_execute(action_name="DurableTurnAction", action_input_data=inputs)
        assert error.value.code == expected
    else:
        result = await agent.async_execute(action_name="DurableTurnAction", action_input_data=inputs)
        assert result.content.kind == kind
    assert provider.request_count == 1


@pytest.mark.asyncio
async def test_provider_error_is_bounded_and_does_not_expose_provider_text(turn_factory):
    agent, provider, inputs = turn_factory(provider=FakeProvider([RuntimeError("private-sentinel")]))
    with pytest.raises(TurnFailure) as error:
        await agent.async_execute(action_name="DurableTurnAction", action_input_data=inputs)
    assert error.value.code == "provider_error"
    assert "private-sentinel" not in str(error.value)
    assert error.value.record.status == "provider_error"
    assert provider.request_count == 1


@pytest.mark.asyncio
async def test_duplicate_request_is_rejected_before_a_second_model_call(turn_factory):
    agent, provider, inputs = turn_factory()
    await agent.async_execute(action_name="DurableTurnAction", action_input_data=inputs)
    with pytest.raises(TurnFailure, match="duplicate_request"):
        await agent.async_execute(action_name="DurableTurnAction", action_input_data=inputs)
    assert provider.request_count == 1


def test_missing_validator_fails_closed():
    with pytest.raises(TurnFailure, match="decision_validator_unavailable"):
        DurableTurnAction(None)


@pytest.mark.asyncio
async def test_mismatched_session_fails_before_request(turn_factory):
    agent, provider, inputs = turn_factory()
    inputs["identity"] = inputs["identity"].model_copy(update={
        "session_id": "session_00000000000040008000000000000002",
    })
    with pytest.raises(TurnFailure, match="session_mismatch"):
        await agent.async_execute(action_name="DurableTurnAction", action_input_data=inputs)
    assert provider.request_count == 0


@pytest.mark.asyncio
async def test_cancellation_is_preserved_and_records_the_consumed_attempt(turn_factory):
    entered = asyncio.Event()

    class WaitingFake(FakeProvider):
        async def single_generate_async(self, messages, **kwargs):
            self.single_generate(messages)
            entered.set()
            await asyncio.Future()

    agent, provider, inputs = turn_factory(provider=WaitingFake(["unused"]))
    pending = asyncio.create_task(agent.async_execute(
        action_name="DurableTurnAction", action_input_data=inputs,
    ))
    await entered.wait()
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert provider.request_count == 1
    record, = agent.get_action("DurableTurnAction").request_records
    assert record.status == "cancelled"


@pytest.mark.asyncio
async def test_cancel_before_provider_entry_does_not_invent_a_request(turn_factory):
    class CancelBeforeEntry(FakeProvider):
        async def single_generate_async(self, messages, **kwargs):
            raise asyncio.CancelledError

    agent, provider, inputs = turn_factory(provider=CancelBeforeEntry(["unused"]))
    with pytest.raises(asyncio.CancelledError):
        await agent.async_execute(action_name="DurableTurnAction", action_input_data=inputs)
    record, = agent.get_action("DurableTurnAction").request_records
    assert record.status == "cancelled"
    assert record.request_attempts == provider.request_count == 0


@pytest.mark.asyncio
async def test_same_session_cannot_run_overlapping_turns(turn_factory):
    entered, release = asyncio.Event(), asyncio.Event()

    class PausedFake(FakeProvider):
        async def single_generate_async(self, messages, **kwargs):
            response = self.single_generate(messages)
            entered.set()
            await release.wait()
            return response

    response = json.dumps({"kind": "report_result", "args": {
        "summary": "Pending acceptance.", "artifact_ids": [], "claimed_outcome": "partial",
        "check_operation_ids": [], "remaining_issues": [],
    }})
    agent, provider, inputs = turn_factory(provider=PausedFake([response]))
    pending = asyncio.create_task(agent.async_execute(
        action_name="DurableTurnAction", action_input_data=inputs,
    ))
    await entered.wait()
    other = {**inputs, "identity": inputs["identity"].model_copy(update={
        "request_id": "request_00000000000040008000000000000002",
    })}
    try:
        with pytest.raises(TurnFailure, match="turn_already_running"):
            await agent.async_execute(action_name="DurableTurnAction", action_input_data=other)
    finally:
        release.set()
        await pending
    assert provider.request_count == 1
    record, = agent.get_action("DurableTurnAction").request_records
    assert record.request_attempts == 1


def test_missing_host_authorization_fails_closed():
    with pytest.raises(TurnFailure, match="decision_validator_unavailable"):
        DecisionValidator()


def test_missing_typed_tool_reference_validator_fails_closed(decision_validator_factory):
    validator = decision_validator_factory(
        tool_argument_models={"fs.read": FileReadArgs},
        allowed_kinds=("call_tool",),
    )
    with pytest.raises(DecisionValidationError, match="invalid_decision"):
        validator.validate('{"kind":"call_tool","args":{"tool_name":"fs.read","arguments":{"path":"x"}}}')


@pytest.mark.parametrize(("update", "expected"), [
    ({}, None),
    ({"profile_id": "private_profile"}, "invalid_decision"),
    ({"input_artifact_ids": ["artifact_00000000000040008000000000000002"]}, "invalid_decision"),
    ({"depends_on": ["task_00000000000040008000000000000002"]}, "invalid_decision"),
    ({"requested_capabilities": ["fs.delete"]}, "invalid_decision"),
    ({"budget": {"max_model_calls": "2", "max_tokens": 200}}, "invalid_decision"),
    ({"budget": {"max_model_calls": True, "max_tokens": 200}}, "invalid_decision"),
    ({"deadline_seconds": 0}, "invalid_decision"),
    ({"grant_id": "model_authority"}, "invalid_decision"),
])
def test_child_request_shape_and_reference_scope(decision_validator_factory, update, expected):
    args = {
        "profile_id": "test_analyst_v1", "objective": "Analyze the authorized snapshot.",
        "acceptance_criteria": ["List reproducible edge cases."],
        "input_artifact_ids": ["artifact_00000000000040008000000000000001"],
        "requested_capabilities": ["fs.read"],
        "budget": {"max_model_calls": 2, "max_tokens": 200},
        "deadline_seconds": 180, "depends_on": [], **update,
    }
    validator = decision_validator_factory(
        known_profile_ids=frozenset({"test_analyst_v1"}),
        known_reference_ids=frozenset({"artifact_00000000000040008000000000000001"}),
        known_capabilities=frozenset({"fs.read"}),
        allowed_kinds=frozenset({"spawn_subagent"}),
    )
    raw = json.dumps({"kind": "spawn_subagent", "args": args})
    if expected:
        with pytest.raises(DecisionValidationError) as error:
            validator.validate(raw)
        assert error.value.code == expected
    else:
        assert validator.validate(raw).kind == "spawn_subagent"


@pytest.mark.parametrize(("task_id", "mode", "expected"), [
    ("task_00000000000040008000000000000001", "all", None),
    ("task_00000000000040008000000000000002", "any", "invalid_decision"),
    ("task_00000000000040008000000000000001", "invalid", "invalid_decision"),
])
def test_wait_decision_cannot_reference_unlisted_tasks(
    decision_validator_factory, task_id, mode, expected,
):
    validator = decision_validator_factory(
        known_reference_ids=frozenset({"task_00000000000040008000000000000001"}),
        allowed_kinds=("wait_for",),
    )
    raw = json.dumps({"kind": "wait_for", "args": {
        "task_ids": [task_id], "correlation_id": None, "mode": mode, "deadline_seconds": 30,
    }})
    if expected:
        with pytest.raises(DecisionValidationError) as error:
            validator.validate(raw)
        assert error.value.code == expected
    else:
        assert validator.validate(raw).kind == "wait_for"


@pytest.mark.asyncio
async def test_action_direct_call_supports_return_prompt_false(turn_factory):
    agent, provider, inputs = turn_factory()
    result = await agent.get_action("DurableTurnAction").async_execute(llm=provider, inputs=inputs)
    assert result.kind == "report_result"
    assert provider.request_count == 1


@pytest.mark.asyncio
async def test_unlisted_operation_is_rejected_even_with_a_valid_schema(
    turn_factory, decision_validator_factory,
):
    response = '{"kind":"call_tool","args":{"tool_name":"fs.read","arguments":{"path":"x"}}}'
    validator = decision_validator_factory(
        tool_argument_models={"fs.read": FileReadArgs},
        tool_reference_validators={"fs.read": lambda *_: True},
    )
    agent, provider, inputs = turn_factory(response, validator=validator)
    with pytest.raises(DecisionValidationError, match="operation_not_allowed"):
        await agent.async_execute(action_name="DurableTurnAction", action_input_data=inputs)
    assert provider.request_count == 1


@pytest.mark.asyncio
async def test_host_denial_is_recorded_without_disclosing_authorization_details(
    turn_factory, decision_validator_factory,
):
    def deny(_):
        raise RuntimeError("private-host-sentinel")

    validator = decision_validator_factory(authorize=deny)
    agent, provider, inputs = turn_factory(validator=validator)
    with pytest.raises(DecisionValidationError, match="unauthorized") as error:
        await agent.async_execute(action_name="DurableTurnAction", action_input_data=inputs)
    assert provider.request_count == 1
    assert error.value.record.error_code == "unauthorized"
    assert "private-host-sentinel" not in str(error.value)


def test_shared_contract_rejects_draft_result_fields(decision_validator_factory):
    raw = json.dumps({"kind": "report_result", "args": {
        "summary": "A claim is not acceptance.", "artifact_ids": [],
        "check_operation_ids": [], "remaining_issues": [], "claimed_outcome": "succeeded",
    }})
    with pytest.raises(DecisionValidationError, match="invalid_decision"):
        decision_validator_factory().validate(raw)


def test_host_identity_copies_require_shared_uuid4_identifiers(turn_factory):
    _, provider, inputs = turn_factory()
    with pytest.raises(ValidationError):
        inputs["identity"].model_copy(update={"request_id": "model_supplied_identity"})
    assert provider.request_count == 0


def test_tool_proposal_copies_recheck_live_host_authorization(decision_validator_factory):
    authority = {"allowed": True}
    validator = decision_validator_factory(
        allowed_kinds=("call_tool",), tool_argument_models={"fs.read": FileReadArgs},
        tool_reference_validators={"fs.read": lambda *_: True},
        authorize=lambda _: authority["allowed"],
    )
    decision = validator.validate(json.dumps({"kind": "call_tool", "args": {
        "tool_name": "fs.read", "arguments": {"path": "input.txt"},
    }}))
    authority["allowed"] = False
    with pytest.raises(ValueError, match="current authority"):
        decision.model_copy(deep=True)


@pytest.mark.asyncio
async def test_host_existence_registry_is_not_exposed_as_authorized_prompt_context(
    turn_factory, decision_validator_factory,
):
    private_id = "artifact_00000000000040008000000000000002"
    base = decision_validator_factory(
        known_reference_ids=frozenset({private_id}),
        known_profile_ids=frozenset({"private_profile_sentinel"}),
        known_capabilities=frozenset({"private.capability"}),
        tool_argument_models={"private.tool": FileReadArgs},
    )
    agent, provider, inputs = turn_factory(validator=base)
    result = await agent.async_execute(action_name="DurableTurnAction", action_input_data=inputs)
    assert private_id not in result.prompt
    assert "private_profile_sentinel" not in result.prompt
    assert "private.capability" not in result.prompt
    assert "private.tool" not in result.prompt
    assert provider.request_count == 1


def test_visible_prompt_hints_are_explicit_registered_subsets(decision_validator_factory):
    context = decision_validator_factory(
        known_profile_ids=frozenset({"worker"}),
        tool_argument_models={"fs.read": FileReadArgs},
    ).context
    validator = DecisionValidator(
        context=context, visible_profile_ids=frozenset({"worker"}),
        visible_tool_names=frozenset({"fs.read"}),
    )
    assert validator.visible_profile_ids == frozenset({"worker"})
    assert set(validator.tool_definitions()) == {"fs.read"}
    with pytest.raises(ValueError, match="registered host values"):
        DecisionValidator(context=context, visible_profile_ids=frozenset({"unknown"}))
