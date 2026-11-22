"""Authorized evidence reads and safe shared projections, not Docker acceptance.

All checks below use inert in-memory observations and already-published synthetic
artifact metadata. No file is repaired/exported, no subprocess or network model
is executed, and no root delivery is accepted.
"""

from __future__ import annotations

import json
import queue
import threading
from concurrent.futures import Future
from dataclasses import replace
from datetime import UTC, datetime
from http.client import HTTPConnection
from types import SimpleNamespace

import pytest

from macp.contracts.domain import (
    AclEntry,
    Artifact,
    ArtifactRef,
    ModelProposal,
    RelativePath,
    ResourceId,
    SnapshotRef,
    derive_operation_id,
)
from macp.contracts.handoff import OperationObservation
from macp.contracts.ports import JobObservation
from macp.runtime.dispatch import ToolRuntimeConfig
from macp.runtime.engine import RuntimeBlocked, stable_id
from macp.runtime.evidence import CandidateEvidence, EvidenceRuntimeConfig
from macp.workspace.models import (
    CancelWorkItem,
    ClaimWorkItem,
    PostMessage,
    SubmitWorkItem,
)
from macp.workspace.service import (
    APIError,
    WorkspaceHTTPServer,
    WorkspaceService,
    json_value,
)
from macp.workspace.store import WorkspaceAuthorizationError

PRIVATE_OUTPUT = "PRIVATE_CAPTURED_CHECK_OUTPUT"
PRIVATE_SUMMARY = "PRIVATE_MODEL_RESULT_NARRATIVE"


class SyntheticCheckArguments(ModelProposal):
    resource_id: ResourceId
    path: RelativePath


class SyntheticCheckExecutor:
    """Inert ExecutorPort fixture: it never reads a path or runs a program."""

    def __init__(self):
        self.submissions = []
        self.records = {}

    async def submit(self, request):
        self.submissions.append(request)
        observed = JobObservation(
            job_id=stable_id("job", request.identity.operation_id),
            operation_id=request.identity.operation_id,
            fence=request.fence,
            state="ended",
            termination_confirmed=True,
            observed_at=datetime.now(UTC),
            result=OperationObservation(
                operation_id=request.identity.operation_id,
                ok=True,
                error_code=None,
                stdout=PRIVATE_OUTPUT,
                stderr="",
                exit_code=0,
                timed_out=False,
                duration_ms=1,
                safe_summary=PRIVATE_OUTPUT,
            ),
        )
        self.records[observed.job_id] = observed
        return observed

    async def inspect(self, job_id):
        return self.records[job_id]

    async def cancel(self, job_id, _reason):
        return self.records[job_id]


