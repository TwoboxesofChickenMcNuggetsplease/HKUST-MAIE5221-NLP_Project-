"""A-owned registration protocol with inert in-memory exporter metadata.

No Docker, OS process, actual file handler/export, provider network, prepublished
artifact or guessed future artifact ID is used. Bytes exist only in the fixture
executor's completed-job store and are independently hashed by the host adapter.
"""

from __future__ import annotations

import hashlib
import json
import threading
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from macp.contracts.domain import (
    AclEntry,
    Artifact,
    ModelProposal,
    RelativePath,
    ResourceId,
    SnapshotRef,
)
from macp.contracts.handoff import OperationObservation
from macp.contracts.ports import JobObservation
from macp.runtime.dispatch import ToolRuntimeConfig
from macp.runtime.engine import RuntimeBlocked, stable_id
from macp.runtime.publication import (
    ExportedArtifact,
    ExportEvidence,
    ExportRuntimeConfig,
    ExportVerifier,
)
from macp.storage.sqlite_store import SQLiteStore, SQLiteTransaction
from macp.workspace.bridge import WorkspaceBridge, _ContextHost
from macp.workspace.context_adapter import project_workspace_context
from macp.workspace.models import ClaimWorkItem, PostMessage, SubmitWorkItem
from macp.workspace.store import WorkspaceStore


class WriteArguments(ModelProposal):
    resource_id: ResourceId
    path: RelativePath
    content: str


class MemoryExportExecutor:
    """Synthetic completed-job bytes, not an isolation or C implementation."""

    def __init__(self):
        self.submits, self.inspections, self.cancellations, self.threads = (
            [],
            [],
            [],
            [],
        )
        self.jobs = {}

    async def submit(self, request):
        self.submits.append(request)
        self.threads.append(threading.get_ident())
        job_id = stable_id("job", request.identity.operation_id)
        if job_id not in self.jobs:
            data = request.arguments.content.encode("utf-8")
            artifact_id = stable_id("artifact", job_id + ":immutable-output")
            snapshot = SnapshotRef(
                snapshot_id=stable_id("snapshot", job_id + ":output"),
                content_hash=hashlib.sha256(b"synthetic snapshot:" + data).hexdigest(),
                revision="synthetic_output_v1",
            )
            observed = JobObservation(
                job_id=job_id,
                operation_id=request.identity.operation_id,
                fence=request.fence,
                state="ended",
                termination_confirmed=True,
                observed_at=datetime.now(UTC),
                result=OperationObservation(
                    operation_id=request.identity.operation_id,
                    ok=True,
                    error_code=None,
                    stdout="",
                    stderr="",
                    exit_code=0,
                    timed_out=False,
                    duration_ms=1,
                    artifact_ids=(artifact_id,),
                    safe_summary="Synthetic export completed.",
                ),
            )
            self.jobs[job_id] = (request, observed, data, snapshot)
        return self.jobs[job_id][1]

    async def inspect(self, job_id):
        self.inspections.append(job_id)
        return self.jobs[job_id][1]

    async def cancel(self, job_id, _reason):
        self.cancellations.append(job_id)
        return self.jobs[job_id][1]


