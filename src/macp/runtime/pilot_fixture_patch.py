"""Materialize the fixed fixture's patch from two owner-verified vault snapshots.

This pure adapter has no filesystem, database or execution capability. Its caller
supplies the *committed* source export and rechecks live authorization on commit.
A model proposes bytes; it never sets the hash, private ACL or provenance.
"""

from __future__ import annotations

from collections.abc import Mapping
from difflib import unified_diff

from macp.contracts.decisions import PublishArtifactDecision
from macp.contracts.domain import (
    Artifact,
    ArtifactRef,
    EvidenceRef,
    OperationId,
    derive_operation_id,
)
from macp.runtime.engine import stable_id
from macp.runtime.evidence import CandidateEvidence
from macp.runtime.fixture_catalog import FrozenFixture, fixture_spec
from macp.runtime.fixture_patch import FixturePatchBlocked, _digest, _lines
from macp.runtime.fixture_vault import MAX_FILE_BYTES, VaultScope, _id, _scope_key
from macp.runtime.pilot_fixture_vault import snapshot_ref
from macp.workspace.teammates import TeammateBinding


def _files(files: Mapping[str, bytes], spec: FrozenFixture) -> dict[str, bytes]:
    if not isinstance(files, Mapping) or len(files) != 2 or set(files) != {
        spec.source_path, spec.public_test,
    }:
        raise FixturePatchBlocked("fixture_patch_file_set")
    result = {name: files[name] for name in (spec.source_path, spec.public_test)}
    if any(type(raw) is not bytes or not 0 < len(raw) <= MAX_FILE_BYTES for raw in result.values()):
        raise FixturePatchBlocked("fixture_patch_invalid_file")
    if _digest(result[spec.public_test]) != spec.test_sha256:
        raise FixturePatchBlocked("fixture_patch_public_test_mismatch")
    return result



def _diff(base: bytes, updated: bytes, spec: FrozenFixture, reviewed_base_sha256: str | None) -> bytes:
    if _digest(base) != (spec.initial_sha256 if reviewed_base_sha256 is None else reviewed_base_sha256):
        raise FixturePatchBlocked("fixture_patch_original_base_required")
    if base == updated:
        raise FixturePatchBlocked("fixture_patch_no_change")
    try:
        original, candidate = base.decode("utf-8"), updated.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FixturePatchBlocked("fixture_patch_utf8_required") from exc
    if "\x00" in candidate:
        raise FixturePatchBlocked("fixture_patch_text_required")
    delta = unified_diff(
        _lines(original), _lines(candidate),
        fromfile=f"a/{spec.source_path}", tofile=f"b/{spec.source_path}",
    )
    # difflib does not supply GNU's missing-newline marker and naively joining
    # its output can merge two records. Preserve the actual bytes on both sides.
    return "".join(
        line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
        for line in delta
    ).encode("utf-8")


def patch_bytes(
    base_files: Mapping[str, bytes], candidate_files: Mapping[str, bytes], *, fixture_id: str = "inclusive-sum",
    reviewed_base_sha256: str | None = None,
) -> bytes:
    """Return the canonical UTF-8 diff, never arbitrary proposal or path bytes."""
    spec = fixture_spec(fixture_id)
    base, updated = _files(base_files, spec), _files(candidate_files, spec)
    if base[spec.public_test] != updated[spec.public_test]:
        raise FixturePatchBlocked("fixture_patch_public_test_mismatch")
    return _diff(base[spec.source_path], updated[spec.source_path], spec, reviewed_base_sha256)