def create_evidence_host(database, *, enabled=True, bob_can_read=False):
    source = {"candidate": None, "allowed": True}
    base = SnapshotRef(
        snapshot_id=stable_id("snapshot", "private-base"),
        content_hash="a" * 64,
        revision="synthetic_base_v1",
    )
    candidate = SnapshotRef(
        snapshot_id=stable_id("snapshot", "private-candidate"),
        content_hash="b" * 64,
        revision="synthetic_candidate_v1",
    )
    executor = SyntheticCheckExecutor()
    tools = ToolRuntimeConfig(
        argument_models={"fs.read": SyntheticCheckArguments},
        reference_validators={"fs.read": lambda arguments, known: arguments.resource_id in known},
        executor=executor,
        snapshot_for=lambda _binding: candidate,
        authorize_request=lambda request, grant: (
            request.arguments.resource_id in grant.readable_resources
            and request.arguments.path == "private_fixture.py"
            and request.snapshot == candidate
        ),
        config_version="synthetic_evidence_tools_v1",
    )
    evidence = EvidenceRuntimeConfig(
        config_version="synthetic_evidence_v1",
        capture=lambda _binding: source["candidate"],
        verify_snapshot=lambda _binding, value: value == source["candidate"],
        authorize_current=lambda _binding, value: source["allowed"] and value == source["candidate"],
        authorize_check=lambda request, value: (
            request.tool_name == "fs.read"
            and request.snapshot == value.candidate_snapshot
            and request.arguments.path == "private_fixture.py"
        ),
    ) if enabled else None
    service = WorkspaceService(database, tools=tools, evidence=evidence)
    try:
        owner, bob = service.setup.members
        message = service.workspace.post(owner, PostMessage(
            thread_id=service.setup.thread.thread_id,
            body="Discuss the requested repair without private evidence.",
            idempotency_key="evidence-message",
        ))
        item = service.workspace.submit(owner, SubmitWorkItem(
            source_message_id=message.message_id,
            objective="Inspect the supplied synthetic evidence.",
            idempotency_key="evidence-submit",
        ))
        command = service.workspace.claim(owner, ClaimWorkItem(
            work_item_id=item.work_item_id,
            expected_revision=item.revision,
            idempotency_key="evidence-claim",
        ))
        binding = service.bridge.reconcile(command.command_id)
        worker = service.bridge.start(item.work_item_id)
        receipt = service.bridge._receipt(command)
        graph = service.bridge.controller.load(receipt)
        acl = [
            AclEntry(principal_id=worker.grant.subject_id, rights=("read", "share")),
            AclEntry(principal_id=owner.user_id, rights=("read",)),
            AclEntry(principal_id=graph.root_session.agent_id, rights=("read",)),
        ]
        if bob_can_read:
            acl.append(AclEntry(principal_id=bob.user_id, rights=("read",)))
        artifact = Artifact(
            artifact_id=stable_id("artifact", worker.run.run_id + ":private-candidate"),
            content_hash="c" * 64,
            owner_id=owner.user_id,
            project_id=worker.run.project_id,
            run_id=worker.run.run_id,
            media_type="text/plain",
            base_revision=base,
            creation_attempt_id=worker.attempt.attempt_id,
            generation=worker.attempt.generation,
            acl=tuple(acl),
        )
        with service.runtime.transaction() as tx:
            tx.put_artifact(artifact, service.bridge.controller.fence(worker.attempt))
        source["candidate"] = CandidateEvidence(
            fixture_id="private_fixture_evidence_v1",
            base_snapshot=base,
            candidate_snapshot=candidate,
            changed_files=("private_fixture.py",),
            artifact_refs=(ArtifactRef(artifact_id=artifact.artifact_id, content_hash=artifact.content_hash),),
            required_check_ids=(derive_operation_id(worker.attempt.attempt_id, 0, 0),),
            source_claim_revision=worker.source.claim_revision,
            source_input_revision=worker.source.input_revision,
        )
        return SimpleNamespace(
            service=service, owner=owner, bob=bob, item=item, command=command,
            binding=binding, worker=worker, receipt=receipt, artifact=artifact,
            candidate=source["candidate"], source=source, tools=tools, evidence=evidence,
            executor=executor, tokens=dict(service.setup.tokens), database=database,
        )
    except BaseException:
        service.close()
        raise


@pytest.fixture
def evidence_host(tmp_path):
    host = create_evidence_host(tmp_path / "evidence.sqlite3")
    try:
        yield host
    finally:
        host.service.close()


def tool_response(host):
    return json.dumps({
        "kind": "call_tool",
        "args": {
            "tool_name": "fs.read",
            "arguments": {
                "resource_id": host.worker.grant.readable_resources[0],
                "path": "private_fixture.py",
            },
        },
    })


def complete_coding(host):
    proposal = json.dumps({
        "kind": "report_result",
        "args": {
            "artifact_ids": [host.artifact.artifact_id],
            "check_operation_ids": list(host.candidate.required_check_ids),
            "summary": PRIVATE_SUMMARY,
            "claimed_outcome": "completed",
            "remaining_issues": [],
        },
    })
    turns = host.service.bridge.run_fake_transcript(
        host.item.work_item_id, [tool_response(host), proposal]
    )
    assert len(turns) == 2
    assert all(turn.error_code is None for turn in turns)
    return turns


