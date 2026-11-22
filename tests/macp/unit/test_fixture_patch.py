"""Pure patch materialization; no provider, candidate execution or Docker."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from macp.contracts.decisions import PublishArtifactDecision, RequestedAclEntry
from macp.contracts.domain import (
    AclEntry,
    Artifact,
    ArtifactRef,
    EvidenceRef,
    derive_operation_id,
)
from macp.contracts.ports import ExecutionFence, ExecutionRequest, OperationIdentity
from macp.runtime.engine import stable_id
from macp.runtime.evidence import CandidateEvidence
from macp.runtime.fixture_patch import (
    FixturePatchBlocked,
    patch_bytes,
    prepare_fixture_patch,
)
from macp.runtime.fixture_port import FixtureWriteArgs
from macp.runtime.fixture_vault import (
    CALCULATOR_PATH,
    PUBLIC_TEST_PATH,
    FixtureVault,
    VaultPlan,
    VaultScope,
)
from macp.storage.sqlite_store import canonical_arguments_hash
from macp.workspace.coder_demo import make_demo_binding
from macp.workspace.teammates import TeammateRegistry

TRANSCRIPT = Path(__file__).resolve().parents[2] / "data/workspace/coder_inclusive_sum.json"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def material(tmp_path):
    turns = json.loads(TRANSCRIPT.read_bytes())["turns"]
    binding = make_demo_binding(TeammateRegistry())
    scope = VaultScope.from_binding(binding)
    vault = FixtureVault(tmp_path / "vault")
    base = vault.ensure_base(scope)
    write_id = derive_operation_id(scope.attempt_id, 1, 0)
    args = FixtureWriteArgs(
        resource_id=binding.grant.writable_resources[0], **turns[1]["args"]["arguments"],
    )
    check_id = derive_operation_id(scope.attempt_id, 2, 0)
    operation = derive_operation_id(scope.attempt_id, 3, 0)
    req = ExecutionRequest(
        identity=OperationIdentity(
            attempt_id=scope.attempt_id, operation_id=write_id, turn_index=1, command_index=0,
            arguments_hash=canonical_arguments_hash({"tool_name": "fs.write", "arguments": args.model_dump(mode="json")}),
        ),
        fence=ExecutionFence(task_id=scope.task_id, attempt_id=scope.attempt_id, generation=scope.generation),
        run_id=scope.run_id, session_id=binding.session.session_id, grant_id=binding.grant.grant_id,
        tool_name="fs.write", arguments=args, snapshot=base, deadline_at=binding.grant.expires_at,
        timeout_seconds=30, max_output_bytes=4096, max_workspace_bytes=1024 * 1024,
    )
    vault.prepare_request(req, VaultPlan(
        project_id=binding.run.project_id, owner_id=binding.run.owner_id,
        root_agent_id=binding.session.parent_agent_id, worker_agent_id=binding.session.agent_id,
        grant=binding.grant, source_claim_revision=binding.source.claim_revision,
        source_input_revision=binding.source.input_revision,
    ))
    _, claimed = vault.claim_job(req)
    assert claimed
    sealed = vault.seal_candidate(scope, write_id, args.text.encode("utf-8"))
    source = Artifact(
        artifact_id=sealed.artifact_id, content_hash=sealed.content_hash, media_type="text/plain",
        project_id=binding.run.project_id, owner_id=binding.run.owner_id, run_id=scope.run_id,
        creation_attempt_id=scope.attempt_id, generation=scope.generation, base_revision=base,
        acl=(
            AclEntry(principal_id=binding.grant.subject_id, rights=("read", "share")),
            AclEntry(principal_id=binding.run.owner_id, rights=("read",)),
            AclEntry(principal_id=binding.session.parent_agent_id, rights=("read",)),
        ),
    )
    proposal = json.loads(json.dumps(turns[3]).replace("$base_snapshot_id", base.snapshot_id))
    return SimpleNamespace(
        binding=binding, operation_id=operation, write_id=write_id, source_artifact=source,
        candidate=CandidateEvidence(
            fixture_id="inclusive-sum", base_snapshot=base, candidate_snapshot=sealed.snapshot,
            changed_files=(CALCULATOR_PATH,), required_check_ids=(check_id,),
            artifact_refs=(ArtifactRef(artifact_id=source.artifact_id, content_hash=source.content_hash),),
            source_claim_revision=binding.source.claim_revision, source_input_revision=binding.source.input_revision,
        ),
        decision=PublishArtifactDecision.model_validate_json(json.dumps(proposal)),
        base_files=vault.read_snapshot(scope, base), candidate_files=vault.read_snapshot(scope, sealed.snapshot),
        transcript_patch=turns[3]["args"]["text"],
    )


def publish(data, **updates):
    return prepare_fixture_patch(**{
        name: updates.get(name, getattr(data, name))
        for name in ("binding", "decision", "candidate", "operation_id", "base_files", "candidate_files", "source_artifact")
    })


def test_canonical_diff_matches_original_frozen_transcript_and_private_publication(material):
    data = material
    expected = data.transcript_patch.encode("utf-8")
    assert patch_bytes(data.base_files, data.candidate_files) == expected
    patch = publish(data)
    assert publish(data) == patch
    assert patch.artifact_id == stable_id("artifact", data.operation_id + ":patch")
    assert patch.artifact_id != data.source_artifact.artifact_id
    assert patch.content_hash == digest(expected) != data.source_artifact.content_hash
    assert patch.base_revision == data.candidate.base_snapshot
    assert patch.provenance == (EvidenceRef(kind="operation", ref_id=data.operation_id),)
    assert patch.evidence_links == (EvidenceRef(kind="artifact", ref_id=data.source_artifact.artifact_id),)
    assert patch.acl == data.source_artifact.acl
    for field in ("owner_id", "project_id", "run_id", "creation_attempt_id", "generation", "media_type"):
        assert getattr(patch, field) == getattr(data.source_artifact, field)


def test_source_can_reference_only_the_original_durable_write(material):
    ref = EvidenceRef(kind="operation", ref_id=material.write_id)
    assert publish(
        material, source_artifact=material.source_artifact.model_copy(update={"provenance": (ref,)}),
    ) == publish(material)


@pytest.mark.parametrize("change", [
    "extra_path", "missing_path", "prefixed_path", "wrong_base", "unchanged", "modified_public",
    "public_changed_on_both", "invalid_utf8", "mutable_bytes", "empty", "nul", "oversize",
])
def test_diff_refuses_nonfixture_inputs(material, change):
    base, updated = dict(material.base_files), dict(material.candidate_files)
    if change == "extra_path":
        updated["scratch.py"] = b"not included"
    elif change == "missing_path":
        del base[PUBLIC_TEST_PATH]
    elif change == "prefixed_path":
        updated["a/calculator.py"] = updated.pop(CALCULATOR_PATH)
    elif change == "wrong_base":
        base[CALCULATOR_PATH] += b"# different input\n"
    elif change == "unchanged":
        updated[CALCULATOR_PATH] = base[CALCULATOR_PATH]
    elif change in {"modified_public", "public_changed_on_both"}:
        updated[PUBLIC_TEST_PATH] = b"assert True\n"
        if change == "public_changed_on_both":
            base[PUBLIC_TEST_PATH] = updated[PUBLIC_TEST_PATH]
    else:
        updated[CALCULATOR_PATH] = {
            "invalid_utf8": b"\xff", "mutable_bytes": bytearray(b"x"), "empty": b"",
            "nul": b"x\0", "oversize": b"x" * (256 * 1024 + 1),
        }[change]
    with pytest.raises(FixturePatchBlocked):
        patch_bytes(base, updated)


def test_diffs_preserve_missing_eof_lf_crlf_and_non_ascii_content(material):
    updated = material.candidate_files.copy()
    updated[CALCULATOR_PATH] = b"# \xe2\x98\x83\r\n# no terminal newline"
    diff = patch_bytes(material.base_files, updated)
    assert b"+# \xe2\x98\x83\r\n+# no terminal newline\n\\ No newline at end of file\n" in diff
    updated[CALCULATOR_PATH] = "def f():\n    s = 'a\u2028b'\n".encode("utf-8")
    assert "+    s = 'a\u2028b'\n".encode("utf-8") in patch_bytes(material.base_files, updated)


@pytest.mark.parametrize("change", [
    "partial", "added", "different_path", "text_kind", "markdown_kind", "relative_source",
    "different_base", "hash_as_base", "request_acl", "extra_hunk", "line_endings",
])
def test_proposal_must_be_exact_and_request_no_new_authority(material, change):
    args = material.decision.args
    values = {
        "partial": {"text": args.text[:-1]}, "added": {"text": args.text + "x"},
        "different_path": {"text": args.text.replace("a/calculator.py", "a/other.py")},
        "text_kind": {"artifact_kind": "text"}, "markdown_kind": {"artifact_kind": "markdown"},
        "relative_source": {"relative_path": CALCULATOR_PATH, "text": None},
        "different_base": {"base_revision": material.candidate.candidate_snapshot.snapshot_id},
        "hash_as_base": {"base_revision": material.candidate.base_snapshot.content_hash},
        "request_acl": {"requested_acl": (RequestedAclEntry(principal_id=material.binding.run.owner_id, rights=("read",)),)},
        "extra_hunk": {"text": args.text + "@@ -0,0 +1 @@\n+unrelated\n"},
        "line_endings": {"text": args.text.replace("\n", "\r\n")},
    }
    proposal = material.decision.model_copy(update={"args": args.model_copy(update=values[change])})
    with pytest.raises(FixturePatchBlocked, match="proposal"):
        publish(material, decision=proposal)


@pytest.mark.parametrize("change", [
    "fixture", "stale_claim", "stale_input", "changed_file", "mixed_base", "mixed_candidate",
    "extra_artifact", "source_ref_hash", "fresh_code_same_ref", "cross_attempt_publish",
    "wrong_publish_turn", "wrong_check_operation", "foreign_scope_snapshot",
])
def test_candidate_must_pair_original_and_changed_membership_with_current_scope(material, change):
    candidate = material.candidate
    bad_id = stable_id("artifact", "other")
    wrong_attempt = stable_id("attempt", "other")
    if change == "fresh_code_same_ref":
        files = {**material.candidate_files, CALCULATOR_PATH: b"# other candidate\n"}
        with pytest.raises(FixturePatchBlocked, match="snapshot"):
            publish(material, candidate_files=files)
        return
    if change in {"cross_attempt_publish", "wrong_publish_turn"}:
        op = derive_operation_id(wrong_attempt, 3, 0) if change.startswith("cross") else material.write_id
        with pytest.raises(FixturePatchBlocked, match="scope_or_operation"):
            publish(material, operation_id=op)
        return
    other_binding = make_demo_binding(TeammateRegistry(), index=2)
    files = material.candidate_files
    other_snapshot = FixtureVault._snapshot_ref(
        VaultScope.from_binding(other_binding), files[CALCULATOR_PATH], files[PUBLIC_TEST_PATH],
    )
    values = {
        "fixture": {"fixture_id": "other"}, "stale_claim": {"source_claim_revision": 7},
        "stale_input": {"source_input_revision": 7}, "changed_file": {"changed_files": (PUBLIC_TEST_PATH,)},
        "mixed_base": {"base_snapshot": candidate.candidate_snapshot},
        "mixed_candidate": {"candidate_snapshot": candidate.base_snapshot},
        "foreign_scope_snapshot": {"candidate_snapshot": other_snapshot},
        "extra_artifact": {"artifact_refs": (*candidate.artifact_refs, ArtifactRef(artifact_id=bad_id, content_hash="f"*64))},
        "source_ref_hash": {"artifact_refs": (candidate.artifact_refs[0].model_copy(update={"content_hash": "e"*64}),)},
        "wrong_check_operation": {"required_check_ids": (derive_operation_id(wrong_attempt, 2, 0),)},
    }
    with pytest.raises(FixturePatchBlocked):
        publish(material, candidate=candidate.model_copy(update=values[change]))


@pytest.mark.parametrize("change", [
    "id", "hash", "project", "run", "attempt", "generation", "owner", "media", "base", "fake_provenance",
    "fake_evidence", "incorrect_worker", "share_root", "drop_owner", "extra_principal", "replace_acl",
])
def test_private_source_artifact_identity_and_acl_must_match_write(material, change):
    source = material.source_artifact
    ref = EvidenceRef(kind="operation", ref_id=material.operation_id)
    worker, owner, root = source.acl
    other = AclEntry(principal_id=stable_id("user", "other"), rights=("read",))
    values = {
        "id": {"artifact_id": stable_id("artifact", "other")}, "hash": {"content_hash": "a"*64},
        "project": {"project_id": stable_id("project", "other")}, "run": {"run_id": stable_id("run", "other")},
        "attempt": {"creation_attempt_id": stable_id("attempt", "other")}, "generation": {"generation": 8},
        "owner": {"owner_id": other.principal_id}, "media": {"media_type": "text/markdown"},
        "base": {"base_revision": material.candidate.candidate_snapshot},
        "fake_provenance": {"provenance": (ref,)}, "fake_evidence": {"evidence_links": (ref,)},
        "incorrect_worker": {"acl": (worker.model_copy(update={"rights": ("read",)}), owner, root)},
        "share_root": {"acl": (worker, owner, root.model_copy(update={"rights": ("read", "share")}))},
        "drop_owner": {"acl": (worker, root)}, "extra_principal": {"acl": (worker, owner, root, other)},
        "replace_acl": {"acl": (worker, other, root)},
    }
    broken = source.model_copy(update=values[change])
    # Even changing the candidate ref to match the substituted source ID cannot
    # substitute another export, including another artifact with identical bytes.
    cand = material.candidate.model_copy(update={
        "artifact_refs": (ArtifactRef(artifact_id=broken.artifact_id, content_hash=broken.content_hash),),
    })
    with pytest.raises(FixturePatchBlocked):
        publish(material, candidate=cand, source_artifact=broken)