def prepare_fixture_patch(
    binding: TeammateBinding,
    decision: PublishArtifactDecision,
    candidate: CandidateEvidence,
    operation_id: OperationId,
    *,
    base_files: Mapping[str, bytes],
    candidate_files: Mapping[str, bytes],
    source_artifact: Artifact,
    fixture_id: str = "inclusive-sum",
    reviewed_base_sha256: str | None = None,
) -> Artifact:
    """Verify the fixed publish turn and build metadata; no artifact is written."""
    if not all((
        isinstance(binding, TeammateBinding), isinstance(candidate, CandidateEvidence),
        isinstance(decision, PublishArtifactDecision), isinstance(source_artifact, Artifact),
    )):
        raise FixturePatchBlocked("fixture_patch_host_records_required")
    # The fixed transcript is read, write, check, publish, handoff, report.
    # Historical reads can recompute the patch; no current turn counter is trusted.
    spec = fixture_spec(fixture_id)
    if (
        binding.teammate.role != "coder" or candidate.fixture_id != spec.fixture_id
        or candidate.changed_files != (spec.source_path,)
        or candidate.source_claim_revision != binding.source.claim_revision
        or candidate.source_input_revision != binding.source.input_revision
        or operation_id != derive_operation_id(binding.attempt.attempt_id, 3, 0)
        or candidate.required_check_ids != (derive_operation_id(binding.attempt.attempt_id, 2, 0),)
    ):
        raise FixturePatchBlocked("fixture_patch_scope_or_operation")
    base, updated = _files(base_files, spec), _files(candidate_files, spec)
    material = _diff(base[spec.source_path], updated[spec.source_path], spec, reviewed_base_sha256)
    scope = VaultScope.from_binding(binding)
    # Use the vault's identity function, not a digest of the proposed patch.
    # Identical files in a different run/attempt/generation have different IDs.
    if candidate.base_snapshot != snapshot_ref(
        scope, base[spec.source_path], base[spec.public_test], fixture_id=fixture_id,
    ) or candidate.candidate_snapshot != snapshot_ref(
        scope, updated[spec.source_path], updated[spec.public_test], fixture_id=fixture_id,
    ):
        raise FixturePatchBlocked("fixture_patch_snapshot_mismatch")
    code_hash = _digest(updated[spec.source_path])
    write_id = derive_operation_id(binding.attempt.attempt_id, 1, 0)
    write_ref = EvidenceRef(kind="operation", ref_id=write_id)
    # The source is specifically the vault's immutable *write* export. Matching
    # raw code hashes in a different job or another artifact are not sufficient.
    if (
        source_artifact.artifact_id != _id("artifact", _scope_key(scope), write_id, code_hash)
        or source_artifact.run_id != binding.run.run_id
        or source_artifact.project_id != binding.run.project_id
        or source_artifact.owner_id != binding.run.owner_id
        or source_artifact.creation_attempt_id != binding.attempt.attempt_id
        or source_artifact.generation != binding.attempt.generation
        or source_artifact.base_revision != candidate.base_snapshot
        or source_artifact.media_type != "text/plain" or source_artifact.content_hash != code_hash
        or source_artifact.provenance not in ((), (write_ref,)) or source_artifact.evidence_links
        or candidate.artifact_refs != (
            ArtifactRef(artifact_id=source_artifact.artifact_id, content_hash=code_hash),
        )
    ):
        raise FixturePatchBlocked("fixture_patch_source_mismatch")
    expected_rights = {
        binding.grant.subject_id: {"read", "share"}, binding.run.owner_id: {"read"},
    }
    if binding.session.parent_agent_id is not None:
        expected_rights.setdefault(binding.session.parent_agent_id, {"read"})
    if len(source_artifact.acl) != len(expected_rights) or {
        entry.principal_id: set(entry.rights) for entry in source_artifact.acl
    } != expected_rights:
        raise FixturePatchBlocked("fixture_patch_private_acl_required")
    args = decision.args
    if (
        decision.kind != "publish_artifact" or args.artifact_kind != "patch"
        or args.relative_path is not None or args.requested_acl
        or args.base_revision != candidate.base_snapshot.snapshot_id
        or args.text != material.decode("utf-8")
    ):
        raise FixturePatchBlocked("fixture_patch_proposal_mismatch")
    patch_hash = _digest(material)
    publication = EvidenceRef(kind="operation", ref_id=operation_id)
    source = EvidenceRef(kind="artifact", ref_id=source_artifact.artifact_id)
    return Artifact(
        artifact_id=stable_id("artifact", operation_id + ":patch"),
        content_hash=patch_hash, media_type="text/plain",
        owner_id=binding.run.owner_id, project_id=binding.run.project_id, run_id=binding.run.run_id,
        base_revision=candidate.base_snapshot, creation_attempt_id=binding.attempt.attempt_id,
        generation=binding.attempt.generation, acl=source_artifact.acl,
        provenance=(publication,), evidence_links=(source,),
    )