def api_evidence(host, member=None):
    member = host.owner if member is None else member
    return host.service.request(
        host.tokens[member.user_id], "GET", f"/v1/evidence?work_item_id={host.item.work_item_id}"
    )["data"]


def test_authorized_evidence_read_preserves_coding_and_root_boundaries(evidence_host):
    host = evidence_host
    turns = complete_coding(host)
    view = api_evidence(host)
    assert view["available"] is True
    stage, handoff = view["coding_stages"][0]["stage"], view["coding_stages"][0]["handoff"]
    assert stage["verdict"] == "accepted"
    assert stage["root_final_validation"] == "pending"
    assert handoff["artifact_refs"][0]["artifact_id"] == host.artifact.artifact_id
    assert handoff["checks"][0]["stdout"] == PRIVATE_OUTPUT
    assert view["task_state"] == "succeeded"
    assert view["root_task_state"] == "queued"
    assert view["run_state"] == "active"
    assert view["delivery_state"] == "in_progress"
    assert view["delivery_accepted"] is False
    assert view["isolation_acceptance"] == "not_established"
    current = host.service.workspace.work_item(host.item.work_item_id)
    assert current.waiting_reason == "root_final_verification_pending"
    assert host.artifact.artifact_id in turns[1].prompt
    assert turns[0].binding.source.input_artifact_ids == turns[1].binding.source.input_artifact_ids == ()
    assert turns[1].projection.context.artifacts == ()
    assert len(host.executor.submissions) == 1


def test_shared_thread_never_receives_private_evidence_or_model_narrative(evidence_host):
    host = evidence_host
    complete_coding(host)
    assert host.service.workspace.get_item(host.bob, host.item.work_item_id) is not None
    with pytest.raises(APIError) as failure:
        api_evidence(host, host.bob)
    assert failure.value.status == 403
    events = host.service.workspace.list_events(host.bob, host.bob.workspace_id)
    encoded = json.dumps(json_value(events))
    for private in (
        host.artifact.artifact_id, host.artifact.content_hash,
        host.candidate.candidate_snapshot.snapshot_id, host.candidate.candidate_snapshot.content_hash,
        host.candidate.required_check_ids[0], "private_fixture.py", host.candidate.fixture_id,
        PRIVATE_OUTPUT, PRIVATE_SUMMARY,
    ):
        assert private not in encoded
    stages = [event for event in events["events"] if event.kind == "runtime_coding_stage"]
    assert len(stages) == 1
    assert stages[0].payload["verdict"] == "accepted"
    assert stages[0].payload["delivery_accepted"] is False


def test_evidence_get_rechecks_membership_and_per_artifact_acl(evidence_host):
    host = evidence_host
    complete_coding(host)
    assert api_evidence(host)["available"]
    host.service.workspace.set_thread_member(
        host.owner, host.item.thread_id, host.owner.user_id, False
    )
    with pytest.raises(APIError) as failure:
        api_evidence(host)
    assert failure.value.status == 403
    with pytest.raises(WorkspaceAuthorizationError):
        host.service.bridge.evidence_view(host.owner, host.item.work_item_id)


def test_second_human_can_read_only_when_artifact_acl_explicitly_includes_them(tmp_path):
    host = create_evidence_host(tmp_path / "shared-evidence.sqlite3", bob_can_read=True)
    try:
        complete_coding(host)
        assert api_evidence(host, host.bob)["available"] is True
        host.service.workspace.set_member_enabled(host.owner, host.bob.user_id, False)
        with pytest.raises(APIError) as failure:
            api_evidence(host, host.bob)
        assert failure.value.status == 401
    finally:
        host.service.close()


