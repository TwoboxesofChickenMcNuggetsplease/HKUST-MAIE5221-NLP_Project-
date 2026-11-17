"""Authorized thread projection preserves provenance and bounds only previews."""

import hashlib
import json

import pytest

from macp.adapters.provider_usage import TurnFailure
from macp.workspace.coder_demo import demo_id, make_demo_case
from macp.workspace.context_adapter import project_workspace_context


def test_workspace_keys_stay_outside_v1_context_and_reference_hints(workspace_demo):
    demo = workspace_demo
    projection = project_workspace_context(
        demo.binding, host=demo.host, messages=(demo.host.source,)
    )
    payload = projection.context.model_dump_json()
    objective = json.loads(projection.context.assignment.objective)
    assert objective["objective"] == demo.binding.task.objective
    assert objective["thread_input_revision"] == demo.binding.source.input_revision
    assert objective["thread_messages"][0]["message_id"] == demo.host.source.message_id
    assert (
        projection.messages[0].source.workspace_message_id
        == demo.host.source.workspace_message_id
    )
    assert (
        projection.messages[0].message_sha256
        == hashlib.sha256(
            demo.host.message.model_dump_json().encode(),
        ).hexdigest()
    )
    for key in (
        demo.binding.source.teammate_id,
        demo.binding.source.thread_id,
        demo.host.source.workspace_message_id,
    ):
        assert key not in payload
        assert key not in demo.host.validator().visible_reference_ids


def test_long_message_preview_keeps_full_host_record_hash(workspace_demo):
    demo = workspace_demo
    demo.host.message = demo.host.message.model_copy(
        update={"body": "x" * 4096 + "FULL_EVIDENCE_END"}
    )
    projection = project_workspace_context(
        demo.binding, host=demo.host, messages=(demo.host.source,)
    )
    assert projection.messages[0].truncated
    assert (
        len(
            json.loads(projection.context.assignment.objective)["thread_messages"][0][
                "body"
            ]
        )
        == 512
    )
    assert "FULL_EVIDENCE_END" not in projection.context.model_dump_json()
    assert demo.host.message.body.endswith("FULL_EVIDENCE_END")
    assert (
        projection.messages[0].message_sha256
        == hashlib.sha256(demo.host.message.model_dump_json().encode()).hexdigest()
    )


@pytest.mark.parametrize("case", ["run", "task", "recipient", "channel", "artifact"])
def test_wrong_runtime_scope_is_rejected(workspace_demo, case):
    demo = workspace_demo
    updates = {
        "run": {"run_id": demo_id("run", 99)},
        "task": {"task_id": demo_id("task", 99)},
        "recipient": {"recipient_ids": (demo_id("agent", 99),)},
        "channel": {"channel_id": demo_id("channel", 99)},
        "artifact": {"artifact_ids": (demo_id("artifact", 99),)},
    }
    demo.host.message = demo.host.message.model_copy(update=updates[case])
    with pytest.raises(TurnFailure, match="message_scope_mismatch"):
        project_workspace_context(
            demo.binding, host=demo.host, messages=(demo.host.source,)
        )
    assert demo.worker.provider.request_count == 0


def test_membership_denial_and_future_revision_are_closed(workspace_demo):
    demo = workspace_demo
    demo.host.allow_context = False
    with pytest.raises(TurnFailure, match="context_unauthorized"):
        project_workspace_context(
            demo.binding, host=demo.host, messages=(demo.host.source,)
        )
    demo.host.allow_context = True
    future = demo.host.source.model_copy(update={"input_revision": 2})
    with pytest.raises(TurnFailure, match="thread_revision_mismatch"):
        project_workspace_context(demo.binding, host=demo.host, messages=(future,))


def test_one_teammate_cannot_read_another_assignments_context(workspace_demo):
    other = make_demo_case(2, workspace_demo.registry)
    with pytest.raises(TurnFailure, match="context_unauthorized"):
        project_workspace_context(
            other.binding,
            host=workspace_demo.host,
            messages=(workspace_demo.host.source,),
        )


