"""Two fixed repair pairs: sealed bytes, never arbitrary commands or solution files."""

from __future__ import annotations

import hashlib
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError

from macp.runtime import pilot_fixture_docker
from macp.runtime.fixture_catalog import FIXTURE_IDS, fixture_spec, scripted_fixture
from macp.runtime.fixture_patch import FixturePatchBlocked
from macp.runtime.fixture_vault import FixtureVault as LegacyVault
from macp.runtime.fixture_vault import VaultConflict, VaultError, VaultIntegrityError
from macp.runtime.pilot_fixture_docker import (
    LocalFixtureDocker,
    LocalFixtureDockerError,
    _request_copy,
)
from macp.runtime.pilot_fixture_patch import patch_bytes
from macp.runtime.pilot_fixture_port import fixture_argument_models
from macp.runtime.pilot_fixture_vault import FixtureVault
from macp.sandbox.docker import SandboxRequest
from tests.macp.unit import test_local_fixture_docker as wire
from tests.macp.unit.test_fixture_vault import (
    export_for,
    ident,
    make_request,
    make_scope,
    observed,
)


@pytest.mark.parametrize("fixture_id", FIXTURE_IDS)
def test_sealed_fixture_schemas_and_docker_command_cannot_cross_fixtures(tmp_path, fixture_id):
    spec = fixture_spec(fixture_id)
    other, = (fixture_spec(i) for i in FIXTURE_IDS if i != fixture_id)
    source = Path(__file__).resolve().parents[2] / "data/repair_fixtures"
    manifest = tmp_path / "registry/manifest.json"
    manifest.parent.mkdir()
    manifest.write_bytes((source / manifest.name).read_bytes())
    for path in ("initial/" + spec.source_path, spec.public_test):
        target = manifest.parent / fixture_id / path
        target.parent.mkdir(parents=True)
        target.write_bytes((source / fixture_id / path).read_bytes())
    # The fixture deliberately has no sibling, solution or transcript files.
    vault = FixtureVault(tmp_path / "vault", fixture_id=fixture_id, manifest_path=manifest)
    scope = make_scope()
    base = vault.ensure_base(scope)
    files = vault.read_snapshot(scope, base)
    assert set(files) == {spec.source_path, spec.public_test}
    assert base == vault.current_snapshot(scope)
    assert hashlib.sha256(files[spec.public_test]).hexdigest() == spec.test_sha256
    with pytest.raises(VaultError):
        vault.read_file(scope, base, other.source_path)
    args = fixture_argument_models(fixture_id)
    for wrong in (other.source_path, spec.public_test, "solutions/correct/" + spec.source_path, "../else.py"):
        with pytest.raises(ValidationError):
            args["fs.read"](path=wrong, resource_id=ident("resource"))
    with pytest.raises(ValidationError):
        args["python.exec"](argv=other.check_argv, resource_id=ident("resource"), timeout_seconds=30)
    check = SandboxRequest(command=spec.check_argv, files=files)
    assert _request_copy(check).command == spec.check_argv
    for bad in (
        replace(check, command=other.check_argv),
        replace(check, files={**files, spec.public_test: b"assert True"}),
        replace(check, files={**files, other.source_path: b"# not registered"}),
    ):
        with pytest.raises(LocalFixtureDockerError):
            _request_copy(bad)
    # A database cannot be reinterpreted under the other fixture after restart.
    with pytest.raises(VaultIntegrityError, match="database_identity"):
        FixtureVault(vault.root, fixture_id=other.fixture_id)
    if fixture_id == "inclusive-sum":
        assert LegacyVault(vault.root).ensure_base(scope) == base
    else:
        with pytest.raises(VaultIntegrityError, match="database_identity"):
            LegacyVault(vault.root)