@pytest.fixture
def export_host(tmp_path, monkeypatch):
    executor = MemoryExportExecutor()
    base = SnapshotRef(
        snapshot_id=stable_id("snapshot", "export-base"),
        content_hash="a" * 64,
        revision="synthetic_base_v1",
    )
    state = {
        "in_tx": False,
        "calls": [],
        "mutate": lambda value: value,
        "verify_ok": True,
        "current_ok": True,
        "root": None,
    }
    owner_thread = threading.get_ident()
    tools = ToolRuntimeConfig(
        argument_models={"fs.write": WriteArguments},
        reference_validators={
            "fs.write": lambda args, known: args.resource_id in known
        },
        executor=executor,
        snapshot_for=lambda _binding: base,
        authorize_request=lambda request, grant: (
            request.arguments.resource_id in grant.writable_resources
            and request.arguments.path == "fixture.py"
            and request.snapshot == base
        ),
        config_version="synthetic_export_tools_v1",
    )

    def trace(name):
        state["calls"].append((name, state["in_tx"], threading.get_ident()))

    def resolve(binding, request, observed):
        trace("resolve")
        stored, actual, data, snapshot = executor.jobs[observed.job_id]
        assert request == stored and observed == actual
        artifact = Artifact(
            artifact_id=observed.result.artifact_ids[0],
            content_hash=hashlib.sha256(data).hexdigest(),
            owner_id=binding.run.owner_id,
            project_id=binding.run.project_id,
            run_id=binding.run.run_id,
            media_type="text/plain",
            base_revision=request.snapshot,
            creation_attempt_id=binding.attempt.attempt_id,
            generation=binding.attempt.generation,
            acl=(
                AclEntry(
                    principal_id=binding.grant.subject_id, rights=("read", "share")
                ),
                AclEntry(principal_id=binding.run.owner_id, rights=("read",)),
                AclEntry(principal_id=state["root"].agent_id, rights=("read",)),
            ),
        )
        evidence = ExportEvidence(
            identity=request.identity,
            fence=request.fence,
            job_id=observed.job_id,
            run_id=request.run_id,
            session_id=request.session_id,
            grant_id=request.grant_id,
            input_snapshot=request.snapshot,
            output_snapshot=snapshot,
            artifacts=(ExportedArtifact(artifact=artifact, size_bytes=len(data)),),
            workspace_bytes=len(data),
            source_claim_revision=binding.source.claim_revision,
            source_input_revision=binding.source.input_revision,
        )
        return state["mutate"](evidence)

    def verify(_binding, request, observed, evidence):
        trace("verify")
        stored, actual, data, snapshot = executor.jobs[observed.job_id]
        return (
            state["verify_ok"]
            and stored == request
            and actual == observed
            and evidence.output_snapshot == snapshot
            and evidence.workspace_bytes == len(data)
            and all(
                value.artifact.content_hash == hashlib.sha256(data).hexdigest()
                and value.size_bytes == len(data)
                for value in evidence.artifacts
            )
        )

    def current(*_args):
        trace("authorize")
        return state["current_ok"]

    exports = ExportRuntimeConfig(
        config_version="synthetic_export_manifest_v1",
        resolve=resolve,
        verify_export=verify,
        authorize_current=current,
    )
    path = tmp_path / "export.sqlite3"
    with (
        SQLiteStore(path, tool_argument_models=tools.argument_models) as runtime,
        WorkspaceStore(path) as workspace,
    ):
        original_transaction = runtime.transaction

        @contextmanager
        def tracked_transaction():
            with original_transaction() as transaction:
                state["in_tx"] = True
                try:
                    yield transaction
                finally:
                    state["in_tx"] = False

        monkeypatch.setattr(runtime, "transaction", tracked_transaction)
        setup = workspace.bootstrap()
        member = setup.members[0]
        message = workspace.post(
            member,
            PostMessage(
                thread_id=setup.thread.thread_id,
                body="Inspect only synthetic completed-job exports.",
                idempotency_key="export-message",
            ),
        )
        item = workspace.submit(
            member,
            SubmitWorkItem(
                source_message_id=message.message_id,
                objective="Register verified synthetic export metadata.",
                idempotency_key="export-submit",
            ),
        )
        command = workspace.claim(
            member,
            ClaimWorkItem(
                work_item_id=item.work_item_id,
                expected_revision=item.revision,
                idempotency_key="export-claim",
            ),
        )
        bridge = WorkspaceBridge(runtime, workspace, tools=tools, exports=exports)
        bridge.reconcile(command.command_id)
        binding = bridge.start(item.work_item_id)
        receipt = bridge._receipt(command)
        state["root"] = bridge.controller.load(receipt).root_session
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
            tools=tools,
            exports=exports,
            executor=executor,
            state=state,
            owner_thread=owner_thread,
            base=base,
        )


def response(host, text="synthetic output bytes"):
    return json.dumps(
        {
            "kind": "call_tool",
            "args": {
                "tool_name": "fs.write",
                "arguments": {
                    "resource_id": host.binding.grant.writable_resources[0],
                    "path": "fixture.py",
                    "content": text,
                },
            },
        }
    )


def commit(host, responses=None):
    binding = host.bridge.start(host.item.work_item_id)
    context = _ContextHost(host.bridge, binding)
    projection = project_workspace_context(
        binding, host=context, messages=(context.source,)
    )
    execution = host.bridge._binding(host.item.work_item_id)
    return host.bridge.controller.run_fake_turn(
        binding,
        projection,
        response(host) if responses is None else responses,
        authorize=lambda: host.bridge._workspace_authorized(execution, host.receipt),
    )


def dispatch(host):
    return host.bridge.dispatch_tools(host.item.work_item_id)


def exported_id(host):
    return next(iter(host.executor.jobs.values()))[1].result.artifact_ids[0]


