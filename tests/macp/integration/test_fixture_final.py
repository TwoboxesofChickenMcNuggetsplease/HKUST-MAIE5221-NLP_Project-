"""Synthetic root-check orchestration, NOT Docker or delivery acceptance.

The C broker/file handlers and sealed vault are real. Both check outcomes come
from an inert boundary: no candidate Python, host process or Docker daemon is
executed. The public v1 transition test separately verifies storage sequencing.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from macp.contracts.decisions import ReportResultArgs, ReportResultDecision
from macp.contracts.domain import (
    AclEntry,
    ArtifactRef,
    EvidenceRef,
    derive_operation_id,
)
from macp.runtime import fixture_final as final_module
from macp.runtime.coder_proposals import read_handoff, read_patch
from macp.runtime.engine import RuntimeController
from macp.runtime.evidence import CheckOrigin
from macp.runtime.fixture_final import (
    FixtureFinalBlocked,
    FixtureFinalVerifier,
    RootFinalRecord,
)
from macp.runtime.fixture_port import FIXTURE_CHECK_ARGV
from macp.runtime.fixture_vault import (
    CALCULATOR_PATH,
    PUBLIC_TEST_PATH,
    FixtureVault,
    VaultScope,
)
from macp.storage.sqlite_store import (
    InvalidTransitionError,
    SQLiteTransaction,
    StoreError,
    canonical_arguments_hash,
)
from macp.workspace.fixture_host import (
    FIXTURE_CRITERIA,
    FIXTURE_OBJECTIVE,
    _FixtureWorkspaceService,
)
from macp.workspace.service import WorkspaceService
from tests.macp.integration.test_fixture_port import InertSandbox

pytestmark = pytest.mark.usefixtures("week02_no_network")


class _PrepareOnlyService(_FixtureWorkspaceService):
    """The fixture stops after Coder publication so tests invoke root explicitly."""

    _start_workflow = WorkspaceService._start_workflow


def action(service, token, path, payload):
    return service.request(token, "POST", path, json.dumps(payload).encode())["data"]


@pytest.fixture
def final_host(tmp_path):
    sandbox = InertSandbox()
    origin = CheckOrigin(backend="test_double")
    with _PrepareOnlyService(tmp_path / "final.sqlite3", tmp_path / "execution", sandbox, origin) as service:
        token = next(iter(service.setup.tokens.values()))
        message = action(service, token, "/v1/messages", {
            "thread_id": service.setup.thread.thread_id, "body": "Exercise synthetic root orchestration.",
            "idempotency_key": "final-message",
        })
        item = action(service, token, "/v1/items", {
            "source_message_id": message["message_id"], "objective": FIXTURE_OBJECTIVE,
            "acceptance_criteria": list(FIXTURE_CRITERIA), "idempotency_key": "final-item",
        })
        action(service, token, "/v1/claims", {
            "work_item_id": item["work_item_id"], "expected_revision": item["revision"],
            "idempotency_key": "final-claim",
        })
        item = service.request(token, "GET", "/v1/item?work_item_id=" + item["work_item_id"])["data"]
        started = action(service, token, "/v1/start", {
            "work_item_id": item["work_item_id"], "expected_revision": item["revision"],
            "idempotency_key": "final-start",
        })
        assert started["command"]["error_code"] is None
        controller = service.bridge.controller
        command = service.workspace.command_for_item(item["work_item_id"])
        receipt = service.bridge._receipt(command)
        graph = controller.load(receipt)
        assert (graph.task.state, graph.root_task.state, graph.run.state) == ("succeeded", "queued", "active")
        (stage,) = controller.committed_stage_records(receipt)
        verifier = FixtureFinalVerifier._for_test(controller, service.vault, sandbox, check_origin=origin)
        state = {"authorize": True}
        yield SimpleNamespace(
            service=service, controller=controller, vault=service.vault, sandbox=sandbox,
            verifier=verifier, receipt=receipt, stage=stage, graph=graph, token=token,
            item=item, state=state, authorize=lambda _graph, _stage: state["authorize"],
        )


def verify(host):
    return host.verifier.verify(host.receipt, authorize=host.authorize)


def root_operation(host):
    return host.controller.store.get_operation(derive_operation_id(host.graph.root_attempt.attempt_id, 0, 0))


def test_root_compares_six_turn_publication_lineage_to_actual_write_and_diff(final_host):
    host = final_host
    graph, stage, store = host.graph, host.stage, host.controller.store
    write, check, publish, submit, report = (derive_operation_id(graph.attempt.attempt_id, index, 0)
                                              for index in range(1, 6))
    (export,) = host.controller.committed_exports(host.receipt)
    (entry,) = export.artifacts
    source = entry.artifact
    patch, proposal = read_patch(store, graph)
    submission = read_handoff(store, graph)
    with store.transaction() as tx:
        handoff = tx.get_handoff(stage.handoff_id)
    assert graph.attempt.last_durable_turn == 5 and stage.report_operation_id == report
    assert export.identity.operation_id == write
    assert stage.required_check_ids == (check,)
    assert stage.artifact_refs == (ArtifactRef(artifact_id=patch.artifact_id, content_hash=patch.content_hash),)
    assert patch.artifact_id != source.artifact_id and patch.content_hash != source.content_hash
    assert patch.provenance == (EvidenceRef(kind="operation", ref_id=publish),)
    assert patch.evidence_links == (EvidenceRef(kind="artifact", ref_id=source.artifact_id),)
    assert submission.args.target_task_id == graph.root_task.task_id
    assert submission.args.target_agent_id == graph.root_session.agent_id
    assert handoff.summary == submission.args.summary and handoff.proposed_next_action == submission.args.proposed_next_action
    assert store.get_operation(submit).identity.arguments_hash == canonical_arguments_hash(submission)
    assert verify(host).artifact_refs == stage.artifact_refs
    root_files = host.sandbox.calls[-1][0].files
    scope = VaultScope(run_id=graph.run.run_id, task_id=graph.task.task_id,
                       attempt_id=graph.attempt.attempt_id, generation=graph.attempt.generation)
    base_files = host.vault.read_snapshot(scope, export.input_snapshot)
    assert root_files[PUBLIC_TEST_PATH] == base_files[PUBLIC_TEST_PATH]
    assert sha256(root_files[CALCULATOR_PATH]).hexdigest() == source.content_hash
    expected_diff = (
        b"--- a/calculator.py\n+++ b/calculator.py\n@@ -1,2 +1,2 @@\n"
        b" def inclusive_sum(numbers: list[int]) -> int:\n"
        b"-    return sum(numbers[:-1])\n+    return sum(numbers)\n"
    )
    assert proposal.args.text.encode("utf-8") == expected_diff
    assert sha256(expected_diff).hexdigest() == patch.content_hash


def test_root_executes_distinct_fenced_fixed_check_and_does_not_accept_synthetic_results(final_host):
    host = final_host
    checkpoints = []

    def inside(request):
        current = host.controller.load(host.receipt)
        operation = root_operation(host)
        checkpoints.append((current, operation, request))

    host.sandbox.on_run = inside
    result = verify(host)
    assert isinstance(result, RootFinalRecord)
    assert result.verdict == "passed"
    assert result.root_final_validation == "not_accepted"
    assert result.check_origin == CheckOrigin(backend="test_double")
    assert result.delivery_accepted is False and result.isolation_acceptance == "not_established"
    assert result.operation_id not in host.stage.required_check_ids
    assert result.attempt_id == host.graph.root_attempt.attempt_id != host.stage.attempt_id
    assert result.candidate_snapshot == host.stage.candidate_snapshot
    assert result.artifact_refs == host.stage.artifact_refs
    assert len(host.sandbox.calls) == 2  # one Coder check, then a new root check
    current, operation, request = checkpoints[0]
    assert operation.state == "uncertain" and operation.result is None
    assert operation.job_id == result.job_id
    assert current.root_attempt.active_job_ids == (result.job_id,)
    assert request.command == FIXTURE_CHECK_ARGV and request.artifact_paths == ()
    assert set(request.files) == {"calculator.py", "public_tests/test_calculator.py"}
    assert dict(request.files) == dict(host.sandbox.calls[0][0].files)
    assert request.limits.timeout_seconds <= 30 and request.limits.workspace_mb == 16
    with pytest.raises(TypeError):
        request.files["calculator.py"] = b"not mutable"
    graph = host.controller.load(host.receipt)
    assert (graph.run.state, graph.root_task.state, graph.root_attempt.state) == ("active", "queued", "running")
    assert graph.root_attempt.active_job_ids == ()
    assert graph.run.budget == host.graph.run.budget
    assert graph.run.wall_deadline_at == host.graph.run.wall_deadline_at
    assert graph.allocation == host.graph.allocation
    item = next(item for item in host.controller.store.list_outbox(graph.run.run_id)
                if item.kind == "execute" and item.operation_id == result.operation_id)
    assert item.state == "delivered"
    assert item.payload.grant_id == graph.root_grant.grant_id != graph.grant.grant_id
    assert item.payload.fence == host.controller.fence(graph.root_attempt)
    assert host.verifier.records(host.receipt) == (result,)


@pytest.mark.parametrize("exit_code", [0, 1])
def test_completed_synthetic_root_check_is_independent_of_coder_verdict(final_host, exit_code):
    host = final_host
    assert host.stage.verdict == "accepted"
    host.sandbox.outcome = replace(host.sandbox.outcome, ok=exit_code == 0, exit_code=exit_code)
    result = verify(host)
    assert result.verdict == ("passed" if exit_code == 0 else "failed")
    assert result.root_final_validation == "not_accepted"
    assert host.controller.load(host.receipt).run.state == "active"
    assert root_operation(host).result.exit_code == exit_code


@pytest.mark.parametrize("changes", [
    {"ok": False, "exit_code": None, "error_code": "DOCKER_UNAVAILABLE"},
    {"ok": False, "exit_code": None, "error_code": "SANDBOX_TIMEOUT", "timed_out": True},
    {"ok": False, "exit_code": 2},
    {"ok": False, "exit_code": 5},
    {"ok": False, "exit_code": 1, "error_code": "EXEC_INSPECTION_FAILED"},
])
def test_infrastructure_or_non_check_status_is_inconclusive(final_host, changes):
    host = final_host
    host.sandbox.outcome = replace(host.sandbox.outcome, **changes)
    result = verify(host)
    assert result.verdict == "inconclusive" and result.root_final_validation == "not_accepted"
    assert host.controller.load(host.receipt).run.state == "active"
    assert result.delivery_accepted is False


@pytest.mark.parametrize("mode", ["cleanup", "exception", "malformed", "wrong_type", "contradictory"])
def test_unknown_effect_never_fabricates_a_terminal_record_or_resubmits(final_host, mode):
    host = final_host
    if mode == "cleanup":
        host.sandbox.outcome = replace(host.sandbox.outcome, cleanup_ok=False)
    elif mode == "exception":
        def interrupt(_request):
            raise OSError("Synthetic lost runner")
        host.sandbox.on_run = interrupt
    elif mode == "malformed":
        host.sandbox.outcome = replace(host.sandbox.outcome, stdout=b"invalid bytes")
    elif mode == "wrong_type":
        host.sandbox.outcome = SimpleNamespace(ok=True, exit_code=0, cleanup_ok=True)
    else:
        host.sandbox.outcome = replace(host.sandbox.outcome, ok=False)
    assert verify(host) is None
    assert host.verifier.records(host.receipt) == ()
    operation = root_operation(host)
    assert operation.state == "uncertain" and operation.result is None
    graph = host.controller.load(host.receipt)
    assert graph.root_attempt.active_job_ids == (operation.job_id,)
    assert (graph.root_task.state, graph.run.state) == ("running", "active")
    assert verify(host) is None
    restarted = FixtureFinalVerifier._for_test(
        RuntimeController(host.controller.store), FixtureVault(host.vault.root),
        host.sandbox, check_origin=CheckOrigin(backend="test_double"),
    )
    assert restarted.verify(host.receipt, authorize=host.authorize) is None
    assert len(host.sandbox.calls) == 2


def test_terminal_replay_and_read_only_recovery_do_not_touch_executor_or_vault(final_host, monkeypatch):
    host = final_host
    record = verify(host)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("A terminal read attempted execution or snapshot I/O.")

    monkeypatch.setattr(host.sandbox, "run", forbidden)
    monkeypatch.setattr(host.vault, "read_snapshot", forbidden)
    assert verify(host) == record
    restarted = FixtureFinalVerifier._for_test(
        RuntimeController(host.controller.store), host.vault, host.sandbox,
        check_origin=CheckOrigin(backend="test_double"),
    )
    assert restarted.records(host.receipt) == (record,)
    assert restarted.verify(host.receipt, authorize=host.authorize) == record


def test_current_workspace_denial_prevents_new_operation(final_host):
    host = final_host
    host.state["authorize"] = False
    with pytest.raises(FixtureFinalBlocked, match="workspace_authority"):
        verify(host)
    assert root_operation(host) is None
    assert len(host.sandbox.calls) == 1


def test_revocation_after_sandbox_keeps_unknown_operation_and_no_conclusion(final_host):
    host = final_host
    host.sandbox.on_run = lambda _request: host.state.update(authorize=False)
    with pytest.raises(FixtureFinalBlocked, match="authority_denied"):
        verify(host)
    assert root_operation(host).state == "uncertain"
    assert host.verifier.records(host.receipt) == ()
    host.state["authorize"] = True
    assert verify(host) is None and len(host.sandbox.calls) == 2


def test_data_plane_revocation_during_independent_check_prevents_terminal_publication(final_host):
    host = final_host
    graph = host.graph
    scope = VaultScope(run_id=graph.run.run_id, task_id=graph.task.task_id,
                       attempt_id=graph.attempt.attempt_id, generation=graph.attempt.generation)
    host.sandbox.on_run = lambda request: host.vault.revoke_scope(scope)
    with pytest.raises(FixtureFinalBlocked, match="vault_scope_revoked"):
        verify(host)
    assert root_operation(host).state == "uncertain" and root_operation(host).result is None
    assert host.verifier.records(host.receipt) == ()
    assert verify(host) is None and len(host.sandbox.calls) == 2


def test_root_grant_revocation_is_checked_independently_of_workspace_callback(final_host):
    host = final_host
    with host.controller.store.transaction() as tx:
        tx.put_grant(host.graph.root_grant.model_copy(update={
            "revocation_state": "revoked", "revoked_at": datetime.now(UTC),
        }))
    with pytest.raises(FixtureFinalBlocked, match="authority_denied"):
        verify(host)
    assert root_operation(host) is None and len(host.sandbox.calls) == 1


@pytest.mark.parametrize("missing", ["root", "owner"])
def test_current_artifact_acl_is_required_even_when_workspace_callback_allows(final_host, monkeypatch, missing):
    host = final_host
    original = SQLiteTransaction.get_artifact
    denied = host.graph.root_grant.subject_id if missing == "root" else host.graph.run.owner_id

    def without_acl(tx, artifact_id):
        artifact = original(tx, artifact_id)
        return artifact.model_copy(update={"acl": tuple(entry for entry in artifact.acl if entry.principal_id != denied)})

    monkeypatch.setattr(SQLiteTransaction, "get_artifact", without_acl)
    with pytest.raises(FixtureFinalBlocked, match="artifact_acl_denied"):
        verify(host)
    assert root_operation(host) is None and len(host.sandbox.calls) == 1


def test_wrong_snapshot_bytes_are_denied_before_root_intent(final_host, monkeypatch):
    host = final_host
    original = host.vault.read_snapshot

    def tampered(scope, snapshot):
        files = original(scope, snapshot)
        return {**files, "calculator.py": b"tampered candidate"}

    monkeypatch.setattr(host.vault, "read_snapshot", tampered)
    with pytest.raises(FixtureFinalBlocked, match="bytes_denied"):
        verify(host)
    assert root_operation(host) is None and len(host.sandbox.calls) == 1


@pytest.mark.parametrize("mode", ["missing_receipt", "missing_vault", "wrong_receipt"])
def test_patch_proposal_does_not_replace_the_original_source_export(final_host, monkeypatch, mode):
    host = final_host
    (export,) = host.controller.committed_exports(host.receipt)
    if mode == "missing_receipt":
        monkeypatch.setattr(host.controller, "committed_exports", lambda receipt: ())
    elif mode == "missing_vault":
        monkeypatch.setattr(host.vault, "get_export", lambda scope, job_id: None)
    else:
        patch, _ = read_patch(host.controller.store, host.graph)
        entry = export.artifacts[0].model_copy(update={"artifact": patch})
        forged = export.model_copy(update={"artifacts": (entry,)})
        monkeypatch.setattr(host.controller, "committed_exports", lambda receipt: (forged,))
    with pytest.raises(FixtureFinalBlocked, match="export_(unavailable|mismatch)"):
        verify(host)
    assert root_operation(host) is None and len(host.sandbox.calls) == 1


@pytest.mark.parametrize("kind", ["patch", "source"])
def test_current_exact_acl_is_required_for_both_published_artifacts(final_host, monkeypatch, kind):
    host = final_host
    (export,) = host.controller.committed_exports(host.receipt)
    key = (host.stage.artifact_refs[0].artifact_id if kind == "patch"
           else export.artifacts[0].artifact.artifact_id)
    original = SQLiteTransaction.get_artifact

    def unexpected_recipient(tx, identity):
        art = original(tx, identity)
        if identity == key:
            outside = AclEntry(principal_id=host.controller.host_id, rights=("read",))
            return art.model_copy(update={"acl": (*art.acl, outside)})
        return art

    monkeypatch.setattr(SQLiteTransaction, "get_artifact", unexpected_recipient)
    with pytest.raises(FixtureFinalBlocked, match="artifact_acl_denied"):
        verify(host)
    assert root_operation(host) is None and len(host.sandbox.calls) == 1


@pytest.mark.parametrize("mode", ["missing", "worker_target", "source_as_patch", "different_check", "narrative"])
def test_root_requires_distinct_submission_with_exact_target_and_references(final_host, monkeypatch, mode):
    host = final_host
    submission = read_handoff(host.controller.store, host.graph)
    (export,) = host.controller.committed_exports(host.receipt)
    changed = {
        "worker_target": {"target_task_id": host.graph.task.task_id},
        "source_as_patch": {"artifact_ids": (export.artifacts[0].artifact.artifact_id,)},
        "different_check": {"check_operation_ids": (export.identity.operation_id,)},
        "narrative": {"summary": "Unrelated handoff narrative."},
    }
    altered = (None if mode == "missing" else
               submission.model_copy(update={"args": submission.args.model_copy(update=changed[mode])}))
    monkeypatch.setattr(final_module, "read_handoff", lambda *args, **kwargs: altered)
    with pytest.raises(FixtureFinalBlocked, match="handoff_mismatch"):
        verify(host)
    assert root_operation(host) is None and len(host.sandbox.calls) == 1


def test_root_binds_terminal_report_hash_to_patch_not_exported_source(final_host, monkeypatch):
    host = final_host
    (export,) = host.controller.committed_exports(host.receipt)
    wrong_report = ReportResultDecision(kind="report_result", args=ReportResultArgs(
        artifact_ids=(export.artifacts[0].artifact.artifact_id,),
        check_operation_ids=host.stage.required_check_ids, summary=host.verifier._report_summary,
        claimed_outcome="completed", remaining_issues=(),
    ))
    original = SQLiteTransaction.get_operation

    def wrong_hash(tx, identity):
        op = original(tx, identity)
        if identity == host.stage.report_operation_id:
            return op.model_copy(update={"identity": op.identity.model_copy(
                update={"arguments_hash": canonical_arguments_hash(wrong_report)}
            )})
        return op

    monkeypatch.setattr(SQLiteTransaction, "get_operation", wrong_hash)
    with pytest.raises(FixtureFinalBlocked, match="report_mismatch"):
        verify(host)
    assert root_operation(host) is None and len(host.sandbox.calls) == 1


def test_root_reregisters_neither_diff_nor_its_hash_to_make_proposal_match(final_host, monkeypatch):
    host = final_host
    monkeypatch.setattr(final_module, "patch_bytes", lambda base, files: b"not the published patch")
    with pytest.raises(FixtureFinalBlocked, match="patch_bytes_denied"):
        verify(host)
    assert root_operation(host) is None and len(host.sandbox.calls) == 1


def test_root_lease_cannot_be_stolen_by_a_restarted_host(final_host):
    host = final_host
    other = FixtureFinalVerifier._for_test(
        RuntimeController(host.controller.store, tools=host.controller.tools), host.vault, host.sandbox,
        check_origin=CheckOrigin(backend="test_double"),
    )
    with pytest.raises(FixtureFinalBlocked, match="authority_denied"):
        other.verify(host.receipt, authorize=host.authorize)
    assert root_operation(host) is None and len(host.sandbox.calls) == 1


def test_deadline_is_not_reset_by_independent_root_verification(final_host, monkeypatch):
    host = final_host

    class ExpiredClock:
        @staticmethod
        def now(_zone):
            return host.graph.run.wall_deadline_at + timedelta(seconds=1)

    monkeypatch.setattr(final_module, "datetime", ExpiredClock)
    with pytest.raises(FixtureFinalBlocked, match="authority_denied"):
        verify(host)
    assert root_operation(host) is None and len(host.sandbox.calls) == 1


@pytest.mark.parametrize("mode", ["wrong_version", "call_tool_disabled"])
def test_root_uses_existing_run_policy_and_cannot_enable_a_disabled_command(final_host, monkeypatch, mode):
    host = final_host
    original = final_module.load_operation_policy

    def changed(path):
        policy = original(path)
        return policy.model_copy(update=(
            {"version": "unrelated_policy_v1"} if mode == "wrong_version"
            else {"enabled_operations": ("ask_human",)}
        ))

    monkeypatch.setattr(final_module, "load_operation_policy", changed)
    with pytest.raises(FixtureFinalBlocked, match="run_policy_denied"):
        verify(host)
    assert root_operation(host) is None and len(host.sandbox.calls) == 1


def test_root_context_only_narrows_the_existing_policy_version(final_host, monkeypatch):
    host = final_host
    original = final_module.OperationPolicy
    captured = []

    def capture(**fields):
        captured.append(fields)
        return original(**fields)

    monkeypatch.setattr(final_module, "OperationPolicy", capture)
    assert verify(host).verdict == "passed"
    assert captured == [{"version": host.graph.run.policy_version, "enabled_operations": ("call_tool",)}]


def test_policy_drift_during_job_cannot_authorize_a_final_result(final_host, monkeypatch):
    host = final_host
    original = final_module.load_operation_policy

    def drift(_request):
        monkeypatch.setattr(final_module, "load_operation_policy", lambda path: original(path).model_copy(
            update={"enabled_operations": ("call_tool",)}
        ))

    host.sandbox.on_run = drift
    with pytest.raises(FixtureFinalBlocked, match="run_policy_changed"):
        verify(host)
    assert root_operation(host).state == "uncertain"
    assert host.verifier.records(host.receipt) == ()


def test_runtime_tool_configuration_drift_cannot_expand_root_authority(final_host):
    host = final_host
    host.controller.tools = replace(host.controller.tools, config_version="changed_after_admission")
    with pytest.raises(FixtureFinalBlocked, match="authority_denied"):
        verify(host)
    assert root_operation(host) is None and len(host.sandbox.calls) == 1


def test_public_test_hash_is_independently_pinned_for_root(final_host, monkeypatch):
    host = final_host
    original = host.vault.read_snapshot

    def changed(scope, snapshot):
        return {**original(scope, snapshot), "public_tests/test_calculator.py": b"assert True\n"}

    monkeypatch.setattr(host.vault, "read_snapshot", changed)
    with pytest.raises(FixtureFinalBlocked, match="bytes_denied"):
        verify(host)
    assert root_operation(host) is None and len(host.sandbox.calls) == 1


def test_final_commit_failure_rolls_back_result_and_never_reruns(final_host, monkeypatch):
    host = final_host
    original = SQLiteTransaction.put_message

    def fail_final(tx, message):
        if '"schema_version":"root-final/1"' in message.body:
            raise StoreError("Synthetic final-commit failure")
        return original(tx, message)

    monkeypatch.setattr(SQLiteTransaction, "put_message", fail_final)
    with pytest.raises(FixtureFinalBlocked, match="publication_unavailable"):
        verify(host)
    assert root_operation(host).state == "uncertain"
    assert root_operation(host).result is None
    assert host.verifier.records(host.receipt) == ()
    assert verify(host) is None and len(host.sandbox.calls) == 2


def test_stale_claim_cannot_publish_final_conclusion(final_host, monkeypatch):
    host = final_host

    def expired_claim(_tx, _claim, _now):
        raise StoreError("Synthetic expired delivery claim")

    monkeypatch.setattr(SQLiteTransaction, "mark_delivered", expired_claim)
    with pytest.raises(FixtureFinalBlocked, match="publication_unavailable"):
        verify(host)
    assert root_operation(host).state == "uncertain"
    assert host.verifier.records(host.receipt) == ()
    assert verify(host) is None and len(host.sandbox.calls) == 2


def test_claim_expiring_inside_final_transaction_rolls_back_all_conclusions(final_host, monkeypatch):
    host = final_host
    original = SQLiteTransaction.put_message

    def cross_claim_expiry(tx, message):
        result = original(tx, message)
        if '"schema_version":"root-final/1"' in message.body:
            claim = next(item for item in host.controller.store.list_outbox(host.receipt.run_id)
                         if item.kind == "execute" and item.operation_id == root_operation(host).identity.operation_id)

            class ExpiredClaimClock:
                @staticmethod
                def now(_zone):
                    return claim.claim_expires_at + timedelta(seconds=1)

            monkeypatch.setattr(final_module, "datetime", ExpiredClaimClock)
        return result

    monkeypatch.setattr(SQLiteTransaction, "put_message", cross_claim_expiry)
    with pytest.raises(FixtureFinalBlocked, match="publication_unavailable"):
        verify(host)
    assert root_operation(host).state == "uncertain"
    assert root_operation(host).result is None
    assert host.verifier.records(host.receipt) == ()
    graph = host.controller.load(host.receipt)
    assert (graph.root_task.state, graph.run.state) == ("running", "active")
    assert graph.root_attempt.active_job_ids == (root_operation(host).job_id,)
    assert verify(host) is None and len(host.sandbox.calls) == 2


def test_test_constructor_cannot_be_relabeled_as_real_docker(final_host):
    host = final_host
    with pytest.raises(ValueError, match="synthetic evidence"):
        FixtureFinalVerifier._for_test(
            host.controller, host.vault, host.sandbox,
            check_origin=CheckOrigin(backend="docker", image_id="sha256:" + "a" * 64),
        )
    record = verify(host)
    with pytest.raises(ValidationError, match="cannot accept"):
        RootFinalRecord.model_validate({**record.model_dump(), "root_final_validation": "accepted"})


@pytest.mark.parametrize("field", ["candidate_snapshot", "source_input_revision", "handoff_id"])
def test_record_reader_ignores_mismatching_terminal_envelopes(final_host, monkeypatch, field):
    host = final_host
    record = verify(host)
    original = host.controller.store.list_outbox

    def altered(run_id):
        result = []
        for item in original(run_id):
            if item.kind == "deliver_message" and '"schema_version":"root-final/1"' in item.payload.body:
                data = record.model_dump(mode="json")
                if field == "candidate_snapshot":
                    data[field]["content_hash"] = "0" * 64
                elif field == "source_input_revision":
                    data[field] += 1
                else:
                    data[field] = "handoff_" + "a" * 12 + "4" + "a" * 3 + "8" + "a" * 15
                item = item.model_copy(update={"payload": item.payload.model_copy(update={"body": json.dumps(data)})})
            result.append(item)
        return tuple(result)

    monkeypatch.setattr(host.controller.store, "list_outbox", altered)
    assert host.verifier.records(host.receipt) == ()
    assert len(host.sandbox.calls) == 2


def test_public_v1_terminal_transition_sequence_is_supported_without_contract_changes(final_host):
    """Storage-only synthetic proof, not a verifier result or Docker acceptance."""
    host = final_host
    graph = host.controller.load(host.receipt)
    fence = host.controller.fence(graph.root_attempt)
    with pytest.raises(InvalidTransitionError), host.controller.store.transaction() as tx:
        tx.put_task(graph.root_task.model_copy(update={"state": "succeeded", "revision": graph.root_task.revision + 1}), graph.root_task.revision, fence)
    with host.controller.store.transaction() as tx:
        running = graph.root_task.model_copy(update={"state": "running", "revision": graph.root_task.revision + 1})
        tx.put_task(running, graph.root_task.revision, fence)
        validating = running.model_copy(update={"state": "validating", "revision": running.revision + 1})
        tx.put_task(validating, running.revision, fence)
        tx.put_attempt(graph.root_attempt.model_copy(update={"state": "ended", "exit_reason": "completed"}), fence)
        tx.put_task(validating.model_copy(update={"state": "succeeded", "revision": validating.revision + 1}), validating.revision, fence)
        tx.put_session(graph.root_session.model_copy(update={"state": "ended"}))
        tx.put_run(graph.run.model_copy(update={"state": "succeeded"}))
    assert host.controller.load(host.receipt).run.state == "succeeded"
    assert host.verifier.records(host.receipt) == ()
    assert len(host.sandbox.calls) == 1