def test_evidence_read_is_replay_safe_and_never_recaptures_or_invokes_models(evidence_host, monkeypatch):
    host = evidence_host
    complete_coding(host)
    expected = api_evidence(host)
    before = host.service.workspace.list_events(host.owner, host.owner.workspace_id)

    def forbidden(*_args, **_kwargs):
        pytest.fail("A stored-evidence read must not capture, score or execute anything.")

    monkeypatch.setattr(host.service.bridge.controller, "run_fake_turn", forbidden)
    host.source["candidate"] = None
    assert api_evidence(host) == expected
    assert api_evidence(host) == expected
    assert host.service.bridge.project_evidence_status(host.item.work_item_id) == 0
    assert host.service.workspace.list_events(host.owner, host.owner.workspace_id) == before
    assert len(host.executor.submissions) == 1


def test_cancelled_work_keeps_authorized_historical_evidence_but_cannot_project(evidence_host):
    host = evidence_host
    complete_coding(host)
    expected = api_evidence(host)["coding_stages"]
    current = host.service.workspace.work_item(host.item.work_item_id)
    host.service.workspace.cancel(host.owner, CancelWorkItem(
        work_item_id=current.work_item_id, expected_revision=current.revision,
        idempotency_key="close-after-evidence",
    ))
    host.service.bridge.cancel(current.work_item_id)
    actual = api_evidence(host)
    assert actual["coding_stages"] == expected
    assert actual["delivery_state"] == "closed"
    assert actual["delivery_accepted"] is False
    with pytest.raises(WorkspaceAuthorizationError):
        host.service.bridge.project_evidence_status(current.work_item_id)


@pytest.mark.parametrize("forgery", ["hash", "acl", "missing", "operation"])
def test_evidence_read_revalidates_public_records_instead_of_trusting_projection(
    evidence_host, monkeypatch, forgery
):
    from macp.storage.sqlite_store import SQLiteTransaction

    host = evidence_host
    complete_coding(host)
    original_artifact = SQLiteTransaction.get_artifact
    original_operation = SQLiteTransaction.get_operation

    def artifact(self, identity):
        observed = original_artifact(self, identity)
        if identity != host.artifact.artifact_id:
            return observed
        if forgery == "hash":
            return observed.model_copy(update={"content_hash": "d" * 64})
        if forgery == "acl":
            return observed.model_copy(update={"acl": ()})
        return None if forgery == "missing" else observed

    def operation(self, identity):
        observed = original_operation(self, identity)
        if forgery == "operation" and identity in host.candidate.required_check_ids:
            return observed.model_copy(update={
                "result": observed.result.model_copy(update={"stdout": "modified evidence"}),
            })
        return observed

    monkeypatch.setattr(SQLiteTransaction, "get_artifact", artifact)
    monkeypatch.setattr(SQLiteTransaction, "get_operation", operation)
    with pytest.raises(APIError) as failure:
        api_evidence(host)
    assert failure.value.status in {403, 503}


def test_reopen_reuses_persisted_stage_without_a_model_or_duplicate_projection(evidence_host):
    host = evidence_host
    complete_coding(host)
    expected = api_evidence(host)
    before = host.service.workspace.list_events(host.owner, host.owner.workspace_id)
    host.service.close()
    with WorkspaceService(host.database, tools=host.tools, evidence=host.evidence) as reopened:
        actual = reopened.request(
            host.tokens[host.owner.user_id], "GET", f"/v1/evidence?work_item_id={host.item.work_item_id}"
        )["data"]
        assert actual == expected
        assert reopened.workspace.list_events(host.owner, host.owner.workspace_id) == before
        assert reopened.bridge.controller.max_observed_model_concurrency == 0