def assert_unpublished(host):
    with host.runtime.transaction() as tx:
        assert tx.get_artifact(exported_id(host)) is None
    assert host.bridge.controller.committed_exports(host.receipt) == ()
    assert host.bridge.controller.committed_handoffs(host.receipt) == ()
    operation = host.runtime.get_operation(
        host.executor.submits[0].identity.operation_id
    )
    assert operation.result is None
    assert operation.state in {"uncertain", "cancelled"}
    assert len(host.executor.submits) == 1


def test_owner_thread_atomically_registers_verified_export_and_output_snapshot(
    export_host, monkeypatch
):
    host = export_host
    writes = []
    original = SQLiteTransaction.put_artifact

    def tracked(tx, artifact, fence):
        writes.append((host.state["in_tx"], threading.get_ident()))
        return original(tx, artifact, fence)

    monkeypatch.setattr(SQLiteTransaction, "put_artifact", tracked)
    commit(host)
    assert host.bridge.controller.committed_exports(host.receipt) == ()
    (observed,) = dispatch(host)
    (record,) = host.bridge.controller.committed_exports(host.receipt)
    assert record.input_snapshot == host.base
    assert record.output_snapshot != record.input_snapshot
    assert record.job_id == observed.job_id
    assert record.artifacts[0].artifact.artifact_id == exported_id(host)
    assert writes == [(True, host.owner_thread)]
    assert all(thread == host.owner_thread for _, _, thread in host.state["calls"])
    assert all(
        not inside
        for name, inside, _ in host.state["calls"]
        if name in {"resolve", "verify"}
    )
    assert any(inside for name, inside, _ in host.state["calls"] if name == "authorize")
    assert all(thread != host.owner_thread for thread in host.executor.threads)
    graph = host.bridge.controller.load(host.receipt)
    assert (graph.task.state, graph.root_task.state, graph.run.state) == (
        "queued",
        "waiting_for_children",
        "active",
    )
    assert host.bridge.controller.committed_stage_records(host.receipt) == ()
    messages = [
        item
        for item in host.runtime.list_outbox(host.receipt.run_id)
        if item.kind == "deliver_message"
    ]
    assert len(messages) == 1
    assert messages[0].destination_id == graph.root_session.agent_id
    before = host.runtime.list_outbox(host.receipt.run_id)
    assert dispatch(host) == ()
    assert host.runtime.list_outbox(host.receipt.run_id) == before
    assert len(host.executor.submits) == 1


@pytest.mark.parametrize(
    "case",
    [
        "job",
        "run",
        "session",
        "grant",
        "fence",
        "input",
        "output",
        "claim_revision",
        "input_revision",
        "artifact_id",
        "hash",
        "project",
        "producer",
        "generation",
        "owner",
        "base",
        "acl_missing",
        "acl_extra",
        "acl_write",
        "quota",
        "workspace_smaller",
        "size",
        "empty",
        "mapping",
    ],
)
def test_unverified_or_misattributed_metadata_never_publishes(export_host, case):
    host = export_host

    def mutate(evidence):
        artifact = evidence.artifacts[0].artifact
        changes = {
            "job": {"job_id": stable_id("job", "unrelated")},
            "run": {"run_id": stable_id("run", "unrelated")},
            "session": {"session_id": stable_id("session", "unrelated")},
            "grant": {"grant_id": stable_id("grant", "unrelated")},
            "fence": {"fence": evidence.fence.model_copy(update={"generation": 1})},
            "input": {"input_snapshot": evidence.output_snapshot},
            "output": {"output_snapshot": evidence.input_snapshot},
            "claim_revision": {"source_claim_revision": 99},
            "input_revision": {"source_input_revision": 99},
            "quota": {"workspace_bytes": host.tools.max_workspace_bytes + 1},
            "workspace_smaller": {"workspace_bytes": evidence.workspace_bytes - 1},
            "empty": {"artifacts": ()},
        }
        if case == "mapping":
            return evidence.model_dump()
        if case in changes:
            return evidence.model_copy(update=changes[case])
        fields = {
            "artifact_id": {"artifact_id": stable_id("artifact", "unrelated")},
            "hash": {"content_hash": "0" * 64},
            "project": {"project_id": stable_id("project", "unrelated")},
            "producer": {"creation_attempt_id": stable_id("attempt", "unrelated")},
            "generation": {"generation": 1},
            "owner": {"owner_id": stable_id("user", "unrelated")},
            "base": {"base_revision": evidence.output_snapshot},
            "acl_missing": {"acl": artifact.acl[:-1]},
            "acl_extra": {
                "acl": (
                    *artifact.acl,
                    AclEntry(
                        principal_id=host.setup.members[1].user_id, rights=("read",)
                    ),
                )
            },
            "acl_write": {
                "acl": (
                    artifact.acl[0].model_copy(
                        update={"rights": ("read", "write", "share")}
                    ),
                    *artifact.acl[1:],
                )
            },
        }
        entry = (
            evidence.artifacts[0].model_copy(
                update={
                    "size_bytes": host.tools.max_workspace_bytes + 1,
                }
            )
            if case == "size"
            else evidence.artifacts[0].model_copy(
                update={
                    "artifact": artifact.model_copy(update=fields[case]),
                }
            )
        )
        return evidence.model_copy(update={"artifacts": (entry,)})

    host.state["mutate"] = mutate
    commit(host)
    with pytest.raises(RuntimeBlocked, match="executor_outcome_uncertain"):
        dispatch(host)
    assert_unpublished(host)


