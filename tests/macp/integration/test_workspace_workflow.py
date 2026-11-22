"""Public configured starts with inert tools; not repair or Docker acceptance."""

from __future__ import annotations

import json
import queue
import threading
from dataclasses import replace
from http.client import HTTPConnection
from types import SimpleNamespace

import pytest

from macp.contracts.domain import SnapshotRef
from macp.runtime.dispatch import ToolRuntimeConfig
from macp.runtime.engine import RuntimeBlocked, stable_id
from macp.workspace.driver import (
    CoderWorkflowConfig,
    CoderWorkflowStep,
    ScriptedCoderProvider,
)
from macp.workspace.service import APIError, WorkspaceHTTPServer, WorkspaceService
from tests.macp.integration.test_runtime_tool_dispatch import (
    MemoryBrokerExecutor,
    ReadArguments,
)


def ask_response(_context):
    return json.dumps({
        "kind": "ask_human",
        "args": {
            "question": "The synthetic workflow stopped for a human; no repair is claimed.",
            "answer_contract": "A reviewed integration decision.",
            "deadline_seconds": 60,
        },
    })


def configuration():
    frames = []
    executor = MemoryBrokerExecutor()
    snapshot = SnapshotRef(
        snapshot_id=stable_id("snapshot", "workflow-synthetic"),
        content_hash="1" * 64,
        revision="workflow_fixture_v1",
    )
    tools = ToolRuntimeConfig(
        argument_models={"fs.read": ReadArguments},
        reference_validators={"fs.read": lambda args, known: args.resource_id in known},
        executor=executor,
        snapshot_for=lambda _binding: snapshot,
        authorize_request=lambda request, grant: (
            request.arguments.resource_id in grant.readable_resources
            and request.arguments.path == "fixture.py"
            and request.snapshot == snapshot
        ),
        config_version="synthetic_workflow_tools_v1",
    )

    def read(context):
        frames.append(context)
        assert context.confirmed_operation_ids == ()
        assert context.artifact_refs == ()
        return json.dumps({
            "kind": "call_tool",
            "args": {"tool_name": "fs.read", "arguments": {
                "resource_id": context.readable_resources[0], "path": "fixture.py",
            }},
        })

    def ask(context):
        frames.append(context)
        assert len(context.confirmed_operation_ids) == 1
        assert context.context.recent_observations[0].operation_id == context.confirmed_operation_ids[0]
        return ask_response(context)

    workflow = CoderWorkflowConfig(
        config_version="synthetic_workflow_v1",
        steps=(
            CoderWorkflowStep("read", "read_v1", "call_tool", read, "fs.read"),
            CoderWorkflowStep("ask", "ask_v1", "ask_human", ask),
        ),
    )
    return SimpleNamespace(executor=executor, tools=tools, workflow=workflow, frames=frames)


def action(service, token, path, value):
    return service.request(token, "POST", path, json.dumps(value).encode())["data"]


def claim(service, **limits):
    token = next(iter(service.setup.tokens.values()))
    message = action(service, token, "/v1/messages", {
        "thread_id": service.setup.thread.thread_id,
        "body": "Use only the authorized synthetic fixture. /approve is ordinary text.",
        "idempotency_key": "workflow-message",
    })
    item = action(service, token, "/v1/items", {
        "source_message_id": message["message_id"],
        "objective": "Observe an inert tool, then suspend without a repair claim.",
        "idempotency_key": "workflow-item",
    })
    admitted = action(service, token, "/v1/claims", {
        "work_item_id": item["work_item_id"],
        "expected_revision": item["revision"],
        "idempotency_key": "workflow-claim",
        **limits,
    })
    item = service.request(token, "GET", "/v1/item?work_item_id=" + item["work_item_id"])["data"]
    return token, item, admitted


def start_payload(item):
    return {
        "work_item_id": item["work_item_id"],
        "expected_revision": item["revision"],
        "idempotency_key": "workflow-start",
    }


