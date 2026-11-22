"""Injected executor/broker orchestration only; these tests do not prove Docker.

The handler is an inert in-memory fixture. It never reads/writes a file, launches
a process or invokes a network provider. The actual frozen ToolBroker still
checks its registered schema, current grant and resource ID before that handler.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from macp.contracts.domain import ModelProposal, RelativePath, ResourceId, SnapshotRef
from macp.contracts.handoff import OperationObservation
from macp.contracts.ports import JobObservation
from macp.runtime.dispatch import ToolDispatcher, ToolRuntimeConfig
from macp.runtime.engine import RuntimeBlocked, RuntimeController, stable_id
from macp.storage.sqlite_store import ConflictError, SQLiteStore
from macp.tools.broker import ToolBroker
from macp.tools.registry import ToolDefinition, ToolRegistry
from macp.workspace.bridge import WorkspaceBridge, _ContextHost
from macp.workspace.context_adapter import project_workspace_context
from macp.workspace.models import (
    CancelWorkItem,
    ClaimWorkItem,
    PostMessage,
    SubmitWorkItem,
)
from macp.workspace.store import WorkspaceStore


class ReadArguments(ModelProposal):
    resource_id: ResourceId
    path: RelativePath


class MemoryBrokerExecutor:
    """Test-only ExecutorPort; not an isolated executor or RFT-05 evidence."""

    def __init__(self):
        self.grant = None
        self.mode = "ended"
        self.submits = []
        self.inspections = []
        self.cancellations = []
        self.invocations = []
        self.records = {}
        self.transform = lambda observation: observation
        self.cancel_confirmed = False
        registry = ToolRegistry()
        registry.register(
            ToolDefinition(
                name="fs.read",
                description="Synthetic in-memory resource observation.",
                parameters=ReadArguments.model_json_schema(),
                resource_parameter="resource_id",
                resource_access="read",
            ),
            self.handle,
        )
        self.broker = ToolBroker(registry)

    def handle(self, resource_id, path):
        self.invocations.append((resource_id, path))
        return "Synthetic broker observation; no file was read."

    async def submit(self, request):
        self.submits.append(request)
        if self.mode == "raise":
            raise RuntimeError("Synthetic loss of submit acknowledgement.")
        if request.identity.operation_id not in self.records:
            tool_result = self.broker.dispatch(
                request.identity.operation_id,
                request.tool_name,
                request.arguments.model_dump(mode="json"),
                self.grant,
            )
            observed = OperationObservation.model_validate(
                tool_result.model_dump(mode="python")
            )
            self.records[request.identity.operation_id] = (request, observed)
        return self.transform(self.observation(request))

    def observation(self, request):
        result = self.records[request.identity.operation_id][1]
        return JobObservation(
            job_id=stable_id("job", request.identity.operation_id),
            operation_id=request.identity.operation_id,
            fence=request.fence,
            state=self.mode,
            termination_confirmed=self.mode == "ended",
            observed_at=datetime.now(UTC),
            result=result if self.mode == "ended" else None,
        )

    async def inspect(self, job_id):
        self.inspections.append(job_id)
        request = next(
            record[0]
            for operation, record in self.records.items()
            if stable_id("job", operation) == job_id
        )
        return self.transform(self.observation(request))

    async def cancel(self, job_id, reason):
        self.cancellations.append((job_id, reason))
        request = next(
            record[0]
            for operation, record in self.records.items()
            if stable_id("job", operation) == job_id
        )
        return JobObservation(
            job_id=job_id,
            operation_id=request.identity.operation_id,
            fence=request.fence,
            state="ended" if self.cancel_confirmed else "unknown",
            termination_confirmed=self.cancel_confirmed,
            observed_at=datetime.now(UTC),
            result=None,
        )


@pytest.fixture
def tool_host(tmp_path):
    executor = MemoryBrokerExecutor()
    snapshot = SnapshotRef(
        snapshot_id=stable_id("snapshot", "synthetic-only"),
        content_hash="1" * 64,
        revision="synthetic_v1",
    )
    acl = {"allowed": True}
    config = ToolRuntimeConfig(
        argument_models={"fs.read": ReadArguments},
        reference_validators={"fs.read": lambda args, known: args.resource_id in known},
        executor=executor,
        snapshot_for=lambda _binding: snapshot,
        authorize_request=lambda request, grant: (
            acl["allowed"]
            and request.snapshot == snapshot
            and request.arguments.resource_id in grant.readable_resources
            and request.arguments.path == "fixture.py"
        ),
        config_version="memory_broker_test_v1",
    )
    path = tmp_path / "tools.sqlite3"
    with (
        SQLiteStore(path, tool_argument_models=config.argument_models) as runtime,
        WorkspaceStore(path) as workspace,
    ):
        setup = workspace.bootstrap()
        member = setup.members[0]
        message = workspace.post(
            member,
            PostMessage(
                thread_id=setup.thread.thread_id,
                body="Inspect only the synthetic in-memory fixture.",
                idempotency_key="tool-message",
            ),
        )
        item = workspace.submit(
            member,
            SubmitWorkItem(
                source_message_id=message.message_id,
                objective="Observe the synthetic fixture; do not claim a repair.",
                idempotency_key="tool-item",
            ),
        )
        command = workspace.claim(
            member,
            ClaimWorkItem(
                work_item_id=item.work_item_id,
                expected_revision=item.revision,
                idempotency_key="tool-claim",
            ),
        )
        bridge = WorkspaceBridge(runtime, workspace, tools=config)
        bridge.reconcile(command.command_id)
        binding = bridge.start(item.work_item_id)
        executor.grant = binding.grant
        receipt = bridge._receipt(command)
        yield SimpleNamespace(
            runtime=runtime,
            workspace=workspace,
            setup=setup,
            member=member,
            item=item,
            command=command,
            bridge=bridge,
            binding=binding,
            receipt=receipt,
            executor=executor,
            config=config,
            acl=acl,
        )


def tool_response(host, **updates):
    arguments = {
        "resource_id": host.binding.grant.readable_resources[0],
        "path": "fixture.py",
        **updates,
    }
    return json.dumps(
        {"kind": "call_tool", "args": {"tool_name": "fs.read", "arguments": arguments}}
    )


def commit_tool(host, responses=None):
    binding = host.bridge.start(host.item.work_item_id)
    context_host = _ContextHost(host.bridge, binding)
    projection = project_workspace_context(
        binding, host=context_host, messages=(context_host.source,)
    )
    outcome = host.bridge.controller.run_fake_turn(
        binding,
        projection,
        tool_response(host) if responses is None else responses,
        authorize=lambda: host.bridge.ready(host.item.work_item_id, runnable=True),
    )
    assert outcome.error_code is None
    assert outcome.decision.kind == "call_tool"
    return outcome


def dispatch(host):
    return host.bridge.controller.dispatch_tools(
        host.receipt,
        authorize=lambda: host.bridge.ready(host.item.work_item_id),
    )


def operation(host):
    item = next(
        item
        for item in host.runtime.list_outbox(host.receipt.run_id)
        if item.kind == "execute"
    )
    return host.runtime.get_operation(item.operation_id)


def test_committed_tool_uses_real_broker_and_exact_observation(tool_host):
    host = tool_host
    before = host.bridge.controller.load(host.receipt)
    outcome = commit_tool(host)
    assert host.executor.submits == []
    assert host.runtime.get_task(host.binding.task.task_id).state == "waiting_for_tool"
    assert (
        host.runtime.get_attempt(host.binding.attempt.attempt_id).last_durable_turn == 0
    )
    observed = dispatch(host)
    assert len(observed) == 1
    assert len(host.executor.invocations) == 1
    assert operation(host).state == "completed"
    assert operation(host).result == observed[0].result
    assert (
        operation(host).identity.arguments_hash
        == host.executor.submits[0].identity.arguments_hash
    )
    assert host.runtime.get_task(host.binding.task.task_id).state == "queued"
    assert host.bridge.controller.operation_observations(host.receipt) == (
        observed[0].result,
    )
    assert dispatch(host) == ()
    host.bridge.controller.commit_worker_turn(host.receipt, outcome)
    assert len(host.executor.submits) == 1
    after = host.bridge.controller.load(host.receipt)
    assert after.run.budget == before.run.budget
    assert after.allocation == before.allocation
    resumed = host.bridge.start(host.item.work_item_id)
    assert resumed.task.state == "running"
    assert resumed.attempt.attempt_id == before.attempt.attempt_id
    assert after.root_task.state == "waiting_for_children"


def test_bridge_next_turn_sees_observation_without_claiming_acceptance(tool_host):
    host = tool_host
    question = json.dumps(
        {
            "kind": "ask_human",
            "args": {
                "question": "Real isolated repair evidence is still unavailable.",
                "answer_contract": "Provide the isolated executor.",
                "deadline_seconds": 30,
            },
        }
    )
    results = host.bridge.run_fake_transcript(
        host.item.work_item_id, [tool_response(host), question]
    )
    assert len(results) == 2
    assert results[1].projection.observation_ids == (
        operation(host).identity.operation_id,
    )
    projected = results[1].projection.context.recent_observations
    assert len(projected) == 1
    assert (
        json.loads(projected[0].safe_summary)["safe_summary"]
        == operation(host).result.safe_summary
    )
    assert operation(host).identity.operation_id in results[1].prompt
    assert "Synthetic broker observation" not in results[1].prompt
    assert host.bridge.project_tool_observations(host.item.work_item_id) == 0
    events = host.workspace.list_events(host.member, host.setup.workspace.workspace_id)
    checks = [
        event for event in events["events"] if event.kind == "runtime_tool_observation"
    ]
    assert len(checks) == 1
    assert checks[0].payload["trusted_verdict"] is None
    assert checks[0].payload["isolation_acceptance"] == "not_established"
    assert host.bridge.controller.load(host.receipt).run.budget == host.command.budget
    assert host.workspace.work_item(host.item.work_item_id).delivery_state != "done"
    assert host.bridge.controller.load(host.receipt).run.state == "active"


@pytest.mark.parametrize("denial", ["membership", "grant", "snapshot_acl"])
def test_committed_intent_rechecks_current_authority_before_submit(tool_host, denial):
    host = tool_host
    commit_tool(host)
    if denial == "membership":
        host.workspace.set_thread_member(
            host.member, host.setup.thread.thread_id, host.member.user_id, False
        )
    elif denial == "grant":
        with host.runtime.transaction() as tx:
            tx.put_grant(
                host.binding.grant.model_copy(
                    update={
                        "revocation_state": "revoked",
                        "revoked_at": datetime.now(UTC),
                    }
                )
            )
    else:
        host.acl["allowed"] = False
    assert dispatch(host) == ()
    assert host.executor.submits == []
    assert host.executor.invocations == []
    assert operation(host).state == "pending"


@pytest.mark.parametrize("mode", ["running", "unknown"])
def test_unknown_job_blocks_model_and_requires_inspection(tool_host, mode):
    host = tool_host
    host.executor.mode = mode
    commit_tool(host)
    dispatch(host)
    assert operation(host).state == "uncertain"
    assert host.runtime.get_attempt(host.binding.attempt.attempt_id).active_job_ids
    assert not host.bridge.controller.authorized(host.receipt, runnable=True)
    with pytest.raises(RuntimeBlocked, match="unresolved_job"):
        host.bridge.start(host.item.work_item_id)
    dispatch(host)
    assert len(host.executor.submits) == 1
    host.executor.mode = "ended"
    dispatch(host)
    assert operation(host).state == "completed"
    assert not host.runtime.get_attempt(host.binding.attempt.attempt_id).active_job_ids
    assert host.bridge.start(host.item.work_item_id).task.state == "running"


def test_submit_exception_never_replays_or_claims_clean_cancel(tool_host):
    host = tool_host
    host.executor.mode = "raise"
    commit_tool(host)
    with pytest.raises(RuntimeBlocked, match="uncertain"):
        dispatch(host)
    assert operation(host).state == "uncertain"
    assert operation(host).job_id is None
    assert dispatch(host) == ()
    assert len(host.executor.submits) == 1
    with pytest.raises(
        RuntimeBlocked, match="cleanup_required_before_child_completion"
    ):
        host.bridge.controller.fail_child(host.receipt, "unknown_submit")
    with pytest.raises(
        RuntimeBlocked, match="cleanup_required_before_parent_completion"
    ):
        host.bridge.controller.wake_parent(host.receipt)
    assert host.bridge.controller.load(host.receipt).run.state == "active"
    assert not host.bridge.controller.cancel(host.receipt)
    assert host.bridge.controller.load(host.receipt).run.state == "cancelling"


def test_crash_after_external_submit_cannot_automatically_resubmit(
    tool_host, monkeypatch
):
    host = tool_host
    commit_tool(host)
    original = ToolDispatcher._record

    class SimulatedHostCrash(BaseException):
        """Process loss bypasses ordinary recoverable exception handling."""

    def crash(*_args, **_kwargs):
        raise SimulatedHostCrash("Crash before observing the job durably.")

    monkeypatch.setattr(ToolDispatcher, "_record", crash)
    with pytest.raises(SimulatedHostCrash, match="Crash"):
        dispatch(host)
    assert operation(host).state == "running"
    assert operation(host).job_id is None
    monkeypatch.setattr(ToolDispatcher, "_record", original)
    assert dispatch(host) == ()
    assert len(host.executor.submits) == 1
    assert not host.bridge.controller.cancel(host.receipt)


def test_recoverable_record_failure_keeps_known_job_without_resubmitting(
    tool_host, monkeypatch
):
    host = tool_host
    commit_tool(host)
    original = ToolDispatcher._record

    def fail_record(*_args, **_kwargs):
        raise RuntimeError("Injected observation persistence failure.")

    monkeypatch.setattr(ToolDispatcher, "_record", fail_record)
    with pytest.raises(RuntimeBlocked, match="executor_outcome_uncertain") as raised:
        dispatch(host)
    assert isinstance(raised.value.__cause__.__cause__, RuntimeError)
    assert "persistence failure" in str(raised.value.__cause__.__cause__)
    marker = operation(host)
    assert marker.state == "uncertain"
    assert marker.job_id == stable_id("job", marker.identity.operation_id)
    assert marker.result is None
    monkeypatch.setattr(ToolDispatcher, "_record", original)
    assert len(dispatch(host)) == 1
    assert operation(host).state == "completed"
    assert len(host.executor.submits) == 1
    assert host.executor.inspections == [marker.job_id]


@pytest.mark.parametrize(
    "forgery", ["operation", "generation", "job", "artifact", "output"]
)
def test_forged_executor_observation_is_not_persisted_as_result(tool_host, forgery):
    host = tool_host
    if forgery == "job":
        host.executor.mode = "running"
    commit_tool(host)
    if forgery == "job":
        dispatch(host)
        host.executor.mode = "ended"

    def forge(observed):
        if forgery == "operation":
            different = "operation_" + "f" * 64
            return observed.model_copy(
                update={
                    "operation_id": different,
                    "result": observed.result.model_copy(
                        update={"operation_id": different}
                    ),
                }
            )
        if forgery == "generation":
            return observed.model_copy(
                update={"fence": observed.fence.model_copy(update={"generation": 1})}
            )
        if forgery == "job":
            return observed.model_copy(update={"job_id": stable_id("job", "forged")})
        if forgery == "artifact":
            return observed.model_copy(
                update={
                    "result": observed.result.model_copy(
                        update={"artifact_ids": (stable_id("artifact", "unresolved"),)}
                    )
                }
            )
        return observed.model_copy(
            update={
                "result": observed.result.model_copy(update={"stdout": "\u754c" * 1500})
            }
        )

    host.executor.transform = forge
    with pytest.raises(RuntimeBlocked, match="uncertain"):
        dispatch(host)
    assert operation(host).state == "uncertain"
    assert host.bridge.controller.operation_observations(host.receipt) == ()
    assert host.runtime.get_task(host.binding.task.task_id).state == "waiting_for_tool"


def test_known_job_cancellation_requires_confirmed_termination(tool_host):
    host = tool_host
    host.executor.mode = "running"
    commit_tool(host)
    dispatch(host)
    assert not host.bridge.controller.cancel(host.receipt)
    dispatch(host)
    assert host.executor.cancellations
    assert not host.bridge.controller.cancel(host.receipt)
    host.executor.cancel_confirmed = True
    dispatch(host)
    assert operation(host).state == "cancelled"
    assert host.bridge.controller.operation_observations(host.receipt) == ()
    assert host.bridge.controller.cancel(host.receipt)
    assert host.bridge.controller.load(host.receipt).run.state == "cancelled"


def test_tools_are_not_enabled_without_an_injected_executor(tool_host):
    host = tool_host
    missing = replace(host.config, executor=None)
    controller = RuntimeController(host.runtime, tools=missing)
    with pytest.raises(RuntimeBlocked, match="executor_unavailable"):
        controller.dispatch_tools(host.receipt, authorize=lambda: True)
    assert host.executor.submits == []


@pytest.mark.parametrize("changed", ["version", "bounds", "schema", "capabilities"])
def test_tool_configuration_is_pinned_to_intake(tool_host, changed):
    host = tool_host
    if changed == "version":
        config = replace(host.config, config_version="different_policy_v2")
    elif changed == "bounds":
        config = replace(host.config, timeout_seconds=31)
    elif changed == "capabilities":
        config = replace(host.config, argument_models={}, reference_validators={})
    else:

        class DifferentArguments(ReadArguments):
            extra_text: str

        config = replace(host.config, argument_models={"fs.read": DifferentArguments})
    controller = RuntimeController(host.runtime, tools=config)
    with pytest.raises(ConflictError):
        controller.admit(host.bridge._inputs(host.command))


def test_atomic_intent_failure_cannot_leave_a_durable_turn(tool_host, monkeypatch):
    host = tool_host
    from macp.storage.sqlite_store import SQLiteTransaction

    original = SQLiteTransaction.enqueue

    def crash(self, item):
        if item.kind == "execute":
            raise RuntimeError("Injected enqueue crash.")
        return original(self, item)

    monkeypatch.setattr(SQLiteTransaction, "enqueue", crash)
    with pytest.raises(RuntimeError, match="enqueue crash"):
        commit_tool(host)
    assert (
        host.runtime.get_attempt(host.binding.attempt.attempt_id).last_durable_turn
        is None
    )
    assert host.runtime.list_outbox(host.receipt.run_id) == ()
    assert host.runtime.get_task(host.binding.task.task_id).state == "running"
    assert host.executor.submits == []


def test_reference_validator_rejects_cross_scope_resource(tool_host):
    host = tool_host
    outcome = host.bridge.run_fake_turn(
        host.item.work_item_id,
        tool_response(host, resource_id=stable_id("resource", "other-run")),
    )
    assert outcome.error_code is not None
    assert host.executor.submits == []
    assert not any(
        item.kind == "execute" for item in host.runtime.list_outbox(host.receipt.run_id)
    )


def test_never_submitted_intent_cancels_without_fabricating_cleanup(tool_host):
    host = tool_host
    commit_tool(host)
    assert host.bridge.controller.cancel(host.receipt)
    assert operation(host).state == "cancelled"
    assert host.executor.submits == []
    assert host.bridge.controller.operation_observations(host.receipt) == ()


def test_expired_intent_is_not_dispatched(tool_host, monkeypatch):
    host = tool_host
    commit_tool(host)

    class ExpiredClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return host.binding.run.wall_deadline_at + timedelta(seconds=1)

    monkeypatch.setattr("macp.runtime.engine.datetime", ExpiredClock)
    monkeypatch.setattr("macp.runtime.dispatch.datetime", ExpiredClock)
    assert dispatch(host) == ()
    assert host.executor.submits == []
    assert host.bridge.controller.sweep_deadline(host.receipt)
    assert operation(host).state == "cancelled"
    assert host.bridge.controller.load(host.receipt).run.state == "failed"


def test_generation_mismatch_cannot_submit(tool_host, monkeypatch):
    host = tool_host
    commit_tool(host)
    original = host.bridge.controller.load

    def mismatched(receipt):
        graph = original(receipt)
        return replace(
            graph, task=graph.task.model_copy(update={"current_generation": 1})
        )

    monkeypatch.setattr(host.bridge.controller, "load", mismatched)
    assert dispatch(host) == ()
    assert host.executor.submits == []


def test_missing_terminal_result_fails_without_silent_resume(tool_host):
    host = tool_host
    commit_tool(host)
    host.executor.transform = lambda observation: observation.model_copy(
        update={"result": None}
    )
    dispatch(host)
    assert operation(host).state == "failed"
    assert host.bridge.controller.operation_observations(host.receipt) == ()
    graph = host.bridge.controller.load(host.receipt)
    assert graph.task.state == graph.root_task.state == graph.run.state == "failed"
    assert graph.attempt.error_code == "executor_result_unavailable"
    assert not graph.attempt.active_job_ids


def test_changed_tool_policy_cannot_dispatch_cancellation_cleanup(tool_host):
    host = tool_host
    host.executor.mode = "running"
    commit_tool(host)
    dispatch(host)
    host.bridge.controller.tools = replace(
        host.config, config_version="changed_policy_v2"
    )
    current = host.workspace.work_item(host.item.work_item_id)
    host.workspace.cancel(
        host.member,
        CancelWorkItem(
            work_item_id=current.work_item_id,
            expected_revision=current.revision,
            idempotency_key="cancel-with-policy-drift",
        ),
    )
    with pytest.raises(RuntimeBlocked, match="runtime_configuration_mismatch"):
        host.bridge.cancel(host.item.work_item_id)
    assert host.executor.cancellations == []
    assert len(host.executor.submits) == 1


def test_late_result_after_membership_loss_cannot_be_accepted(tool_host, monkeypatch):
    host = tool_host
    commit_tool(host)
    original = ToolDispatcher._observe

    def revoke_after_observation(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        host.workspace.set_thread_member(
            host.member, host.setup.thread.thread_id, host.member.user_id, False
        )
        return result

    monkeypatch.setattr(ToolDispatcher, "_observe", revoke_after_observation)
    observed = dispatch(host)
    assert observed[0].result.ok
    assert operation(host).state == "cancelled"
    assert operation(host).result is None
    assert host.bridge.controller.operation_observations(host.receipt) == ()
    assert host.bridge.controller.load(host.receipt).run.state == "failed"
