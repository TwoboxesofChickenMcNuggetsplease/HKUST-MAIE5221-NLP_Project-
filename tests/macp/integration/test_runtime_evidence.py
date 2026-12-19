"""Synthetic trusted-evidence orchestration, not file repair or isolation proof."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from macp.contracts.domain import (
    AclEntry,
    Artifact,
    ArtifactRef,
    SnapshotRef,
    derive_operation_id,
)
from macp.runtime.dispatch import ToolRuntimeConfig
from macp.runtime.engine import RuntimeBlocked, stable_id
from macp.runtime.evidence import CandidateEvidence, EvidenceRuntimeConfig
from macp.storage.sqlite_store import SQLiteStore
from macp.workspace.bridge import WorkspaceBridge
from macp.workspace.models import ClaimWorkItem, PostMessage, SubmitWorkItem
from macp.workspace.store import WorkspaceStore
from tests.macp.integration.test_runtime_tool_dispatch import (
    MemoryBrokerExecutor,
    ReadArguments,
    tool_response,
)


@pytest.fixture
def evidence_host(tmp_path):
    executor = MemoryBrokerExecutor()
    base = SnapshotRef(
        snapshot_id=stable_id("snapshot", "evidence-base"),
        content_hash="a" * 64,
        revision="synthetic_base_v1",
    )
    snapshot = SnapshotRef(
        snapshot_id=stable_id("snapshot", "evidence-candidate"),
        content_hash="b" * 64,
        revision="synthetic_candidate_v1",
    )
    state = {"candidate": None, "verify_ok": True, "current_ok": True, "check_ok": True}
    config = ToolRuntimeConfig(
        argument_models={"fs.read": ReadArguments},
        reference_validators={
            "fs.read": lambda arguments, known: arguments.resource_id in known
        },
        executor=executor,
        snapshot_for=lambda _binding: snapshot,
        authorize_request=lambda request, grant: (
            request.snapshot == snapshot
            and request.arguments.path == "fixture.py"
            and request.arguments.resource_id in grant.readable_resources
        ),
        config_version="synthetic_evidence_tools_v1",
    )
    evidence = EvidenceRuntimeConfig(
        config_version="synthetic_evidence_v1",
        capture=lambda _binding: state["candidate"],
        verify_snapshot=lambda _binding, value: (
            state["verify_ok"] and value == state["candidate"]
        ),
        authorize_current=lambda _binding, value: (
            state["current_ok"] and value == state["candidate"]
        ),
        authorize_check=lambda request, value: (
            state["check_ok"]
            and request.tool_name == "fs.read"
            and request.snapshot == value.candidate_snapshot
            and request.arguments.path == "fixture.py"
        ),
    )
    path = tmp_path / "evidence.sqlite3"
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
                body="Inspect synthetic trusted evidence only.",
                idempotency_key="evidence-message",
            ),
        )
        item = workspace.submit(
            member,
            SubmitWorkItem(
                source_message_id=message.message_id,
                objective="Validate a synthetic candidate.",
                idempotency_key="evidence-item",
            ),
        )
        command = workspace.claim(
            member,
            ClaimWorkItem(
                work_item_id=item.work_item_id,
                expected_revision=item.revision,
                idempotency_key="evidence-claim",
            ),
        )
        bridge = WorkspaceBridge(runtime, workspace, tools=config, evidence=evidence)
        bridge.reconcile(command.command_id)
        binding = bridge.start(item.work_item_id)
        receipt = bridge._receipt(command)
        root = bridge.controller.load(receipt).root_session
        executor.grant = binding.grant
        artifact = Artifact(
            artifact_id=stable_id("artifact", binding.run.run_id + ":candidate"),
            content_hash="c" * 64,
            owner_id=member.user_id,
            project_id=binding.run.project_id,
            run_id=binding.run.run_id,
            media_type="text/plain",
            base_revision=base,
            creation_attempt_id=binding.attempt.attempt_id,
            generation=binding.attempt.generation,
            acl=(
                AclEntry(
                    principal_id=binding.grant.subject_id, rights=("read", "share")
                ),
                AclEntry(principal_id=member.user_id, rights=("read",)),
                AclEntry(principal_id=root.agent_id, rights=("read",)),
            ),
        )
        with runtime.transaction() as tx:
            tx.put_artifact(artifact, bridge.controller.fence(binding.attempt))
        check_id = derive_operation_id(binding.attempt.attempt_id, 0, 0)
        candidate = CandidateEvidence(
            fixture_id="synthetic_fixture_v1",
            base_snapshot=base,
            candidate_snapshot=snapshot,
            changed_files=("fixture.py",),
            artifact_refs=(
                ArtifactRef(
                    artifact_id=artifact.artifact_id,
                    content_hash=artifact.content_hash,
                ),
            ),
            required_check_ids=(check_id,),
            source_claim_revision=binding.source.claim_revision,
            source_input_revision=binding.source.input_revision,
        )
        state["candidate"] = candidate
        executor.transform = lambda observation: observation.model_copy(
            update={
                "result": observation.result.model_copy(
                    update={
                        "exit_code": 0,
                        "timed_out": False,
                        "duration_ms": 1,
                    }
                )
                if observation.result
                else None,
            }
        )
        report = json.dumps(
            {
                "kind": "report_result",
                "args": {
                    "artifact_ids": [artifact.artifact_id],
                    "check_operation_ids": [check_id],
                    "summary": "Synthetic candidate; not an actual repair or Docker test.",
                    "claimed_outcome": "completed",
                    "remaining_issues": [],
                },
            }
        )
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
            tool_config=config,
            evidence_config=evidence,
            artifact=artifact,
            candidate=candidate,
            check_id=check_id,
            state=state,
            report=report,
        )


def run_check(host):
    return host.bridge.run_fake_turn(
        host.item.work_item_id, [tool_response(host), host.report]
    )


def finish(host):
    return host.bridge.run_fake_turn(host.item.work_item_id)


def test_coding_success_does_not_accept_root_or_delivery(evidence_host):
    host = evidence_host
    run_check(host)
    outcome = finish(host)
    assert outcome.error_code is None
    graph = host.bridge.controller.load(host.receipt)
    assert (graph.task.state, graph.attempt.state, graph.attempt.exit_reason) == (
        "succeeded",
        "ended",
        "completed",
    )
    assert (graph.root_task.state, graph.run.state) == ("queued", "active")
    assert host.workspace.work_item(host.item.work_item_id).delivery_state != "done"
    (handoff,) = host.bridge.controller.committed_handoffs(host.receipt)
    (stage,) = host.bridge.controller.committed_stage_records(host.receipt)
    assert stage.verdict == "accepted"
    assert stage.delivery_accepted is False
    assert stage.root_final_validation == "pending"
    assert stage.isolation_acceptance == "not_established"
    assert handoff.checks[0].checked_snapshot == host.candidate.candidate_snapshot
    assert handoff.artifact_refs == host.candidate.artifact_refs
    before = host.runtime.list_outbox(host.receipt.run_id)
    host.bridge.controller.commit_worker_turn(host.receipt, outcome)
    assert host.runtime.list_outbox(host.receipt.run_id) == before


def test_verified_already_stored_executor_artifact_is_supported(evidence_host):
    host = evidence_host
    transform = host.executor.transform
    host.executor.transform = lambda observation: transform(observation).model_copy(
        update={
            "result": transform(observation).result.model_copy(
                update={
                    "artifact_ids": (host.artifact.artifact_id,),
                }
            ),
        }
    )
    run_check(host)
    finish(host)
    assert host.runtime.get_task(host.binding.task.task_id).state == "succeeded"


def test_unpublished_executor_artifact_cannot_be_invented(evidence_host):
    host = evidence_host
    transform = host.executor.transform
    host.executor.transform = lambda observation: transform(observation).model_copy(
        update={
            "result": transform(observation).result.model_copy(
                update={
                    "artifact_ids": (stable_id("artifact", "unpublished"),),
                }
            ),
        }
    )
    with pytest.raises(RuntimeBlocked, match="executor_outcome_uncertain"):
        run_check(host)
    operation = host.runtime.get_operation(host.check_id)
    assert operation.state == "uncertain"
    assert operation.job_id is not None
    assert not host.bridge.controller.committed_handoffs(host.receipt)


def test_successful_child_stays_successful_when_pending_root_expires(
    evidence_host, monkeypatch
):
    host = evidence_host
    run_check(host)
    finish(host)
    graph = host.bridge.controller.load(host.receipt)
    future = graph.run.wall_deadline_at + timedelta(seconds=1)

    class ExpiredClock(datetime):
        @classmethod
        def now(cls, tz=UTC):
            return future.astimezone(tz)

    monkeypatch.setattr("macp.runtime.engine.datetime", ExpiredClock)
    assert host.bridge.controller.sweep_deadline(host.receipt)
    after = host.bridge.controller.load(host.receipt)
    assert after.task == graph.task
    assert after.attempt == graph.attempt
    assert (after.root_task.state, after.run.state) == ("failed", "failed")


def test_versioned_policy_drift_is_rejected_before_new_effect(evidence_host):
    host = evidence_host
    run_check(host)
    host.bridge.controller.evidence = replace(
        host.evidence_config, config_version="changed_v2"
    )
    with pytest.raises((RuntimeBlocked, RuntimeError, ValueError)):
        finish(host)
    assert host.runtime.get_task(host.binding.task.task_id).state != "succeeded"