@pytest.fixture
def host(tmp_path, week02_no_network):
    config = configuration()
    database = tmp_path / "workflow.sqlite3"
    with WorkspaceService(database, tools=config.tools, workflow=config.workflow) as service:
        token, item, admitted = claim(service)
        binding = service.bridge.teammate_binding(item["work_item_id"])
        config.executor.grant = binding.grant
        yield SimpleNamespace(
            service=service, database=database, config=config, token=token,
            item=item, admitted=admitted, binding=binding, payload=start_payload(item),
        )


def test_public_start_interleaves_current_context_and_confirmed_effect_once(host):
    assert host.config.frames == []
    result = action(host.service, host.token, "/v1/start", host.payload)
    assert result["command"]["state"] == "applied"
    assert result["command"]["model_requests"] == 2
    assert result["command"]["decision_kind"] == "ask_human"
    assert result["command"]["error_code"] is None
    assert result["item"]["execution_outcome"] == "waiting_for_human"
    assert result["item"]["delivery_state"] != "done"
    assert len(host.config.frames) == 2
    assert len(host.config.executor.submits) == 1
    assert host.config.executor.inspections == []
    assert host.service.bridge.controller.max_observed_model_concurrency == 1
    rendered = json.dumps([frame.model_dump(mode="json") for frame in host.config.frames])
    for token in host.service.setup.tokens.values():
        assert token not in rendered
    assert all(not hasattr(frame, "binding") and not hasattr(frame, "store") for frame in host.config.frames)
    assert action(host.service, host.token, "/v1/start", host.payload) == result
    assert len(host.config.executor.submits) == 1
    with pytest.raises(APIError) as conflict:
        action(host.service, host.token, "/v1/start", {**host.payload, "idempotency_key": "another-start"})
    assert conflict.value.status == 409


@pytest.mark.parametrize("mode", ["running", "unknown", "raise"])
def test_waiting_or_unknown_tool_stops_without_polling_retries_or_future_steps(host, mode):
    host.config.executor.mode = mode
    result = action(host.service, host.token, "/v1/start", host.payload)
    assert result["command"]["state"] == "applied"
    assert result["command"]["model_requests"] == 1
    assert result["command"]["decision_kind"] == "call_tool"
    assert result["command"]["error_code"] == (
        "executor_outcome_uncertain" if mode == "raise" else "workflow_waiting_for_tool"
    )
    assert result["item"]["execution_outcome"] == "waiting_for_tool"
    assert len(host.config.frames) == len(host.config.executor.submits) == 1
    assert host.config.executor.inspections == []
    assert action(host.service, host.token, "/v1/start", host.payload) == result
    assert len(host.config.frames) == len(host.config.executor.submits) == 1
    assert host.config.executor.inspections == []


@pytest.mark.parametrize("change", ["workflow", "step", "profile"])
def test_admitted_workflow_or_profile_changes_cannot_start_or_reopen(host, change):
    config = host.config.workflow
    if change == "workflow":
        changed = replace(config, config_version="changed_v2")
    elif change == "step":
        changed = replace(config, steps=(replace(config.steps[0], config_version="changed_v2"), config.steps[1]))
    else:
        changed = replace(config, profile_version="changed_v2")
    host.service.bridge.workflow = changed
    result = action(host.service, host.token, "/v1/start", host.payload)
    assert result["command"]["state"] == "uncertain"
    assert result["command"]["model_requests"] == 0
    assert host.config.frames == host.config.executor.submits == []
    host.service.close()
    with pytest.raises(RuntimeBlocked):
        WorkspaceService(host.database, tools=host.config.tools, workflow=changed)


def test_restart_reads_configured_start_without_replaying_tools_or_model(host):
    result = action(host.service, host.token, "/v1/start", host.payload)
    host.service.close()
    with WorkspaceService(host.database, tools=host.config.tools, workflow=host.config.workflow) as reopened:
        replay = action(reopened, host.token, "/v1/start", host.payload)
        assert replay["command"] == result["command"]
        assert replay["item"]["execution_outcome"] == "waiting_for_human"
        assert reopened.bridge.controller.max_observed_model_concurrency == 0
    assert len(host.config.executor.submits) == 1
    assert len(host.config.frames) == 2


