"""Stable display identities never reuse runtime identities or issue a grant."""

import json

import pytest
from pydantic import ValidationError

from macp.adapters.provider_usage import TurnFailure
from macp.workspace.teammates import (
    DEFAULT_TEAMMATES,
    TeammateBinding,
    TeammateRegistry,
)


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
