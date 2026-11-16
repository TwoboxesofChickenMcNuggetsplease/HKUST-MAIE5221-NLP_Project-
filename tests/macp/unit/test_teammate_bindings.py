"""Stable display identities never reuse runtime identities or issue a grant."""

import json

import pytest
from pydantic import ValidationError

from macp.adapters.provider_usage import TurnFailure
from macp.workspace.coder_demo import (
    make_demo_case,
    request_identity,
)
from macp.workspace.context_adapter import project_workspace_context
from macp.workspace.teammates import (
    DEFAULT_TEAMMATES,
    TeammateBinding,
    TeammateRegistry,
)


def test_stable_teammate_two_items_have_private_runtime_records(workspace_demo):
    first = workspace_demo
    second = make_demo_case(2, first.registry)
    assert first.binding.source.teammate_id == second.binding.source.teammate_id
    for field in ("session_id", "agent_id", "grant_id"):
        assert getattr(first.binding.session, field) != getattr(
            second.binding.session, field
        )
    assert first.worker.agent is not second.worker.agent
    assert (
        first.worker.agent.short_term_memory
        is not second.worker.agent.short_term_memory
    )
    assert first.worker.provider is not second.worker.provider
    assert first.worker.agent.get_action(
        "DurableTurnAction"
    ) is not second.worker.agent.get_action("DurableTurnAction")
    assert (
        request_identity(first.binding, 0).request_id
        != request_identity(second.binding, 0).request_id
    )
    assert (
        request_identity(first.binding, 0).budget_reservation_id
        != request_identity(second.binding, 0).budget_reservation_id
    )


def test_registered_reviewer_has_no_week2_execution(workspace_demo):
    coder, reviewer = DEFAULT_TEAMMATES
    assert {profile.role for profile in workspace_demo.registry.profiles} == {
        "coder",
        "reviewer",
    }
    original = workspace_demo.binding
    binding = original.model_copy(
        update={
            "source": original.source.model_copy(
                update={"teammate_id": reviewer.teammate_id}
            ),
            "teammate": reviewer,
            "session": original.session.model_copy(
                update={
                    "profile_id": reviewer.profile_id,
                    "profile_version": reviewer.profile_version,
                }
            ),
        }
    )
    from macp.agents.runner import SingleTurnRunner

    # Host supplies the authorized projection; a valid role still cannot enable execution.
    projection = project_workspace_context(original, host=workspace_demo.host)
    projection = projection.model_copy(update={"binding": binding})
    with pytest.raises(TurnFailure, match="reviewer_execution_deferred"):
        SingleTurnRunner(
            binding,
            projection,
            workspace_demo.worker.provider,
            workspace_demo.host.validator(),
        )
    assert coder.profile_id != reviewer.profile_id


@pytest.mark.parametrize(
    "field", ["run", "task", "attempt", "session", "grant", "profile", "depth"]
)
def test_cross_record_binding_mismatch_is_rejected(workspace_demo, field):
    binding = workspace_demo.binding
    payload = binding.model_dump(mode="json")
    from macp.workspace.coder_demo import demo_id

    changes = {
        "run": ("task", "run_id", demo_id("run", 99)),
        "task": ("attempt", "task_id", demo_id("task", 99)),
        "attempt": ("attempt", "generation", 1),
        "session": ("task", "assignee", demo_id("session", 99)),
        "grant": ("grant", "subject_id", demo_id("agent", 99)),
        "profile": ("session", "profile_version", "unregistered_v2"),
        "depth": ("session", "depth", 2),
    }
    record, key, value = changes[field]
    payload[record][key] = value
    with pytest.raises(ValidationError):
        TeammateBinding.model_validate_json(json.dumps(payload))


def test_exact_binding_replay_does_not_create_a_second_worker(workspace_demo):
    demo = workspace_demo
    original = demo.binding
    replay = demo.registry.bind(
        original.source,
        run=original.run,
        task=original.task,
        attempt=original.attempt,
        session=original.session,
        grant=original.grant,
    )
    assert replay is original
    assert demo.worker.provider.request_count == 0


def test_identity_and_grant_reuse_fails_before_worker_construction(workspace_demo):
    original = workspace_demo.binding
    source = original.source.model_copy(update={"work_item_id": "another_item"})
    with pytest.raises(TurnFailure, match="execution_identity_reused"):
        workspace_demo.registry.bind(
            source,
            run=original.run,
            task=original.task,
            attempt=original.attempt,
            session=original.session,
            grant=original.grant,
        )
    assert workspace_demo.worker.provider.request_count == 0


def test_worker_cannot_be_constructed_twice(workspace_demo):
    demo = workspace_demo
    projection = project_workspace_context(demo.binding, host=demo.host)
    with pytest.raises(TurnFailure, match="worker_already_created"):
        demo.registry.create_runner(
            demo.binding, projection, demo.host.validator(), demo.responses
        )


def test_unknown_teammate_and_duplicate_registration_are_rejected(workspace_demo):
    binding = workspace_demo.binding
    with pytest.raises(TurnFailure, match="unknown_teammate"):
        TeammateRegistry(()).bind(
            binding.source,
            run=binding.run,
            task=binding.task,
            attempt=binding.attempt,
            session=binding.session,
            grant=binding.grant,
        )
    with pytest.raises(ValueError, match="unique"):
        TeammateRegistry((DEFAULT_TEAMMATES[0], DEFAULT_TEAMMATES[0]))