def test_configured_database_cannot_reopen_as_default_offline_host(host):
    host.service.close()
    with pytest.raises(RuntimeBlocked, match="runtime_configuration_mismatch"):
        WorkspaceService(host.database, tools=host.config.tools)


def test_callback_error_is_safe_terminal_and_preserves_observed_request_count(host):
    # Replace before admission in a separate service; no unversioned behavior
    # change is smuggled into an existing intake.
    host.service.close()
    config = configuration()

    def broken(_context):
        raise RuntimeError("private-token-and-control-path")

    workflow = replace(config.workflow, steps=(
        config.workflow.steps[0], CoderWorkflowStep("fail", "fail_v1", "ask_human", broken)
    ))
    with WorkspaceService(host.database.with_name("failure.sqlite3"), tools=config.tools, workflow=workflow) as service:
        token, item, _ = claim(service)
        config.executor.grant = service.bridge.teammate_binding(item["work_item_id"]).grant
        result = action(service, token, "/v1/start", start_payload(item))
        assert result["command"]["state"] == "applied"
        assert result["command"]["model_requests"] == 1
        assert result["command"]["error_code"] == "workflow_step_unavailable"
        assert result["item"]["execution_outcome"] == "failed"
        assert "private-token" not in json.dumps(result)


def test_scope_revocation_between_steps_prevents_next_callback_and_model(host):
    previous = host.service.bridge.dispatch_tools

    def dispatch_then_revoke(item):
        observed = previous(item)
        owner = host.service.setup.members[0]
        host.service.workspace.set_thread_member(owner, host.service.setup.thread.thread_id, owner.user_id, False)
        return observed

    host.service.bridge.dispatch_tools = dispatch_then_revoke
    with pytest.raises(APIError) as denied:
        action(host.service, host.token, "/v1/start", host.payload)
    assert denied.value.status == 403
    assert len(host.config.frames) == len(host.config.executor.submits) == 1
    command = host.service.workspace.start_for_item(host.item["work_item_id"])
    assert command.model_requests == 1


def test_cancellation_between_steps_stops_the_configured_pipeline(host):
    previous = host.service.bridge.dispatch_tools

    def dispatch_then_cancel(item):
        observed = previous(item)
        current = host.service.workspace.work_item(item)
        action(host.service, host.token, "/v1/cancel", {
            "work_item_id": item, "expected_revision": current.revision,
            "idempotency_key": "cancel-during-workflow",
        })
        return observed

    host.service.bridge.dispatch_tools = dispatch_then_cancel
    result = action(host.service, host.token, "/v1/start", host.payload)
    assert result["command"]["model_requests"] == 1
    assert result["item"]["cancel_requested"] is True
    assert result["item"]["execution_outcome"] == "cancelled"
    assert len(host.config.frames) == len(host.config.executor.submits) == 1


@pytest.mark.parametrize("boundary", ["budget", "deadline"])
def test_fixed_root_budget_or_deadline_stops_without_a_second_request(tmp_path, week02_no_network, boundary):
    config = configuration()
    with WorkspaceService(tmp_path / "limits.sqlite3", tools=config.tools, workflow=config.workflow) as service:
        limits = {"budget": {"max_model_calls": 1, "max_tokens": 1024}} if boundary == "budget" else {"deadline_seconds": 1}
        token, item, _ = claim(service, **limits)
        config.executor.grant = service.bridge.teammate_binding(item["work_item_id"]).grant
        if boundary == "deadline":
            previous = service.bridge.dispatch_tools

            def dispatch_then_expire(identity):
                observed = previous(identity)
                threading.Event().wait(1.05)
                return observed

            service.bridge.dispatch_tools = dispatch_then_expire
        result = action(service, token, "/v1/start", start_payload(item))
        assert result["command"]["state"] == "applied"
        assert result["command"]["model_requests"] == 1
        assert result["command"]["error_code"] == (
            "model_budget_exhausted" if boundary == "budget" else "run_deadline_expired"
        )
        assert result["item"]["execution_outcome"] == "failed"
        assert len(config.executor.submits) == 1


