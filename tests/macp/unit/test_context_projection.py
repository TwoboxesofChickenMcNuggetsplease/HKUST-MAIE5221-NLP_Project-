"""Authorized inputs stay bounded and never inherit a parent's transcript."""

import pytest

from evoagentx.core.message import Message
from macp.adapters.provider_usage import TurnFailure
from macp.messaging.context import (
    ArtifactPreview,
    Observation,
    TaskContext,
    project_context,
)

pytestmark = pytest.mark.usefixtures("deny_network")


def assignment(**updates):
    return TaskContext(**{
        "session_id": "session_00000000000040008000000000000001",
        "objective": "Inspect the authorized input.",
        "profile_id": "coder", "profile_version": "coder_v1",
        "input_artifact_ids": ("artifact_00000000000040008000000000000001",), **updates,
    })


def test_only_explicit_artifacts_and_bounded_recent_observations_are_projected():
    public = ArtifactPreview(
        artifact_id="artifact_00000000000040008000000000000001", sha256="a" * 64, preview="x" * 2000,
    )
    secret = ArtifactPreview(
        artifact_id="artifact_00000000000040008000000000000002", sha256="b" * 64,
        preview="private-sentinel",
    )
    observations = tuple(
        Observation(operation_id=f"operation_{index:064x}", safe_summary="y" * 800)
        for index in range(12)
    )
    source = {public.artifact_id: public, secret.artifact_id: secret}
    context = project_context(assignment(), source, observations)
    source.clear()
    assert len(context.artifacts) == 1
    assert context.artifacts[0] is not public
    assert len(context.artifacts[0].preview) == 1024
    assert len(public.preview) == 2000
    assert context.recent_observations[0].operation_id == f"operation_{4:064x}"
    assert len(context.recent_observations) == 8
    assert len(context.recent_observations[0].safe_summary) == 512
    assert "private-sentinel" not in context.model_dump_json()


def test_missing_or_misbound_artifact_is_not_replaced_with_unfiltered_input():
    for source in ({}, {"artifact_00000000000040008000000000000001": ArtifactPreview(
        artifact_id="artifact_00000000000040008000000000000002", sha256="a" * 64,
        preview="private-sentinel",
    )}):
        with pytest.raises(TurnFailure, match="authorized_input_unavailable"):
            project_context(assignment(), source)


def test_context_limit_is_enforced_before_the_provider_is_called():
    with pytest.raises(TurnFailure, match="context_limit_exceeded"):
        project_context(assignment(input_artifact_ids=(), objective="x" * 2000), {}, max_context_bytes=512)


@pytest.mark.asyncio
async def test_sibling_agents_have_fresh_memory_and_no_private_history(turn_factory):
    parent, parent_provider, parent_inputs = turn_factory(session_id="session_parent")
    child, child_provider, child_inputs = turn_factory(session_id="session_child")
    assert parent.name != child.name
    assert parent.short_term_memory is not child.short_term_memory
    parent.short_term_memory.add_message(Message(content="parent-private-sentinel"))
    await child.async_execute(action_name="DurableTurnAction", action_input_data=child_inputs)
    assert parent_provider.request_count == 0
    assert child_provider.request_count == 1
    assert "parent-private-sentinel" not in str(child_provider.requests)
    assert parent_inputs["context"] is not child_inputs["context"]


@pytest.mark.asyncio
async def test_foreign_session_cannot_be_run_through_an_existing_agent(turn_factory):
    first, provider, _ = turn_factory(session_id="session_first")
    _, _, other_inputs = turn_factory(session_id="session_other")
    with pytest.raises(TurnFailure, match="assignment_mismatch"):
        await first.async_execute(action_name="DurableTurnAction", action_input_data=other_inputs)
    assert provider.request_count == 0


@pytest.mark.asyncio
async def test_parent_memory_cannot_trigger_extra_context_extraction(turn_factory, monkeypatch):
    agent, provider, inputs = turn_factory()

    def forbidden(*args, **kwargs):
        raise AssertionError("Hidden context extraction must never run.")

    monkeypatch.setattr(type(agent), "get_action_inputs", forbidden)
    await agent.async_execute(action_name="DurableTurnAction", action_input_data=inputs)
    assert provider.request_count == 1


@pytest.mark.asyncio
async def test_directly_supplied_context_cannot_include_an_unlisted_preview(turn_factory):
    agent, provider, inputs = turn_factory()
    private = ArtifactPreview(
        artifact_id="artifact_00000000000040008000000000000002", sha256="b" * 64,
        preview="private-sentinel",
    )
    inputs["context"] = inputs["context"].model_copy(update={"artifacts": (private,)})
    with pytest.raises(TurnFailure, match="context_scope_mismatch"):
        await agent.async_execute(action_name="DurableTurnAction", action_input_data=inputs)
    assert provider.request_count == 0
