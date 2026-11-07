"""One request, strict decisions, safe failure and real Agent/Action integration."""

import asyncio
import json

import pytest

from evoagentx.actions.action import Action, ActionOutput
from evoagentx.agents.agent import Agent
from macp.adapters.fake import FakeProvider
from macp.adapters.provider_usage import DecisionValidationError, TurnFailure
from macp.agents.decisions import DecisionValidator
from macp.agents.turn_action import DurableTurnAction
from macp.contracts.decisions import SCHEMA_VERSION, TURN_DECISION_ADAPTER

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
    assert TURN_DECISION_ADAPTER.validate_python(message.content) is message.content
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
    '{"kind":"report_result","args":{"summary":"ok","artifact_ids":[],"claimed_outcome":"maybe"}}',
    '{"kind":"report_result","args":{"summary":42,"artifact_ids":[],"claimed_outcome":"partial"}}',
    '{"kind":"report_result","args":{"summary":"ok","artifact_ids":[],"claimed_outcome":"partial","grant_id":"extra"}}',
    '{"kind":"report_result","kind":"report_result","args":{}}',
    '{"kind":"call_tool","args":{"tool_name":"python.exec","arguments":{"value":NaN}}}',
    '```json\n{"kind":"report_result","args":{}}\n```',
    '{"kind":"report_result","args":{"summary":"ok","artifact_ids":[],"claimed_outcome":"partial"},"class_name":"Agent"}',
    '{"kind":"report_result","args":{"summary":"ok","artifact_ids":[],"claimed_outcome":"partial"},"operation_id":"forged"}',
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
    assert error.value.record.identity.request_id == "request_one"
    assert len(agent.get_action("DurableTurnAction").request_records) == 1


TOOL_SCHEMA = {
    "type": "object", "properties": {"path": {"type": "string"}},
    "required": ["path"], "additionalProperties": False,
}


@pytest.mark.parametrize(("kind", "args", "expected"), [
    ("call_tool", {"tool_name": "fs.read", "arguments": {"path": "input.txt"}}, None),
    ("call_tool", {"tool_name": "fs.delete", "arguments": {}}, "unknown_tool"),
    ("call_tool", {"tool_name": "FS.READ", "arguments": {}}, "invalid_decision"),
    ("call_tool", {"tool_name": "fs.read", "arguments": {"path": 5}}, "invalid_tool_arguments"),
    ("call_tool", {"tool_name": "fs.read", "arguments": {"path": "input.txt", "extra": 1}}, "invalid_tool_arguments"),
    ("send_message", {"recipient_id": "agent_parent", "body": "Ready", "artifact_ids": []}, None),
    ("send_message", {"recipient_id": "agent_private", "body": "Ready", "artifact_ids": []}, "unknown_recipient"),
    ("send_message", {"recipient_id": "../agent", "body": "Ready", "artifact_ids": []}, "invalid_decision"),
    ("send_message", {"recipient_id": "agent_parent", "body": "Ready", "artifact_ids": ["artifact_secret"]}, "unknown_artifact"),
])
@pytest.mark.asyncio
async def test_registry_and_reference_checks_precede_host_dispatch(turn_factory, kind, args, expected):
    validator = DecisionValidator(
        tool_schemas={"fs.read": TOOL_SCHEMA}, recipient_ids=frozenset({"agent_parent"}),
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
    inputs["identity"] = inputs["identity"].model_copy(update={"session_id": "another_session"})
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
    }})
    agent, provider, inputs = turn_factory(provider=PausedFake([response]))
    pending = asyncio.create_task(agent.async_execute(
        action_name="DurableTurnAction", action_input_data=inputs,
    ))
    await entered.wait()
    other = {**inputs, "identity": inputs["identity"].model_copy(update={"request_id": "request_two"})}
    try:
        with pytest.raises(TurnFailure, match="turn_already_running"):
            await agent.async_execute(action_name="DurableTurnAction", action_input_data=other)
    finally:
        release.set()
        await pending
    assert provider.request_count == 1
    record, = agent.get_action("DurableTurnAction").request_records
    assert record.request_attempts == 1


def test_tool_schema_configuration_cannot_silently_disable_validation():
    with pytest.raises(ValueError, match="forbid unknown"):
        DecisionValidator(tool_schemas={"fs.read": {"type": "object"}})


def test_remote_schema_references_fail_without_network():
    schema = {**TOOL_SCHEMA, "$ref": "https://schema.invalid/private.json"}
    validator = DecisionValidator(
        tool_schemas={"fs.read": schema}, allowed_kinds=frozenset({"call_tool"}),
    )
    with pytest.raises(TurnFailure, match="tool_validator_unavailable"):
        validator.validate('{"kind":"call_tool","args":{"tool_name":"fs.read","arguments":{"path":"x"}}}')


@pytest.mark.parametrize(("update", "expected"), [
    ({}, None),
    ({"profile_id": "private_profile"}, "unknown_profile"),
    ({"input_artifact_ids": ["artifact_private"]}, "unknown_artifact"),
    ({"depends_on": ["task_private"]}, "unknown_task"),
    ({"requested_capabilities": ["fs.delete"]}, "unknown_capability"),
    ({"budget": {"max_model_calls": "2", "max_tokens": 200}}, "invalid_decision"),
    ({"budget": {"max_model_calls": True, "max_tokens": 200}}, "invalid_decision"),
    ({"deadline_seconds": 0}, "invalid_decision"),
    ({"grant_id": "model_authority"}, "invalid_decision"),
])
def test_child_request_shape_and_reference_scope(update, expected):
    args = {
        "profile_id": "test_analyst_v1", "objective": "Analyze the authorized snapshot.",
        "acceptance_criteria": ["List reproducible edge cases."],
        "input_artifact_ids": ["artifact_snapshot_001"],
        "requested_capabilities": ["fs.read"],
        "budget": {"max_model_calls": 2, "max_tokens": 200},
        "deadline_seconds": 180, "depends_on": [], **update,
    }
    validator = DecisionValidator(
        profile_ids=frozenset({"test_analyst_v1"}),
        artifact_ids=frozenset({"artifact_snapshot_001"}), capabilities=frozenset({"fs.read"}),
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
    ("task_child", "all", None), ("task_private", "any", "unknown_task"),
    ("task_child", "invalid", "invalid_decision"),
])
def test_wait_decision_cannot_reference_unlisted_tasks(task_id, mode, expected):
    validator = DecisionValidator(
        task_ids=frozenset({"task_child"}), allowed_kinds=frozenset({"wait_for"}),
    )
    raw = json.dumps({"kind": "wait_for", "args": {
        "task_ids": [task_id], "mode": mode, "deadline_seconds": 30,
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
async def test_unlisted_operation_is_rejected_even_with_a_valid_schema(turn_factory):
    response = '{"kind":"call_tool","args":{"tool_name":"fs.read","arguments":{"path":"x"}}}'
    agent, provider, inputs = turn_factory(response)
    with pytest.raises(DecisionValidationError, match="operation_not_allowed"):
        await agent.async_execute(action_name="DurableTurnAction", action_input_data=inputs)
    assert provider.request_count == 1