@pytest.mark.parametrize("callback", ["resolve", "verify_export", "authorize_current"])
@pytest.mark.parametrize("mode", ["exception", "truthy", "missing"])
def test_export_callbacks_fail_closed(export_host, callback, mode):
    host = export_host

    def fail(*_args):
        if mode == "exception":
            raise RuntimeError("Private exporter diagnostic.")
        return 1 if mode == "truthy" else None

    host.bridge.controller.exports = replace(host.exports, **{callback: fail})
    commit(host)
    with pytest.raises(RuntimeBlocked, match="executor_outcome_uncertain"):
        dispatch(host)
    assert_unpublished(host)


@pytest.mark.parametrize(
    "target",
    [
        "put_artifact",
        "put_operation",
        "put_task",
        "append_event",
        "put_message",
        "enqueue",
        "mark_delivered",
    ],
)
def test_export_registration_and_result_rollback_then_recover_by_inspection(
    export_host, monkeypatch, target
):
    host = export_host
    commit(host)
    original = getattr(SQLiteTransaction, target)

    def fail_after_write(tx, value, *args, **kwargs):
        result = original(tx, value, *args, **kwargs)
        selected = (
            target in {"put_artifact", "mark_delivered"}
            or target == "put_operation"
            and value.state == "completed"
            or target == "put_task"
            and value.state == "queued"
            or target == "append_event"
            and value.event_type == "executor_export_registered"
            or target == "put_message"
            and value.sender_kind == "system"
            or target == "enqueue"
            and value.kind == "deliver_message"
        )
        if selected:
            raise RuntimeError("Injected commit rollback.")
        return result

    monkeypatch.setattr(SQLiteTransaction, target, fail_after_write)
    with pytest.raises(RuntimeBlocked, match="executor_outcome_uncertain"):
        dispatch(host)
    assert_unpublished(host)
    assert host.runtime.get_task(host.binding.task.task_id).state == "waiting_for_tool"
    monkeypatch.setattr(SQLiteTransaction, target, original)
    (observed,) = dispatch(host)
    (record,) = host.bridge.controller.committed_exports(host.receipt)
    assert record.job_id == observed.job_id
    assert len(host.executor.submits) == 1
    assert host.executor.inspections == [record.job_id]
    (execute,) = [
        item
        for item in host.runtime.list_outbox(host.receipt.run_id)
        if item.kind == "execute"
    ]
    assert execute.state == "delivered"


def test_revoked_workspace_after_verification_cannot_publish(export_host, monkeypatch):
    host = export_host
    commit(host)
    original = ExportVerifier.prepare

    def revoke(verifier, *args, **kwargs):
        result = original(verifier, *args, **kwargs)
        host.workspace.set_member_enabled(host.member, host.member.user_id, False)
        return result

    monkeypatch.setattr(ExportVerifier, "prepare", revoke)
    dispatch(host)
    assert_unpublished(host)


def test_transaction_rechecks_export_policy_after_verification(
    export_host, monkeypatch
):
    host = export_host
    commit(host)
    original = ExportVerifier.prepare

    def revoke(verifier, *args, **kwargs):
        result = original(verifier, *args, **kwargs)
        host.state["current_ok"] = False
        return result

    monkeypatch.setattr(ExportVerifier, "prepare", revoke)
    with pytest.raises(RuntimeBlocked, match="executor_outcome_uncertain"):
        dispatch(host)
    assert_unpublished(host)


def test_changed_export_policy_is_not_added_to_existing_intake(export_host):
    host = export_host
    host.bridge.controller.exports = replace(host.exports, config_version="changed_v2")
    assert not host.bridge.ready(host.item.work_item_id)
    with pytest.raises(RuntimeBlocked):
        commit(host)
    assert host.executor.submits == []


