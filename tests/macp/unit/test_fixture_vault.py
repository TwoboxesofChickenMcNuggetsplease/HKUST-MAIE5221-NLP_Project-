"""Private fixture storage and crash-safe claims, with no process execution."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest

import macp.runtime.fixture_vault as vault_module
from macp.contracts.domain import (
    AclEntry,
    Artifact,
    EvidenceRef,
    Grant,
    ModelProposal,
    ScopeRequest,
    derive_operation_id,
)
from macp.contracts.handoff import OperationObservation
from macp.contracts.ports import (
    ExecutionFence,
    ExecutionRequest,
    JobObservation,
    OperationIdentity,
)
from macp.runtime.fixture_vault import (
    CALCULATOR_PATH,
    INITIAL_SHA256,
    MAX_FILE_BYTES,
    PUBLIC_TEST_PATH,
    PUBLIC_TEST_SHA256,
    FixtureVault,
    VaultConflict,
    VaultError,
    VaultIntegrityError,
    VaultPlan,
    VaultScope,
)
from macp.runtime.publication import ExportedArtifact, ExportEvidence

MANIFEST = Path(__file__).resolve().parents[2] / "data/repair_fixtures/manifest.json"
REPAIR = b"def inclusive_sum(numbers: list[int]) -> int:\n    return sum(numbers)\n"


def ident(prefix, number=1):
    return f"{prefix}_{UUID(int=number, version=4).hex}"


def digest(content):
    return hashlib.sha256(content).hexdigest()


class FixtureArgs(ModelProposal):
    path: str = CALCULATOR_PATH
    text: str = "candidate"


def make_scope(number=1):
    return VaultScope(
        run_id=ident("run", number), task_id=ident("task", number),
        attempt_id=ident("attempt", number), generation=1,
    )


def make_request(vault, *, scope=None, turn=0, tool="fs.write", snapshot=None, prepare=True, **updates):
    scope = scope or make_scope()
    base = vault.ensure_base(scope)
    arguments = FixtureArgs()
    arguments_hash = digest(json.dumps(
        {"tool_name": tool, "arguments": arguments.model_dump(mode="json")},
        sort_keys=True, separators=(",", ":"),
    ).encode("ascii"))
    grant = Grant(
        grant_id=ident("grant"), issuer_id=ident("host"), subject_id=ident("agent", 2),
        project_id=ident("project"), run_id=scope.run_id,
        tool_capabilities=("fs.read", "fs.write", "python.exec"),
        delegable_subset=ScopeRequest(), expires_at=datetime(2030, 1, 1, tzinfo=UTC), policy_version="fixture_test_v1",
    )
    plan = VaultPlan(
        project_id=grant.project_id, owner_id=ident("user"), root_agent_id=ident("agent"),
        worker_agent_id=ident("agent", 2), grant=grant,
        source_claim_revision=1, source_input_revision=1,
    )
    request = ExecutionRequest(
        identity=OperationIdentity(
            operation_id=derive_operation_id(scope.attempt_id, turn, 0), attempt_id=scope.attempt_id,
            turn_index=turn, command_index=0, arguments_hash=arguments_hash,
        ),
        fence=ExecutionFence(task_id=scope.task_id, attempt_id=scope.attempt_id, generation=scope.generation),
        run_id=scope.run_id, session_id=ident("session"), grant_id=grant.grant_id,
        tool_name=tool, arguments=arguments, snapshot=snapshot or base,
        deadline_at=datetime(2029, 1, 1, tzinfo=UTC), timeout_seconds=30,
        max_output_bytes=4000, max_workspace_bytes=1024 * 1024,
    ).model_copy(update=updates)
    if prepare:
        vault.prepare_request(request, plan)
    return request, plan


def observed(job, *, ok=True, artifacts=(), stdout="", **updates):
    result = OperationObservation(
        operation_id=job.identity.operation_id, ok=ok,
        error_code=None if ok else "CANCELLED", stdout=stdout, stderr="",
        exit_code=0 if ok else 1, timed_out=False, duration_ms=10,
        artifact_ids=artifacts, safe_summary="Captured fixture result.",
    ).model_copy(update=updates)
    return JobObservation(
        job_id=job.job_id, operation_id=job.identity.operation_id, fence=job.fence,
        state="ended", termination_confirmed=True, observed_at=datetime.now(UTC), result=result,
    )


def export_for(job, candidate):
    artifact = Artifact(
        artifact_id=candidate.artifact_id, content_hash=candidate.content_hash,
        owner_id=job.plan.owner_id, project_id=job.plan.project_id, run_id=job.run_id,
        media_type="text/plain", base_revision=job.snapshot,
        creation_attempt_id=job.scope.attempt_id, generation=job.scope.generation,
        provenance=(EvidenceRef(kind="operation", ref_id=job.identity.operation_id),),
        acl=(AclEntry(principal_id=job.plan.root_agent_id, rights=("read",)),),
    )
    return ExportEvidence(
        identity=job.identity, fence=job.fence, job_id=job.job_id, run_id=job.run_id,
        session_id=job.session_id, grant_id=job.grant_id, input_snapshot=job.snapshot,
        output_snapshot=candidate.snapshot, artifacts=(ExportedArtifact(artifact=artifact, size_bytes=candidate.size_bytes),),
        workspace_bytes=candidate.workspace_bytes,
        source_claim_revision=job.plan.source_claim_revision, source_input_revision=job.plan.source_input_revision,
    )


@pytest.fixture
def vault(tmp_path):
    return FixtureVault(tmp_path / "host-only")


def db(vault):
    return sqlite3.connect(vault.root / "fixture-vault.sqlite3")


def fixture_copy(tmp_path):
    root = tmp_path / "fixtures"
    (root / "inclusive-sum/initial").mkdir(parents=True)
    (root / "inclusive-sum/public_tests").mkdir()
    # Deliberately do not copy the solutions listed by the manifest.
    (root / "manifest.json").write_bytes(MANIFEST.read_bytes())
    for relative in ("initial/calculator.py", PUBLIC_TEST_PATH):
        (root / "inclusive-sum" / relative).write_bytes((MANIFEST.parent / "inclusive-sum" / relative).read_bytes())
    return root / "manifest.json"


def test_only_pinned_public_files_and_no_source_write(vault):
    scope = make_scope()
    source = (MANIFEST.parent / "inclusive-sum/initial/calculator.py").read_bytes()
    base = vault.ensure_base(scope)
    files = vault.read_snapshot(scope, base)
    assert set(files) == {CALCULATOR_PATH, PUBLIC_TEST_PATH}
    assert digest(files[CALCULATOR_PATH]) == INITIAL_SHA256
    assert digest(files[PUBLIC_TEST_PATH]) == PUBLIC_TEST_SHA256
    files[CALCULATOR_PATH] = b"untrusted mutation"
    assert vault.read_file(scope, base, CALCULATOR_PATH) == source
    assert (MANIFEST.parent / "inclusive-sum/initial/calculator.py").read_bytes() == source


@pytest.mark.parametrize("path", ["../calculator.py", "solutions/correct/calculator.py", "heldout.py", "C:/secret", "public_tests\\test_calculator.py", ""])
def test_read_path_is_fixed(vault, path):
    scope = make_scope()
    base = vault.ensure_base(scope)
    with pytest.raises(VaultError, match="path_not_allowed"):
        vault.read_file(scope, base, path)


def test_base_is_durable_content_addressed_but_scope_specific(vault):
    scope = make_scope()
    base = vault.ensure_base(scope)
    reopened = FixtureVault(vault.root)
    assert reopened.ensure_base(scope) == base
    other = reopened.ensure_base(make_scope(2))
    assert other.content_hash == base.content_hash
    assert other.snapshot_id != base.snapshot_id
    with pytest.raises(VaultError, match="scope_or_missing"):
        reopened.read_snapshot(make_scope(2), base)
    with pytest.raises(VaultIntegrityError):
        reopened.read_snapshot(scope, base.model_copy(update={"revision": "forged_v1"}))


def test_same_attempt_cannot_be_rebound_to_another_run(vault):
    scope = make_scope()
    vault.ensure_base(scope)
    with pytest.raises(VaultIntegrityError, match="scope_mismatch"):
        vault.ensure_base(scope.model_copy(update={"run_id": ident("run", 9)}))


def test_loading_does_not_read_solution_files(tmp_path):
    manifest = fixture_copy(tmp_path)
    vault = FixtureVault(tmp_path / "vault", manifest_path=manifest)
    assert len(vault.read_snapshot(make_scope(), vault.ensure_base(make_scope()))) == 2


def test_fixture_source_tree_cannot_be_used_as_vault(tmp_path):
    manifest = fixture_copy(tmp_path)
    with pytest.raises(VaultError, match="private_directory"):
        FixtureVault(manifest.parent / "inclusive-sum", manifest_path=manifest)
    assert not (manifest.parent / "inclusive-sum/fixture-vault.sqlite3").exists()


@pytest.mark.parametrize("target", ["initial", "test", "manifest"])
def test_fixture_hashes_are_static_not_manifest_controlled(tmp_path, target):
    manifest = fixture_copy(tmp_path)
    if target == "manifest":
        payload = json.loads(manifest.read_text())
        payload["fixtures"][0]["sha256"]["initial/calculator.py"] = "a" * 64
        manifest.write_text(json.dumps(payload))
    else:
        path = "initial/calculator.py" if target == "initial" else PUBLIC_TEST_PATH
        (manifest.parent / "inclusive-sum" / path).write_bytes(b"tampered")
    with pytest.raises(VaultIntegrityError, match="fixture"):
        FixtureVault(tmp_path / "vault", manifest_path=manifest)
    assert not (tmp_path / "vault").exists()


def test_prepare_checks_owner_agent_binding_and_replays_exactly(vault):
    request, plan = make_request(vault)
    vault.prepare_request(request, plan)
    assert VaultScope.from_request(request) == make_scope()
    with pytest.raises(VaultError, match="plan_scope"):
        vault.prepare_request(request, plan.model_copy(update={"worker_agent_id": None}))
    with pytest.raises(VaultConflict):
        vault.prepare_request(request, plan.model_copy(update={"owner_id": ident("user", 3)}))
    changed = request.model_copy(update={"timeout_seconds": 29})
    with pytest.raises(VaultConflict):
        vault.prepare_request(changed, plan)
    with pytest.raises(VaultConflict):
        vault.claim_job(changed)


def test_session_subject_is_supported(vault):
    request, plan = make_request(vault, prepare=False)
    plan = plan.model_copy(update={
        "worker_agent_id": None,
        "grant": plan.grant.model_copy(update={"subject_id": request.session_id}),
    })
    vault.prepare_request(request, plan)
    assert vault.claim_job(request)[1] is True


def test_claim_requires_preparation_and_seal_requires_claim(vault):
    request, plan = make_request(vault, prepare=False)
    with pytest.raises(VaultError, match="not_prepared"):
        vault.claim_job(request)
    vault.prepare_request(request, plan)
    with pytest.raises(VaultError, match="not_claimed"):
        vault.seal_candidate(make_scope(), request.identity.operation_id, REPAIR)


def test_claim_before_effect_survives_restart_and_does_not_retry(vault):
    request, _ = make_request(vault)
    first, claimed = vault.claim_job(request)
    assert claimed is True
    assert first.state == "uncertain" and first.observation.state == "unknown"
    assert first.observation.termination_confirmed is False
    reopened = FixtureVault(vault.root)
    replay, claimed = reopened.claim_job(request)
    assert claimed is False and replay == first
    assert reopened.lookup_request(request) == first


def test_concurrent_claim_has_exactly_one_effect_owner(vault):
    request, _ = make_request(vault)
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(lambda _: vault.claim_job(request), range(16)))
    assert sum(claimed for _, claimed in claims) == 1
    assert len({job.job_id for job, _ in claims}) == 1


def test_sealed_candidate_is_immutable_and_not_current_before_commit(vault):
    request, _ = make_request(vault)
    job, _ = vault.claim_job(request)
    candidate = vault.seal_candidate(job.scope, job.identity.operation_id, REPAIR)
    assert vault.seal_candidate(job.scope, job.identity.operation_id, REPAIR) == candidate
    assert vault.current_snapshot(job.scope) == request.snapshot
    assert vault.read_file(job.scope, candidate.snapshot, CALCULATOR_PATH) == REPAIR
    with pytest.raises(VaultConflict):
        vault.seal_candidate(job.scope, job.identity.operation_id, b"different")
    assert vault.get_export(job.scope, job.job_id) is None


def test_artifact_ids_are_operation_and_scope_bound(vault):
    candidates = []
    for scope, turn in ((make_scope(), 0), (make_scope(), 1), (make_scope(2), 0)):
        request, _ = make_request(vault, scope=scope, turn=turn)
        job, _ = vault.claim_job(request)
        candidates.append(vault.seal_candidate(scope, job.identity.operation_id, REPAIR))
    assert len({item.artifact_id for item in candidates}) == 3
    assert candidates[0].snapshot == candidates[1].snapshot
    assert candidates[0].snapshot != candidates[2].snapshot


@pytest.mark.parametrize("content", [b"", b"a" * (MAX_FILE_BYTES + 1), "not bytes"])
def test_candidate_size_and_type_refused_without_partial_snapshot(vault, content):
    request, _ = make_request(vault)
    job, _ = vault.claim_job(request)
    with pytest.raises(VaultError, match="size_or_type"):
        vault.seal_candidate(job.scope, job.identity.operation_id, content)
    with db(vault) as connection:
        assert connection.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM candidates").fetchone()[0] == 0


def test_workspace_limit_rolls_back_snapshot_insertion(vault):
    request, _ = make_request(vault, max_workspace_bytes=1024)
    job, _ = vault.claim_job(request)
    with pytest.raises(VaultError, match="workspace_limit"):
        vault.seal_candidate(job.scope, job.identity.operation_id, b"x" * 1024)
    with db(vault) as connection:
        assert connection.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 1


def test_job_and_export_commit_atomically_and_terminal_is_immutable(vault):
    request, _ = make_request(vault)
    job, _ = vault.claim_job(request)
    candidate = vault.seal_candidate(job.scope, job.identity.operation_id, REPAIR)
    evidence = export_for(job, candidate)
    observation = observed(job, artifacts=(candidate.artifact_id,))
    committed = vault.commit_job(request, observation, cleanup_ok=True, export=evidence)
    assert committed.state == "terminal"
    assert vault.current_snapshot(job.scope) == candidate.snapshot
    assert FixtureVault(vault.root).get_export(job.scope, job.job_id) == evidence
    assert vault.claim_job(request) == (committed, False)
    assert vault.commit_job(request, observation, cleanup_ok=True, export=evidence) == committed
    with pytest.raises(VaultConflict):
        vault.commit_job(request, observation.model_copy(update={"observed_at": observation.observed_at + timedelta(seconds=1)}), cleanup_ok=True, export=evidence)


def test_failed_commit_rolls_back_outcome_and_export(vault, monkeypatch):
    request, _ = make_request(vault)
    job, _ = vault.claim_job(request)
    candidate = vault.seal_candidate(job.scope, job.identity.operation_id, REPAIR)
    evidence = export_for(job, candidate)
    save = vault._save_job

    def abort(connection, updated, **kwargs):
        save(connection, updated, **kwargs)
        raise RuntimeError("injected failure before commit")

    monkeypatch.setattr(vault, "_save_job", abort)
    with pytest.raises(RuntimeError, match="injected"):
        vault.commit_job(request, observed(job, artifacts=(candidate.artifact_id,)), cleanup_ok=True, export=evidence)
    reopened = FixtureVault(vault.root)
    assert reopened.get_job(job.scope, job.job_id) == job
    assert reopened.get_export(job.scope, job.job_id) is None
    assert reopened.current_snapshot(job.scope) == request.snapshot


@pytest.mark.parametrize("column", ["calculator", "public_test", "content_hash"])
def test_corrupted_snapshot_is_not_read_or_exported(vault, column):
    request, _ = make_request(vault)
    job, _ = vault.claim_job(request)
    candidate = vault.seal_candidate(job.scope, job.identity.operation_id, REPAIR)
    evidence = export_for(job, candidate)
    vault.commit_job(request, observed(job, artifacts=(candidate.artifact_id,)), cleanup_ok=True, export=evidence)
    with db(vault) as connection:
        connection.execute(f"UPDATE snapshots SET {column}=? WHERE snapshot_id=?", ("0" * 64 if column == "content_hash" else b"corrupt", candidate.snapshot.snapshot_id))
    with pytest.raises(VaultIntegrityError):
        vault.read_snapshot(job.scope, candidate.snapshot)
    with pytest.raises(VaultIntegrityError):
        vault.get_export(job.scope, job.job_id)


@pytest.mark.parametrize("table,column", [("requests", "payload"), ("requests", "plan"), ("jobs", "payload"), ("candidates", "payload")])
def test_corrupted_metadata_is_refused(vault, table, column):
    request, _ = make_request(vault)
    job, _ = vault.claim_job(request)
    candidate = vault.seal_candidate(job.scope, job.identity.operation_id, REPAIR)
    if table == "candidates":
        vault.commit_job(request, observed(job, artifacts=(candidate.artifact_id,)), cleanup_ok=True, export=export_for(job, candidate))
    with db(vault) as connection:
        connection.execute(f"UPDATE {table} SET {column}=?", ("{}",))
    with pytest.raises(VaultIntegrityError):
        vault.get_job(job.scope, job.job_id)


def test_scope_checks_apply_to_job_and_candidate_queries(vault):
    request, _ = make_request(vault)
    job, _ = vault.claim_job(request)
    other = make_scope(2)
    vault.ensure_base(other)
    with pytest.raises(VaultError, match="scope_mismatch"):
        vault.get_job(other, job.job_id)
    with pytest.raises(VaultError, match="origin"):
        vault.seal_candidate(other, job.identity.operation_id, REPAIR)
    assert vault.find_job(job.job_id) == job


def test_cancel_is_durable_intent_not_fake_termination(vault):
    request, _ = make_request(vault)
    job, _ = vault.claim_job(request)
    cancelled = vault.request_cancel(job.job_id)
    assert cancelled.cancel_requested and cancelled.state == "uncertain"
    assert not cancelled.observation.termination_confirmed
    reopened = FixtureVault(vault.root)
    assert reopened.claim_job(request) == (cancelled, False)
    with pytest.raises(VaultError, match="cleanup_or_authority"):
        reopened.commit_job(request, observed(job), cleanup_ok=True)
    failed = reopened.commit_job(request, observed(job, ok=False), cleanup_ok=True)
    assert failed.state == "terminal" and failed.observation.result.ok is False
    assert reopened.request_cancel(job.job_id) == failed


def test_scope_revocation_denies_new_work_but_preserves_old_terminal(vault):
    first_request, _ = make_request(vault, tool="fs.read")
    first, _ = vault.claim_job(first_request)
    terminal = vault.commit_job(first_request, observed(first), cleanup_ok=True)
    pending_request, plan = make_request(vault, turn=1)
    pending, _ = vault.claim_job(pending_request)
    unclaimed_request, _ = make_request(vault, turn=2)
    vault.revoke_scope(first.scope)
    reopened = FixtureVault(vault.root)
    assert reopened.scope_revoked(first.scope) is True
    assert reopened.get_job(first.scope, first.job_id) == terminal
    assert reopened.get_job(pending.scope, pending.job_id).cancel_requested is True
    assert reopened.claim_job(pending_request)[1] is False
    with pytest.raises(VaultError, match="scope_revoked"):
        reopened.claim_job(unclaimed_request)
    with pytest.raises(VaultError, match="scope_revoked"):
        reopened.prepare_request(pending_request, plan)
    with pytest.raises(VaultError, match="scope_revoked"):
        reopened.seal_candidate(pending.scope, pending.identity.operation_id, REPAIR)
    reopened.commit_job(pending_request, observed(pending, ok=False), cleanup_ok=True)


def test_scope_revocation_before_first_snapshot_persists_denial(vault):
    scope = make_scope()
    vault.revoke_scope(scope)
    reopened = FixtureVault(vault.root)
    assert reopened.scope_revoked(scope) is True
    with pytest.raises(VaultError, match="scope_revoked"):
        reopened.ensure_base(scope)
    with db(vault) as connection:
        assert connection.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0


def test_unknown_cleanup_is_not_success_or_permission_to_retry(vault):
    request, _ = make_request(vault)
    job, _ = vault.claim_job(request)
    unknown = vault.commit_job(request, job.observation, cleanup_ok=False)
    assert unknown.state == "uncertain" and unknown.cleanup_ok is False
    assert vault.claim_job(request) == (unknown, False)
    with pytest.raises(VaultError, match="cleanup_or_authority"):
        vault.commit_job(request, observed(job), cleanup_ok=None)


def test_only_an_observed_python_exit_can_be_a_check(vault):
    request, _ = make_request(vault, tool="python.exec")
    job, _ = vault.claim_job(request)
    with pytest.raises((VaultError, ValueError)):
        vault.commit_job(request, job.observation, cleanup_ok=False, check_executed=True)
    with pytest.raises(VaultError, match="observed_exit"):
        vault.commit_job(request, observed(job, ok=False, timed_out=True), cleanup_ok=True, check_executed=True)
    finished = vault.commit_job(request, observed(job, ok=False), cleanup_ok=True, check_executed=True)
    assert finished.check_executed is True
    second, _ = make_request(vault, turn=1, tool="fs.read")
    second_job, _ = vault.claim_job(second)
    with pytest.raises(VaultError, match="observed_exit"):
        vault.commit_job(second, observed(second_job), cleanup_ok=True, check_executed=True)


def test_output_and_metadata_limits(vault):
    request, _ = make_request(vault, max_output_bytes=8)
    job, _ = vault.claim_job(request)
    with pytest.raises(VaultError, match="output_limit"):
        vault.commit_job(request, observed(job, stdout="long output"), cleanup_ok=True)
    request, plan = make_request(vault, turn=1, prepare=False)
    args = request.arguments.model_copy(update={"text": "a" * (128 * 1024)})
    arguments_hash = digest(json.dumps(
        {"tool_name": request.tool_name, "arguments": args.model_dump(mode="json")},
        sort_keys=True, separators=(",", ":"),
    ).encode())
    request = request.model_copy(update={"arguments": args, "identity": request.identity.model_copy(update={"arguments_hash": arguments_hash})})
    with pytest.raises(VaultError, match="metadata_limit"):
        vault.prepare_request(request, plan)


def test_input_snapshot_must_fit_request_workspace_budget(vault):
    with pytest.raises(VaultError, match="workspace_limit"):
        make_request(vault, max_workspace_bytes=1)
    with db(vault) as connection:
        assert connection.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0


def test_request_count_limit_keeps_existing_replay_available(vault, monkeypatch):
    monkeypatch.setattr(vault_module, "MAX_JOBS_PER_SCOPE", 1)
    request, plan = make_request(vault)
    vault.prepare_request(request, plan)
    with pytest.raises(VaultError, match="request_limit"):
        make_request(vault, turn=1)
    assert vault.claim_job(request)[1] is True


def test_snapshot_limit_rolls_back_candidate(vault, monkeypatch):
    monkeypatch.setattr(vault_module, "MAX_SNAPSHOTS_PER_SCOPE", 1)
    request, _ = make_request(vault)
    job, _ = vault.claim_job(request)
    with pytest.raises(VaultError, match="snapshot_limit"):
        vault.seal_candidate(job.scope, job.identity.operation_id, REPAIR)
    with db(vault) as connection:
        assert connection.execute("SELECT COUNT(*) FROM candidates").fetchone()[0] == 0


@pytest.mark.parametrize("table,column", [("requests", "payload"), ("jobs", "payload"), ("snapshots", "calculator")])
def test_corrupt_oversized_stored_values_are_bounded_before_decoding(vault, table, column):
    request, _ = make_request(vault)
    job, _ = vault.claim_job(request)
    with db(vault) as connection:
        connection.execute(f"UPDATE {table} SET {column}=zeroblob(?)", (MAX_FILE_BYTES + 1,))
    with pytest.raises(VaultIntegrityError, match="size"):
        vault.get_job(job.scope, job.job_id)


@pytest.mark.parametrize("change", ["job", "revision", "artifact", "size"])
def test_export_metadata_must_match_sealed_bytes_and_execution(vault, change):
    request, _ = make_request(vault)
    job, _ = vault.claim_job(request)
    candidate = vault.seal_candidate(job.scope, job.identity.operation_id, REPAIR)
    evidence = export_for(job, candidate)
    if change == "job":
        evidence = evidence.model_copy(update={"job_id": ident("job", 99)})
    elif change == "revision":
        evidence = evidence.model_copy(update={"source_claim_revision": 2})
    else:
        entry = evidence.artifacts[0]
        if change == "artifact":
            entry = entry.model_copy(update={"artifact": entry.artifact.model_copy(update={"content_hash": "f" * 64})})
        else:
            entry = entry.model_copy(update={"size_bytes": candidate.size_bytes - 1})
        evidence = evidence.model_copy(update={"artifacts": (entry,)})
    with pytest.raises(VaultIntegrityError):
        vault.commit_job(request, observed(job, artifacts=(candidate.artifact_id,)), cleanup_ok=True, export=evidence)
    assert vault.get_job(job.scope, job.job_id).state == "uncertain"


def test_unrelated_sqlite_database_is_not_repurposed(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    with sqlite3.connect(root / "fixture-vault.sqlite3") as connection:
        connection.execute("CREATE TABLE unrelated(value TEXT)")
    with pytest.raises(VaultIntegrityError, match="not_empty"):
        FixtureVault(root)
    with sqlite3.connect(root / "fixture-vault.sqlite3") as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [("unrelated",)]


def test_database_and_fixture_symlinks_are_refused(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    linked = tmp_path / "linked"
    try:
        linked.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Host cannot create symlinks.")
    with pytest.raises(VaultError, match="link_path"):
        FixtureVault(linked)