def test_changed_evidence_policy_cannot_resume_restart_or_cleanup(evidence_host):
    host = evidence_host
    changed = replace(host.evidence, config_version="different_evidence_v2")
    host.service.bridge.controller.evidence = changed
    assert host.service.bridge.ready(host.item.work_item_id) is False
    with pytest.raises(RuntimeBlocked, match="runtime_configuration_mismatch"):
        host.service.bridge.reconcile_pending()
    current = host.service.workspace.work_item(host.item.work_item_id)
    host.service.workspace.cancel(host.owner, CancelWorkItem(
        work_item_id=current.work_item_id, expected_revision=current.revision,
        idempotency_key="evidence-policy-cancel",
    ))
    with pytest.raises(RuntimeBlocked, match="runtime_configuration_mismatch"):
        host.service.bridge.cancel(host.item.work_item_id)
    assert host.executor.submissions == []


def test_tools_only_redact_private_outputs_and_free_form_worker_messages(tmp_path):
    host = create_evidence_host(tmp_path / "tools-only.sqlite3", enabled=False)
    try:
        message = json.dumps({
            "kind": "ask_human", "args": {
                "question": PRIVATE_SUMMARY,
                "answer_contract": "A reviewed response.", "deadline_seconds": 30,
            },
        })
        turns = host.service.bridge.run_fake_transcript(
            host.item.work_item_id, [tool_response(host), message]
        )
        assert len(turns) == 2
        events = host.service.workspace.list_events(host.bob, host.bob.workspace_id)
        encoded = json.dumps(json_value(events))
        assert PRIVATE_OUTPUT not in encoded
        assert PRIVATE_SUMMARY not in encoded
        assert host.candidate.required_check_ids[0] not in encoded
        assert api_evidence(host)["available"] is False
    finally:
        host.service.close()


@pytest.fixture
def evidence_http_host(tmp_path):
    ready, controls = queue.Queue(), queue.Queue()

    class OwnerThreadServer(WorkspaceHTTPServer):
        def service_actions(self):
            super().service_actions()
            try:
                action, result = controls.get_nowait()
            except queue.Empty:
                return
            try:
                result.set_result(action())
            except BaseException as exc:  # noqa: BLE001 - return owner-thread test failures.
                result.set_exception(exc)

    def serve():
        host = None
        try:
            host = create_evidence_host(tmp_path / "http-evidence.sqlite3")
            complete_coding(host)
            with OwnerThreadServer(("127.0.0.1", 0), host.service) as server:
                ready.put((host, server))
                server.serve_forever(poll_interval=0.02)
        except BaseException as exc:  # noqa: BLE001 - forward thread setup failures to pytest.
            ready.put(exc)
        finally:
            if host is not None:
                host.service.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    result = ready.get(timeout=15)
    if isinstance(result, BaseException):
        raise result
    host, server = result

    def on_owner(action):
        future = Future()
        controls.put((action, future))
        return future.result(timeout=5)

    try:
        yield host, server, on_owner
    finally:
        server.shutdown()
        thread.join(timeout=10)
        assert not thread.is_alive()


def test_actual_http_evidence_acl_replay_and_current_membership(evidence_http_host):
    host, server, on_owner = evidence_http_host

    def request(member, path):
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        try:
            connection.request("GET", path, headers={
                "Authorization": f"Bearer {host.tokens[member.user_id]}",
            })
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    path = f"/v1/evidence?work_item_id={host.item.work_item_id}"
    status, first = request(host.owner, path)
    assert status == 200
    assert first["data"]["coding_stages"][0]["handoff"]["checks"][0]["stdout"] == PRIVATE_OUTPUT
    events = request(host.owner, "/v1/events")
    assert request(host.owner, path) == (status, first)
    assert request(host.owner, "/v1/events") == events
    denied, body = request(host.bob, path)
    assert denied == 403
    assert body["error"] == "scope_denied"
    assert host.artifact.artifact_id not in json.dumps(body)
    assert request(host.bob, f"/v1/item?work_item_id={host.item.work_item_id}")[0] == 200
    on_owner(lambda: host.service.workspace.set_member_enabled(host.owner, host.owner.user_id, False))
    assert request(host.owner, path)[0] == 401
    assert len(host.executor.submissions) == 1