@pytest.mark.parametrize("kind", ["message", "artifact", "observation"])
def test_unavailable_authorized_reference_is_typed(workspace_demo, monkeypatch, kind):
    demo = workspace_demo
    method = {
        "message": "resolve_message",
        "artifact": "resolve_artifact",
        "observation": "resolve_observation",
    }[kind]
    monkeypatch.setattr(demo.host, method, lambda *_: None)
    expected = {
        "message": "authorized_message_unavailable",
        "artifact": "authorized_input_unavailable",
        "observation": "authorized_observation_unavailable",
    }[kind]
    with pytest.raises(TurnFailure, match=expected):
        project_workspace_context(
            demo.binding,
            host=demo.host,
            messages=(demo.host.source,),
            observation_ids=(demo.host.check_id,) if kind == "observation" else (),
        )


def test_resolver_outage_does_not_expose_private_details(workspace_demo, monkeypatch):
    def unavailable(*_):
        raise RuntimeError("private-host-secret")

    monkeypatch.setattr(workspace_demo.host, "authorize_context", unavailable)
    with pytest.raises(TurnFailure, match="context_resolution_unavailable") as error:
        project_workspace_context(workspace_demo.binding, host=workspace_demo.host)
    assert "private-host-secret" not in str(error.value)


def test_duplicate_reference_and_context_limit_fail_before_requests(workspace_demo):
    demo = workspace_demo
    with pytest.raises(TurnFailure, match="duplicate_context_reference"):
        project_workspace_context(
            demo.binding, host=demo.host, messages=(demo.host.source,) * 2
        )
    with pytest.raises(TurnFailure, match="context_limit_exceeded"):
        project_workspace_context(
            demo.binding,
            host=demo.host,
            messages=(demo.host.source,),
            max_context_bytes=512,
        )
    assert demo.worker.provider.request_count == 0


def test_observed_failure_and_unknown_fields_are_preserved(workspace_demo):
    from macp.contracts.handoff import OperationObservation

    demo = workspace_demo
    observed = OperationObservation(
        operation_id=demo.host.check_id,
        ok=False,
        error_code="timeout",
        stdout=None,
        stderr=None,
        exit_code=None,
        timed_out=True,
        duration_ms=None,
        safe_summary="The isolated job timed out.",
    )
    demo.host.observations[observed.operation_id] = observed
    projected = project_workspace_context(
        demo.binding, host=demo.host, observation_ids=(observed.operation_id,)
    )
    summary = json.loads(projected.context.recent_observations[0].safe_summary)
    assert summary["ok"] is False and summary["timed_out"] is True
    assert summary["exit_code"] is None
    assert projected.observation_ids == (observed.operation_id,)


@pytest.mark.parametrize("denied_old_message", [False, True])
def test_bounded_history_still_authorizes_omitted_messages(
    workspace_demo, monkeypatch, denied_old_message
):
    demo = workspace_demo
    references, records = [], {}
    for index in range(10):
        message_id = demo_id("message", 100 + index)
        reference = demo.host.source.model_copy(
            update={
                "workspace_message_id": f"workspace_message_history_{index}",
                "message_id": message_id,
            }
        )
        references.append(reference)
        records[message_id] = demo.host.message.model_copy(
            update={
                "message_id": message_id,
                "channel_sequence": index + 1,
                "body": f"HISTORY_SENTINEL_{index}",
            }
        )
    if denied_old_message:
        records.pop(references[0].message_id)
    monkeypatch.setattr(
        demo.host, "resolve_message", lambda _, source: records.get(source.message_id)
    )
    if denied_old_message:
        with pytest.raises(TurnFailure, match="authorized_message_unavailable"):
            project_workspace_context(
                demo.binding, host=demo.host, messages=tuple(references)
            )
        return
    result = project_workspace_context(
        demo.binding, host=demo.host, messages=tuple(references)
    )
    assert len(result.messages) == 10
    assert sum(item.included for item in result.messages) == 8
    assert "HISTORY_SENTINEL_0" not in result.context.assignment.objective
    assert "HISTORY_SENTINEL_9" in result.context.assignment.objective