def test_expired_delivery_claim_is_renewed_for_known_job_without_resubmit(
    export_host, monkeypatch
):
    host = export_host
    commit(host)
    original = SQLiteTransaction.put_artifact

    def unavailable(*_args):
        raise RuntimeError("Synthetic unavailable registry.")

    monkeypatch.setattr(SQLiteTransaction, "put_artifact", unavailable)
    with pytest.raises(RuntimeBlocked):
        dispatch(host)
    monkeypatch.setattr(SQLiteTransaction, "put_artifact", original)
    (execute,) = [
        item
        for item in host.runtime.list_outbox(host.receipt.run_id)
        if item.kind == "execute"
    ]
    later = execute.claim_expires_at + timedelta(seconds=1)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=UTC):
            return later.astimezone(tz)

    monkeypatch.setattr("macp.runtime.dispatch.datetime", Clock)
    monkeypatch.setattr("macp.runtime.publication.datetime", Clock)
    dispatch(host)
    assert len(host.executor.submits) == 1
    assert len(host.executor.inspections) == 1
    assert len(host.bridge.controller.committed_exports(host.receipt)) == 1


def test_delivery_claim_expiring_at_commit_rolls_back_then_inspects_once(
    export_host, monkeypatch
):
    host = export_host
    commit(host)
    clock = {"now": None}
    original_record = ExportVerifier.record

    class Clock(datetime):
        @classmethod
        def now(cls, tz=UTC):
            instant = clock["now"]
            return datetime.now(tz) if instant is None else instant.astimezone(tz)

    def expire_after_publication(verifier, tx, graph, *args, **kwargs):
        record = original_record(verifier, tx, graph, *args, **kwargs)
        (execute,) = [
            item
            for item in host.runtime.list_outbox(host.receipt.run_id)
            if item.kind == "execute"
        ]
        assert execute.state == "claimed" and execute.claim_expires_at > Clock.now()
        clock["now"] = execute.claim_expires_at + timedelta(microseconds=1)
        return record

    monkeypatch.setattr("macp.runtime.dispatch.datetime", Clock)
    monkeypatch.setattr("macp.runtime.publication.datetime", Clock)
    monkeypatch.setattr(ExportVerifier, "record", expire_after_publication)
    with pytest.raises(RuntimeBlocked, match="executor_outcome_uncertain"):
        dispatch(host)
    assert_unpublished(host)
    assert host.runtime.get_task(host.binding.task.task_id).state == "waiting_for_tool"
    before = host.runtime.list_outbox(host.receipt.run_id)
    assert not any(item.kind == "deliver_message" for item in before)
    (expired,) = [item for item in before if item.kind == "execute"]
    assert expired.state == "claimed" and expired.claim_expires_at < Clock.now()

    monkeypatch.setattr(ExportVerifier, "record", original_record)
    (observed,) = dispatch(host)
    (record,) = host.bridge.controller.committed_exports(host.receipt)
    assert record.job_id == observed.job_id
    assert len(host.executor.submits) == 1
    assert host.executor.inspections == [record.job_id]
    (delivered,) = [
        item
        for item in host.runtime.list_outbox(host.receipt.run_id)
        if item.kind == "execute"
    ]
    assert delivered.state == "delivered"
    assert delivered.claim_revision == expired.claim_revision + 1

    # A private receipt without its atomic execution acknowledgement is not
    # accepted even if the operation and artifact rows otherwise look complete.
    original_outbox = host.runtime.list_outbox

    def without_acknowledgement(run_id):
        return tuple(
            expired if item.dispatch_id == expired.dispatch_id else item
            for item in original_outbox(run_id)
        )

    monkeypatch.setattr(host.runtime, "list_outbox", without_acknowledgement)
    assert host.bridge.controller.committed_exports(host.receipt) == ()


def test_two_exports_have_distinct_private_message_sequences(export_host):
    host = export_host
    first, second = response(host, "first bytes"), response(host, "second bytes")
    turns = host.bridge.run_fake_transcript(host.item.work_item_id, [first, second])
    assert len(turns) == 2
    records = host.bridge.controller.committed_exports(host.receipt)
    assert len(records) == 2
    messages = [
        item.payload
        for item in host.runtime.list_outbox(host.receipt.run_id)
        if item.kind == "deliver_message"
    ]
    assert {message.channel_sequence for message in messages} == {
        500_000_000,
        500_000_001,
    }
    assert len(host.executor.submits) == 2
    assert host.bridge.controller.committed_stage_records(host.receipt) == ()