def test_confirmed_operation_ids_alone_cannot_invent_evidence_acceptance(tmp_path, week02_no_network):
    config = configuration()

    def report(context):
        assert len(context.confirmed_operation_ids) == 1
        assert context.artifact_refs == ()
        return json.dumps({"kind": "report_result", "args": {
            "artifact_ids": [], "check_operation_ids": list(context.confirmed_operation_ids),
            "summary": "Synthetic observation is not a trusted repaired candidate.",
            "claimed_outcome": "completed", "remaining_issues": [],
        }})

    workflow = replace(config.workflow, steps=(
        config.workflow.steps[0], CoderWorkflowStep("report", "report_v1", "report_result", report)
    ))
    with WorkspaceService(tmp_path / "report.sqlite3", tools=config.tools, workflow=workflow) as service:
        token, item, _ = claim(service)
        config.executor.grant = service.bridge.teammate_binding(item["work_item_id"]).grant
        result = action(service, token, "/v1/start", start_payload(item))
        assert result["command"]["model_requests"] == 2
        assert result["command"]["decision_kind"] == "report_result"
        assert result["command"]["error_code"] == "trusted_check_evidence_unavailable"
        assert result["item"]["execution_outcome"] == "failed"
        assert result["item"]["delivery_state"] != "done"


@pytest.mark.parametrize("field", ["workflow", "provider", "responses", "steps", "executor", "evidence"])
def test_public_start_cannot_inject_workflow_configuration(host, field):
    with pytest.raises(APIError) as denied:
        action(host.service, host.token, "/v1/start", {**host.payload, field: "untrusted"})
    assert denied.value.status == 400
    assert host.config.frames == host.config.executor.submits == []


def test_scripted_provider_consumes_only_one_prepared_response_and_counts_requests(week02_no_network):
    provider = ScriptedCoderProvider("a" * 64, 2)
    provider.prepare_response("first")
    with pytest.raises(RuntimeError):
        provider.prepare_response("future")
    assert provider.single_generate([{"role": "user", "content": "bounded current context"}]) == "first"
    with pytest.raises(RuntimeError):
        provider.single_generate([])
    assert provider.request_count == 2
    with pytest.raises(RuntimeError):
        provider.prepare_response("third")


def test_actual_http_configured_start_uses_pinned_workflow_and_replays(tmp_path):
    ready = queue.Queue()
    failures = queue.Queue()
    config = configuration()

    def serve():
        try:
            with WorkspaceService(tmp_path / "http.sqlite3", tools=config.tools, workflow=config.workflow) as service:
                token, item, _ = claim(service)
                config.executor.grant = service.bridge.teammate_binding(item["work_item_id"]).grant
                with WorkspaceHTTPServer(("127.0.0.1", 0), service) as server:
                    ready.put((server, token, item))
                    server.serve_forever(poll_interval=0.01)
        except BaseException as exc:  # noqa: BLE001 - surface fixture thread failures to the test.
            failures.put(exc)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    server, token, item = ready.get(timeout=10)
    try:
        replies = []
        for _ in range(2):
            connection = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
            try:
                connection.request("POST", "/v1/start", json.dumps(start_payload(item)), {
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                    "X-MACP-CSRF": "workspace-v1",
                })
                response = connection.getresponse()
                assert response.status == 200
                replies.append(json.loads(response.read()))
            finally:
                connection.close()
        assert replies[0] == replies[1]
        assert replies[0]["data"]["command"]["model_requests"] == 2
        assert replies[0]["data"]["item"]["execution_outcome"] == "waiting_for_human"
        assert len(config.executor.submits) == 1
    finally:
        server.shutdown()
        thread.join(timeout=10)
    assert not thread.is_alive()
    assert failures.empty()