@pytest.mark.parametrize("fixture_id", FIXTURE_IDS)
def test_private_helper_revalidates_each_fixture_before_dispatch(tmp_path, monkeypatch, fixture_id):
    """In-memory helper wire; C's actual Docker executor is replaced by a recorder."""
    spec = fixture_spec(fixture_id)
    sandbox = LocalFixtureDocker(wire.IMAGE, wire.ENDPOINT, docker_bin=Path(sys.executable),
                                 availability=wire.AVAILABILITY)
    vault = FixtureVault(tmp_path / "vault", fixture_id=fixture_id)
    scope = make_scope()
    files = vault.read_snapshot(scope, vault.ensure_base(scope))
    data = wire.payload(sandbox, _request_copy(SandboxRequest(command=spec.check_argv, files=files)))
    monkeypatch.setattr(wire, "subject", pilot_fixture_docker)
    status, reply, calls = wire.run_worker(monkeypatch, data, tmp_path / "stop")
    assert status == 0 and reply["result"]["ok"]
    assert len(calls) == 1 and calls[0][2].command == spec.check_argv and calls[0][2].files == files
    data["files"][spec.public_test] = "ZGVueQ=="
    status, reply, calls = wire.run_worker(monkeypatch, data, tmp_path / "stop")
    assert status == 0 and not calls and not reply["result"]["ok"]


@pytest.mark.parametrize("fixture_id", FIXTURE_IDS)
def test_review_base_requires_export_and_binds_only_authorized_attempt(tmp_path, fixture_id):
    spec = fixture_spec(fixture_id)
    script = scripted_fixture(fixture_id)
    vault = FixtureVault(tmp_path / "vault", fixture_id=fixture_id)
    previous = make_scope()
    next_scope = make_scope(2).model_copy(update={"run_id": previous.run_id})
    request, _plan = make_request(vault, scope=previous)
    job, _ = vault.claim_job(request)
    repair = script.turns[1]["args"]["arguments"]["text"].encode()
    candidate = vault.seal_candidate(previous, request.identity.operation_id, repair)
    with pytest.raises(VaultError, match="not_exported"):
        vault.seed_reviewed_candidate(next_scope, previous, candidate.snapshot)
    evidence = export_for(job, candidate)
    vault.commit_job(request, observed(job, artifacts=(candidate.artifact_id,)), cleanup_ok=True, export=evidence)
    for wrong_scope in (previous, make_scope(3)):
        with pytest.raises(VaultError, match="scope_mismatch"):
            vault.seed_reviewed_candidate(wrong_scope, previous, candidate.snapshot)
    with pytest.raises(VaultError, match="not_exported"):
        vault.seed_reviewed_candidate(next_scope, previous, request.snapshot)
    wrong_base = make_scope(4).model_copy(update={"run_id": previous.run_id})
    vault.ensure_base(wrong_base)
    with pytest.raises(VaultConflict, match="already_admitted"):
        vault.seed_reviewed_candidate(wrong_base, previous, candidate.snapshot)
    seed = vault.seed_reviewed_candidate(next_scope, previous, candidate.snapshot)
    assert seed.snapshot_id != candidate.snapshot.snapshot_id
    assert seed.content_hash == candidate.snapshot.content_hash
    vault = FixtureVault(vault.root, fixture_id=fixture_id)
    assert vault.seed_reviewed_candidate(next_scope, previous, candidate.snapshot) == seed
    assert vault.ensure_base(next_scope) == vault.current_snapshot(next_scope) == seed
    prior = vault.read_snapshot(next_scope, seed)
    assert prior[spec.source_path] == repair
    base = vault.read_snapshot(previous, request.snapshot)
    updated = {**prior, spec.source_path: script.rework_text.encode()}
    assert patch_bytes(base, prior, fixture_id=fixture_id).decode() == script.turns[3]["args"]["text"]
    assert patch_bytes(base, updated, fixture_id=fixture_id).decode() == script.rework_patch
    with pytest.raises(FixturePatchBlocked, match="original_base_required"):
        patch_bytes(prior, updated, fixture_id=fixture_id)
    assert patch_bytes(prior, updated, fixture_id=fixture_id,
                       reviewed_base_sha256=vault.reviewed_base_sha256(next_scope, seed)).decode() == script.reviewed_rework_patch
    assert script.rework_patch != script.reviewed_rework_patch
    assert vault.reviewed_base_sha256(previous, request.snapshot) is None
    with pytest.raises(VaultError, match="snapshot_mismatch"):
        vault.reviewed_base_sha256(next_scope, candidate.snapshot)
