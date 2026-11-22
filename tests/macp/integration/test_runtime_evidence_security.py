"""Adversarial host-evidence orchestration; no file export or Docker is tested.

The companion fixture explicitly injects synthetic trusted records. Corrupted
public-reader results below test the new adapter's own checks without changing
the frozen schema, storage implementation, or actual immutable rows.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace

import pytest
from pydantic import ValidationError

from macp.adapters.provider_usage import TurnFailure
from macp.contracts.domain import ArtifactRef, derive_operation_id
from macp.runtime.engine import RuntimeBlocked, stable_id
from macp.runtime.evidence import CandidateEvidence, EvidenceBlocked, EvidenceVerifier
from macp.storage.sqlite_store import ConflictError, SQLiteTransaction
from macp.workspace.models import CancelWorkItem
from tests.macp.integration import test_runtime_evidence as evidence_cases

evidence_host = evidence_cases.evidence_host
run_check = evidence_cases.run_check
finish = evidence_cases.finish
pytestmark = pytest.mark.usefixtures("week02_no_network")


def assert_not_accepted(host):
    """A typed refusal or durable failure must never leave a success artifact."""
    try:
        result = finish(host)
    except (RuntimeBlocked, EvidenceBlocked, TurnFailure, ConflictError):
        result = None
    graph = host.bridge.controller.load(host.receipt)
    assert graph.task.state != "succeeded"
    assert graph.root_task.state != "succeeded"
    assert graph.run.state != "succeeded"
    assert host.workspace.work_item(host.item.work_item_id).delivery_state != "done"
    return result


def replace_policy(host, **updates):
    host.bridge.controller.evidence = replace(host.evidence_config, **updates)


@pytest.mark.parametrize(
    "case",
    [
        "identity", "run", "project", "attempt", "generation", "owner",
        "hash", "base", "missing_base", "no_acl", "no_owner_read",
        "no_worker_read", "no_worker_share", "no_root_read",
    ],
)
def test_public_artifact_metadata_is_rechecked_before_acceptance(
    evidence_host, monkeypatch, case
):
    host = evidence_host
    run_check(host)
    read = SQLiteTransaction.get_artifact
    root = host.bridge.controller.load(host.receipt).root_session

    def inconsistent(tx, artifact_id):
        artifact = read(tx, artifact_id)
        if artifact is None or artifact_id != host.artifact.artifact_id:
            return artifact
        updates = {
            "identity": {"artifact_id": stable_id("artifact", "foreign-evidence")},
            "run": {"run_id": stable_id("run", "foreign-evidence")},
            "project": {"project_id": stable_id("project", "foreign-evidence")},
            "attempt": {"creation_attempt_id": stable_id("attempt", "foreign-evidence")},
            "generation": {"generation": artifact.generation + 1},
            "owner": {"owner_id": stable_id("user", "foreign-evidence")},
            "hash": {"content_hash": "f" * 64},
            "base": {"base_revision": artifact.base_revision.model_copy(
                update={"content_hash": "f" * 64}
            )},
            "missing_base": {"base_revision": None},
            "no_acl": {"acl": ()},
        }
        if case in updates:
            return artifact.model_copy(update=updates[case])
        principal = {
            "no_owner_read": host.binding.run.owner_id,
            "no_worker_read": host.binding.grant.subject_id,
            "no_worker_share": host.binding.grant.subject_id,
            "no_root_read": root.agent_id,
        }[case]
        removed = "share" if case == "no_worker_share" else "read"
        acl = []
        for entry in artifact.acl:
            if entry.principal_id != principal:
                acl.append(entry)
            else:
                rights = tuple(right for right in entry.rights if right != removed)
                if rights:
                    acl.append(entry.model_copy(update={"rights": rights}))
        return artifact.model_copy(update={"acl": tuple(acl)})

    monkeypatch.setattr(SQLiteTransaction, "get_artifact", inconsistent)
    assert_not_accepted(host)
    assert not host.bridge.controller.committed_handoffs(host.receipt)


@pytest.mark.parametrize(
    "case",
    ["no_job", "pending", "uncertain", "failed_with_ok", "foreign_task", "foreign_attempt"],
)
def test_result_fields_alone_cannot_replace_terminal_attributed_check(
    evidence_host, monkeypatch, case
):
    host = evidence_host
    run_check(host)
    read = SQLiteTransaction.get_operation

    def inconsistent(tx, operation_id):
        operation = read(tx, operation_id)
        if operation is None or operation_id != host.check_id:
            return operation
        if case == "foreign_attempt":
            other_attempt = stable_id("attempt", "foreign-check-producer")
            other_operation = derive_operation_id(
                other_attempt, operation.identity.turn_index, operation.identity.command_index
            )
            return operation.model_copy(update={
                "identity": operation.identity.model_copy(update={
                    "operation_id": other_operation, "attempt_id": other_attempt,
                }),
                "fence": operation.fence.model_copy(update={"attempt_id": other_attempt}),
                "result": operation.result.model_copy(update={"operation_id": other_operation}),
            })
        updates = {
            "no_job": {"job_id": None},
            "pending": {"state": "pending"},
            "uncertain": {"state": "uncertain"},
            "failed_with_ok": {"state": "failed"},
            "foreign_task": {"fence": operation.fence.model_copy(
                update={"task_id": stable_id("task", "foreign-evidence")}
            )},
        }
        return operation.model_copy(update=updates[case])

    monkeypatch.setattr(SQLiteTransaction, "get_operation", inconsistent)
    assert_not_accepted(host)
    assert not host.bridge.controller.committed_handoffs(host.receipt)


@pytest.mark.parametrize(
    "case",
    ["missing", "duplicate", "unconsumed", "run", "session", "grant", "snapshot"],
)
def test_check_needs_one_consumed_execution_request_for_the_same_candidate(
    evidence_host, monkeypatch, case
):
    host = evidence_host
    run_check(host)
    original = host.runtime.list_outbox

    def inconsistent(run_id):
        items = []
        for item in original(run_id):
            if item.kind != "execute" or item.operation_id != host.check_id:
                items.append(item)
                continue
            if case == "missing":
                continue
            if case == "duplicate":
                items.extend((item, item))
                continue
            if case == "unconsumed":
                items.append(item.model_copy(update={"state": "pending"}))
                continue
            updates = {
                "run": {"run_id": stable_id("run", "foreign-request")},
                "session": {"session_id": stable_id("session", "foreign-request")},
                "grant": {"grant_id": stable_id("grant", "foreign-request")},
                "snapshot": {"snapshot": item.payload.snapshot.model_copy(
                    update={"content_hash": "f" * 64}
                )},
            }
            items.append(item.model_copy(update={
                "payload": item.payload.model_copy(update=updates[case])
            }))
        return tuple(items)

    monkeypatch.setattr(host.runtime, "list_outbox", inconsistent)
    assert_not_accepted(host)
    assert not host.bridge.controller.committed_handoffs(host.receipt)


@pytest.mark.parametrize(
    "case",
    ["candidate_hash", "candidate_id", "candidate_revision", "base_hash",
     "check_set", "artifact_set", "artifact_hash", "claim_revision", "input_revision"],
)
def test_candidate_capture_cannot_change_the_checked_snapshot_or_exact_sets(
    evidence_host, case
):
    host = evidence_host
    run_check(host)
    candidate = host.state["candidate"]
    if case.startswith("candidate_"):
        field = {"candidate_hash": "content_hash", "candidate_id": "snapshot_id",
                 "candidate_revision": "revision"}[case]
        value = {"content_hash": "f" * 64,
                 "snapshot_id": stable_id("snapshot", "foreign-evidence"),
                 "revision": "foreign_v2"}[field]
        updates = {"candidate_snapshot": candidate.candidate_snapshot.model_copy(
            update={field: value}
        )}
    elif case == "base_hash":
        updates = {"base_snapshot": candidate.base_snapshot.model_copy(
            update={"content_hash": "f" * 64}
        )}
    elif case == "check_set":
        updates = {"required_check_ids": (derive_operation_id(
            host.binding.attempt.attempt_id, 9, 0
        ),)}
    elif case == "artifact_set":
        updates = {"artifact_refs": (ArtifactRef(
            artifact_id=stable_id("artifact", "foreign-evidence"), content_hash="f" * 64
        ),)}
    elif case == "artifact_hash":
        updates = {"artifact_refs": tuple(ref.model_copy(update={"content_hash": "f" * 64})
                                          for ref in candidate.artifact_refs)}
    else:
        field = "source_claim_revision" if case == "claim_revision" else "source_input_revision"
        updates = {field: getattr(candidate, field) + 1}
    host.state["candidate"] = candidate.model_copy(update=updates)
    assert_not_accepted(host)
    assert not host.bridge.controller.committed_handoffs(host.receipt)


@pytest.mark.parametrize("field", ["changed_files", "artifact_refs", "required_check_ids"])
@pytest.mark.parametrize("invalid", ["empty", "duplicate"])
def test_host_candidate_sets_are_nonempty_and_duplicate_free(evidence_host, field, invalid):
    candidate = evidence_host.state["candidate"]
    value = () if invalid == "empty" else getattr(candidate, field) * 2
    with pytest.raises(ValidationError):
        candidate.model_copy(update={field: value})


@pytest.mark.parametrize("flag", ["verify_ok", "current_ok", "check_ok"])
def test_host_policy_denials_are_not_repaired_by_model_claims(evidence_host, flag):
    host = evidence_host
    run_check(host)
    host.state[flag] = False
    assert_not_accepted(host)
    assert not host.bridge.controller.committed_handoffs(host.receipt)


@pytest.mark.parametrize("callback", ["capture", "verify_snapshot", "authorize_current", "authorize_check"])
@pytest.mark.parametrize("failure", ["exception", "truthy"])
def test_verifier_outages_and_non_boolean_success_fail_closed(evidence_host, callback, failure):
    host = evidence_host
    run_check(host)

    def invalid(*_args):
        if failure == "exception":
            raise RuntimeError("PRIVATE_EVIDENCE_CALLBACK_DETAIL")
        return 1

    replace_policy(host, **{callback: invalid})
    result = assert_not_accepted(host)
    assert not host.bridge.controller.committed_handoffs(host.receipt)
    if result is not None:
        assert "PRIVATE_EVIDENCE_CALLBACK_DETAIL" not in str(result.error_code)


@pytest.mark.parametrize("change", ["disabled", "version"])
def test_existing_intake_cannot_gain_or_replace_evidence_policy(evidence_host, change):
    host = evidence_host
    run_check(host)
    if change == "disabled":
        host.bridge.controller.evidence = None
    else:
        replace_policy(host, config_version="different_evidence_policy_v2")
    assert not host.bridge.ready(host.item.work_item_id)
    assert_not_accepted(host)


@pytest.mark.parametrize("scope", ["member", "thread", "cancel"])
def test_workspace_revocation_after_snapshot_verification_blocks_commit(
    evidence_host, monkeypatch, scope
):
    host = evidence_host
    run_check(host)
    prepare = EvidenceVerifier.prepare
    reached = []

    def revoked(verifier, *args, **kwargs):
        prepared = prepare(verifier, *args, **kwargs)
        reached.append(True)
        if scope == "member":
            host.workspace.set_member_enabled(host.setup.members[0], host.member.user_id, False)
        elif scope == "thread":
            host.workspace.set_thread_member(
                host.setup.members[0], host.setup.thread.thread_id, host.member.user_id, False
            )
        else:
            current = host.workspace.work_item(host.item.work_item_id)
            host.workspace.cancel(host.member, CancelWorkItem(
                work_item_id=host.item.work_item_id,
                expected_revision=current.revision,
                idempotency_key="cancel-evidence-after-prepare",
            ))
        return prepared

    monkeypatch.setattr(EvidenceVerifier, "prepare", revoked)
    assert_not_accepted(host)
    assert reached
    assert not host.bridge.controller.committed_handoffs(host.receipt)


def test_configuration_changed_after_prepare_cannot_commit(evidence_host, monkeypatch):
    host = evidence_host
    run_check(host)
    prepare = EvidenceVerifier.prepare
    reached = []

    def changed(verifier, *args, **kwargs):
        prepared = prepare(verifier, *args, **kwargs)
        reached.append(True)
        replace_policy(host, config_version="changed_after_prepare_v2")
        return prepared

    monkeypatch.setattr(EvidenceVerifier, "prepare", changed)
    assert_not_accepted(host)
    assert reached
    assert not host.bridge.controller.committed_handoffs(host.receipt)


@pytest.mark.parametrize("target", ["child", "root"])
def test_unknown_job_blocks_evidence_completion_even_with_passing_checks(evidence_host, target):
    host = evidence_host
    run_check(host)
    graph = host.bridge.controller.load(host.receipt)
    attempt = graph.attempt if target == "child" else graph.root_attempt
    with host.runtime.transaction() as tx:
        tx.put_attempt(attempt.model_copy(update={
            "active_job_ids": (stable_id("job", "unknown-evidence-job"),)
        }), host.bridge.controller.fence(attempt))
    assert_not_accepted(host)
    assert not host.bridge.controller.committed_handoffs(host.receipt)


@pytest.mark.parametrize("method", ["put_handoff", "append_event", "enqueue"])
def test_result_publication_rolls_back_partial_writes(evidence_host, monkeypatch, method):
    host = evidence_host
    run_check(host)
    host.bridge.start(host.item.work_item_id)
    before = host.bridge.controller.load(host.receipt)
    original = getattr(SQLiteTransaction, method)
    reached = []

    def interrupted(tx, value, *args, **kwargs):
        original(tx, value, *args, **kwargs)
        reached.append(True)
        raise RuntimeError("injected-publication-rollback")

    monkeypatch.setattr(SQLiteTransaction, method, interrupted)
    with pytest.raises(RuntimeError, match="injected-publication-rollback"):
        finish(host)
    assert reached
    after = host.bridge.controller.load(host.receipt)
    assert after.task == before.task
    assert after.attempt == before.attempt
    assert after.session == before.session
    assert after.root_task == before.root_task
    assert not host.bridge.controller.committed_handoffs(host.receipt)
    with sqlite3.connect(host.runtime.path.resolve().as_uri() + "?mode=ro", uri=True) as reader:
        assert reader.execute("SELECT count(*) FROM handoffs").fetchone()[0] == 0
        assert reader.execute(
            "SELECT count(*) FROM turns WHERE attempt_id=? AND turn_index=?",
            (before.attempt.attempt_id, before.attempt.last_durable_turn + 1),
        ).fetchone()[0] == 0


@pytest.mark.parametrize("field", ["candidate_snapshot", "artifact_refs", "trusted_verdict"])
def test_model_cannot_supply_host_evidence_fields(evidence_host, field):
    host = evidence_host
    report = json.loads(host.report)
    report["args"][field] = {"outcome": "accepted"}
    host.report = json.dumps(report)
    run_check(host)
    assert_not_accepted(host)
    assert not host.bridge.controller.committed_handoffs(host.receipt)


def test_captured_candidate_is_strict_not_a_model_dictionary(evidence_host):
    host = evidence_host
    run_check(host)
    replace_policy(host, capture=lambda _binding: host.state["candidate"].model_dump())
    assert_not_accepted(host)
    assert not host.bridge.controller.committed_handoffs(host.receipt)


def test_candidate_contract_is_frozen_and_forbids_unknown_fields(evidence_host):
    candidate = evidence_host.state["candidate"]
    payload = candidate.model_dump(mode="python")
    with pytest.raises(ValidationError):
        CandidateEvidence.model_validate({**payload, "accepted": True})
    with pytest.raises(ValidationError):
        candidate.fixture_id = "evil_model_override"


@pytest.mark.parametrize("claim", ["completed", "partial", "failed"])
def test_observed_failure_remains_rejected_when_model_lists_remaining_issues(
    evidence_host, claim
):
    host = evidence_host
    proposal = json.loads(host.report)
    proposal["args"]["claimed_outcome"] = claim
    proposal["args"]["remaining_issues"] = ["Model admits unfinished work."]
    host.report = json.dumps(proposal)
    transform = host.executor.transform

    def failing(observed):
        observed = transform(observed)
        return observed.model_copy(update={"result": observed.result.model_copy(update={
            "ok": False, "error_code": "synthetic_check_failed", "exit_code": 1,
        })})

    host.executor.transform = failing
    run_check(host)
    assert_not_accepted(host)
    records = host.bridge.controller.committed_stage_records(host.receipt)
    assert len(records) == 1
    assert records[0].verdict == "rejected"
    assert records[0].reason_code == "coding_checks_failed"


def test_exact_result_replay_never_changes_recorded_evidence(evidence_host):
    host = evidence_host
    run_check(host)
    outcome = finish(host)
    controller = host.bridge.controller
    before = controller.committed_handoffs(host.receipt)
    stages = controller.committed_stage_records(host.receipt)
    outbox = host.runtime.list_outbox(host.receipt.run_id)
    controller.commit_worker_turn(host.receipt, outcome)
    assert controller.committed_handoffs(host.receipt) == before
    assert controller.committed_stage_records(host.receipt) == stages
    assert host.runtime.list_outbox(host.receipt.run_id) == outbox
    altered = replace(outcome, decision=outcome.decision.model_copy(update={
        "args": outcome.decision.args.model_copy(update={"summary": "Different replay."})
    }))
    with pytest.raises(ConflictError):
        controller.commit_worker_turn(host.receipt, altered)
    graph = controller.load(host.receipt)
    assert graph.task.state == "succeeded"
    assert graph.root_task.state != "succeeded"
    assert graph.run.state == "active"
    assert host.workspace.work_item(host.item.work_item_id).delivery_state != "done"
