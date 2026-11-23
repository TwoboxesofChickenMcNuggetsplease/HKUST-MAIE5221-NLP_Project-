"""Opt-in host publication of existing immutable evidence, not a file exporter.

Snapshot hashing/export belongs to the injected trusted source and happens
outside SQLite transactions. This adapter validates public durable metadata,
composes B's handoff assembler and D's scorer, and never certifies isolation or
root delivery. Its default absence remains fail closed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field, model_validator

from macp.agents.handoff import PublicationEvidence, assemble_handoff
from macp.contracts.decisions import ReportResultDecision, SubmitHandoffDecision
from macp.contracts.domain import (
    Artifact,
    ArtifactRef,
    AttemptId,
    ContractModel,
    HandoffId,
    NonNegativeInt,
    OperationId,
    RelativePath,
    RunId,
    SnapshotRef,
    TaskId,
    VersionId,
)
from macp.contracts.handoff import CheckEvidence, HandoffResult
from macp.contracts.ports import ExecutionRequest
from macp.evaluation.scoring import AcceptanceVerdict, score_handoff
from macp.workspace.teammates import TeammateBinding

if TYPE_CHECKING:
    from macp.runtime.engine import RuntimeAdmission, RuntimeController
    from macp.storage.sqlite_store import SQLiteTransaction


class EvidenceBlocked(RuntimeError):
    """An absent or inconsistent host fact cannot authorize publication."""


class CheckOrigin(ContractModel):
    """Owner-attested provenance of a captured check, not an isolation-suite verdict."""

    backend: Literal["docker", "test_double"]
    image_id: Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$")] | None = None

    @model_validator(mode="after")
    def docker_requires_local_image_id(self) -> CheckOrigin:
        if (self.backend == "docker") != (self.image_id is not None):
            raise ValueError("Only real Docker evidence carries a resolved image ID.")
        return self


class CandidateEvidence(ContractModel):
    """Bounded host allowlist captured from a trusted immutable snapshot source.

    artifact_refs describe already-published Artifact rows, not proposed new
    files. The source must verify their bytes/hashes and membership in the exact
    candidate snapshot; an arbitrary model dictionary is never such a source.
    """

    fixture_id: VersionId
    base_snapshot: SnapshotRef
    candidate_snapshot: SnapshotRef
    changed_files: Annotated[
        tuple[RelativePath, ...], Field(min_length=1, max_length=128)
    ]
    artifact_refs: Annotated[
        tuple[ArtifactRef, ...], Field(min_length=1, max_length=16)
    ]
    required_check_ids: Annotated[
        tuple[OperationId, ...], Field(min_length=1, max_length=16)
    ]
    source_claim_revision: NonNegativeInt
    source_input_revision: NonNegativeInt
    check_origin: CheckOrigin | None = None

    @model_validator(mode="after")
    def unique_evidence(self) -> CandidateEvidence:
        for values in (
            self.changed_files,
            tuple(reference.artifact_id for reference in self.artifact_refs),
            self.required_check_ids,
        ):
            if len(values) != len(set(values)):
                raise ValueError("Candidate evidence cannot repeat references.")
        return self


class CodingStageRecord(ContractModel):
    """Host-sealed coding-stage verdict; neither root acceptance nor delivery."""

    schema_version: Literal["coding-stage/1"] = "coding-stage/1"
    report_operation_id: OperationId
    handoff_id: HandoffId
    run_id: RunId
    task_id: TaskId
    attempt_id: AttemptId
    generation: NonNegativeInt
    fixture_id: VersionId
    candidate_snapshot: SnapshotRef
    artifact_refs: tuple[ArtifactRef, ...]
    required_check_ids: tuple[OperationId, ...]
    check_origin: CheckOrigin | None = None
    source_claim_revision: NonNegativeInt
    source_input_revision: NonNegativeInt
    verdict: Literal["accepted", "rejected", "inconclusive"]
    reason_code: Literal[
        "coding_checks_passed", "coding_checks_failed", "coding_checks_incomplete"
    ]
    root_final_validation: Literal["pending"] = "pending"
    delivery_accepted: Literal[False] = False
    isolation_acceptance: Literal["not_established"] = "not_established"


@dataclass(frozen=True)
class EvidenceRuntimeConfig:
    """Trusted policy hooks, pinned by version; never supplied by a model.

    capture and verify_snapshot may perform bounded immutable-snapshot I/O, but
    run only outside transactions. authorize_current and authorize_check must be
    cheap, non-mutating checks; they are repeated inside the publication unit of
    work. Changing any callback semantics requires a new config_version.
    """

    config_version: str
    capture: Callable[[TeammateBinding], CandidateEvidence | None]
    verify_snapshot: Callable[[TeammateBinding, CandidateEvidence], bool]
    authorize_current: Callable[[TeammateBinding, CandidateEvidence], bool]
    authorize_check: Callable[[ExecutionRequest, CandidateEvidence], bool]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.config_version, str)
            or not 1 <= len(self.config_version) <= 128
            or not all(
                callable(value)
                for value in (
                    self.capture,
                    self.verify_snapshot,
                    self.authorize_current,
                    self.authorize_check,
                )
            )
        ):
            raise ValueError("Publication requires versioned explicit host verifiers.")

    def fingerprint(self) -> dict[str, str]:
        return {"version": self.config_version, "adapter": "public_evidence_v1"}


@dataclass(frozen=True)
class PreparedEvidence:
    candidate: CandidateEvidence
    artifacts: tuple[Artifact, ...]
    checks: tuple[CheckEvidence, ...]
    handoff: HandoffResult
    verdict: AcceptanceVerdict
    config_fingerprint: dict[str, str]
    proposal: ReportResultDecision | SubmitHandoffDecision


class EvidenceVerifier:
    """Validate an explicit candidate against the unchanged public store."""

    def __init__(
        self, controller: RuntimeController, config: EvidenceRuntimeConfig
    ) -> None:
        self.controller, self.config = controller, config

    @staticmethod
    def _true(callback: Callable, *args: object) -> bool:
        try:
            return callback(*args) is True
        except Exception:  # noqa: BLE001 - callback failures cannot authorize effects.
            return False

    def capture(
        self, binding: TeammateBinding, *, authorize: Callable[[], bool]
    ) -> CandidateEvidence:
        if not self._true(authorize):
            raise EvidenceBlocked("publication_scope_denied")
        try:
            candidate = self.config.capture(binding)
            if not isinstance(candidate, CandidateEvidence):
                raise EvidenceBlocked("publication_evidence_unavailable")
            candidate = CandidateEvidence.model_validate(candidate)
        except Exception as exc:
            raise EvidenceBlocked("publication_evidence_unavailable") from exc
        if (
            candidate.source_claim_revision != binding.source.claim_revision
            or candidate.source_input_revision != binding.source.input_revision
            or not self._true(self.config.verify_snapshot, binding, candidate)
            or not self._true(self.config.authorize_current, binding, candidate)
            or not self._true(authorize)
        ):
            raise EvidenceBlocked("publication_snapshot_or_scope_denied")
        return candidate

    def artifacts(
        self,
        tx: SQLiteTransaction,
        binding: TeammateBinding,
        candidate: CandidateEvidence,
    ) -> tuple[Artifact, ...]:
        root = tx.get_task(binding.run.root_task_id)
        root_session = tx.get_session(root.assignee) if root is not None else None
        if root_session is None:
            raise EvidenceBlocked("publication_root_unavailable")
        artifacts = []
        for reference in candidate.artifact_refs:
            artifact = tx.get_artifact(reference.artifact_id)
            if (
                artifact is None
                or (
                    artifact.artifact_id,
                    artifact.run_id,
                    artifact.project_id,
                    artifact.creation_attempt_id,
                    artifact.generation,
                    artifact.content_hash,
                    artifact.base_revision,
                )
                != (
                    reference.artifact_id,
                    binding.run.run_id,
                    binding.run.project_id,
                    binding.attempt.attempt_id,
                    binding.attempt.generation,
                    reference.content_hash,
                    candidate.base_snapshot,
                )
                or artifact.owner_id
                not in {
                    binding.run.owner_id,
                    binding.session.agent_id,
                    binding.session.session_id,
                }
            ):
                raise EvidenceBlocked("publication_artifact_scope_or_hash_mismatch")
            rights = {
                entry.principal_id: frozenset(entry.rights) for entry in artifact.acl
            }
            if (
                not {"read", "share"}.issubset(
                    rights.get(binding.grant.subject_id, frozenset())
                )
                or "read" not in rights.get(binding.run.owner_id, frozenset())
                or "read" not in rights.get(root_session.agent_id, frozenset())
            ):
                raise EvidenceBlocked("publication_artifact_acl_denied")
            artifacts.append(artifact)
        return tuple(artifacts)

    def checks(
        self,
        tx: SQLiteTransaction,
        binding: TeammateBinding,
        candidate: CandidateEvidence,
    ) -> tuple[CheckEvidence, ...]:
        fence = self.controller.fence(binding.attempt)
        intents: dict[str, list] = {}
        for item in self.controller.store.list_outbox(binding.run.run_id):
            if item.kind == "execute":
                intents.setdefault(item.operation_id, []).append(item)
        allowed_artifacts = {item.artifact_id for item in candidate.artifact_refs}
        checks = []
        for identity in candidate.required_check_ids:
            items = intents.get(identity, [])
            operation = tx.get_operation(identity)
            if len(items) != 1 or operation is None:
                raise EvidenceBlocked("publication_check_unavailable")
            request = items[0].payload
            if (
                items[0].state != "delivered"
                or operation.state not in {"completed", "failed"}
                or operation.job_id is None
                or operation.result is None
                or operation.identity.operation_id != identity
                or request.identity.operation_id != identity
                or operation.result.operation_id != identity
                or operation.fence != fence
                or operation.identity != request.identity
                or request.fence != fence
                or request.run_id != binding.run.run_id
                or request.session_id != binding.session.session_id
                or request.grant_id != binding.grant.grant_id
                or request.snapshot != candidate.candidate_snapshot
                or not set(operation.result.artifact_ids).issubset(allowed_artifacts)
                or (operation.state == "failed" and operation.result.ok)
                or not self._true(self.config.authorize_check, request, candidate)
            ):
                raise EvidenceBlocked("publication_check_scope_or_snapshot_mismatch")
            checks.append(
                CheckEvidence(
                    **operation.result.model_dump(mode="python"),
                    checked_snapshot=request.snapshot,
                )
            )
        return tuple(checks)

    def recheck(
        self,
        tx: SQLiteTransaction,
        graph: RuntimeAdmission,
        binding: TeammateBinding,
        candidate: CandidateEvidence,
        *,
        authorize: Callable[[], bool],
    ) -> tuple[tuple[Artifact, ...], tuple[CheckEvidence, ...]]:
        """Only public metadata reads and cheap policy checks; no snapshot I/O."""
        artifacts = self.recheck_artifacts(
            tx, graph, binding, candidate, authorize=authorize
        )
        if (
            graph.task.state != "running"
            or graph.attempt.active_job_ids
            or self.controller._unresolved_operations(graph)
        ):
            raise EvidenceBlocked("publication_unresolved_execution")
        return artifacts, self.checks(tx, binding, candidate)

    def recheck_artifacts(
        self,
        tx: SQLiteTransaction,
        graph: RuntimeAdmission,
        binding: TeammateBinding,
        candidate: CandidateEvidence,
        *,
        authorize: Callable[[], bool],
    ) -> tuple[Artifact, ...]:
        """Current artifact gate also permits an in-flight check being recorded."""
        now = datetime.now(UTC)
        if (
            tx.get_run(graph.run.run_id) != graph.run
            or tx.get_task(graph.root_task.task_id) != graph.root_task
            or tx.get_task(graph.task.task_id) != graph.task
            or tx.get_attempt(graph.root_attempt.attempt_id) != graph.root_attempt
            or tx.get_attempt(graph.attempt.attempt_id) != graph.attempt
            or tx.get_session(graph.root_session.session_id) != graph.root_session
            or tx.get_session(graph.session.session_id) != graph.session
            or tx.get_grant(graph.root_grant.grant_id) != graph.root_grant
            or tx.get_grant(graph.grant.grant_id) != graph.grant
            or graph.run.state != "active"
            or graph.task.state not in {"running", "waiting_for_tool"}
            or graph.run.wall_deadline_at <= now
            or graph.grant.expires_at <= now
            or graph.root_grant.expires_at <= now
            or graph.grant.revocation_state != "active"
            or graph.root_grant.revocation_state != "active"
            or graph.attempt.state != "running"
            or graph.attempt.lease_owner != self.controller.execution_host(graph.run.run_id)
            or graph.attempt.lease_expires_at <= now
            or graph.root_attempt.state != "running"
            or graph.root_attempt.lease_owner != self.controller.execution_host(graph.run.run_id)
            or graph.root_attempt.lease_expires_at <= now
            or not graph.single_root and graph.root_task.state != "waiting_for_children"
            or graph.task.current_generation != graph.attempt.generation
            or graph.root_task.current_generation != graph.root_attempt.generation
            or graph.session.state != "active"
            or not graph.single_root and graph.root_session.state != "waiting"
            or not graph.single_root and graph.root_attempt.active_job_ids
            or not self._true(authorize)
            or not self._true(self.config.authorize_current, binding, candidate)
        ):
            raise EvidenceBlocked("publication_current_authority_denied")
        return self.artifacts(tx, binding, candidate)

    def handoff_proposal(
        self,
        tx: SQLiteTransaction,
        graph: RuntimeAdmission,
        candidate: CandidateEvidence,
        report: ReportResultDecision,
    ) -> ReportResultDecision | SubmitHandoffDecision:
        if self.controller.proposals is None:
            return report
        from macp.runtime.coder_proposals import read_handoff, read_patch

        publication = read_patch(self.controller.store, graph, tx=tx)
        if graph.single_root:
            # No transfer to self. The worker reports its own committed patch;
            # the host validates exactly the same artifact and captured checks.
            if publication is not None:
                patch, _ = publication
                if (
                    report.args.artifact_ids == (patch.artifact_id,)
                    and candidate.artifact_refs == (
                        ArtifactRef(artifact_id=patch.artifact_id, content_hash=patch.content_hash),
                    )
                    and patch.base_revision == candidate.base_snapshot
                    and report.args.check_operation_ids == candidate.required_check_ids
                ):
                    return report
            raise EvidenceBlocked("single_root_report_requires_checked_patch")
        submit = read_handoff(self.controller.store, graph, tx=tx)
        if publication is None or submit is None:
            raise EvidenceBlocked("publication_requires_patch_and_handoff_intent")
        patch, _ = publication
        if (
            (submit.args.target_task_id, submit.args.target_agent_id)
            != graph.handoff_target
            or submit.args.artifact_ids != report.args.artifact_ids
            or submit.args.artifact_ids != (patch.artifact_id,)
            or candidate.artifact_refs != (
                ArtifactRef(artifact_id=patch.artifact_id, content_hash=patch.content_hash),
            )
            or patch.base_revision != candidate.base_snapshot
            or submit.args.check_operation_ids != report.args.check_operation_ids
            or submit.args.check_operation_ids != candidate.required_check_ids
        ):
            raise EvidenceBlocked("publication_handoff_scope_or_reference_mismatch")
        return submit

    def prepare(
        self,
        graph: RuntimeAdmission,
        binding: TeammateBinding,
        proposal: ReportResultDecision,
        *,
        handoff_id: str,
        turn_index: int,
        authorize: Callable[[], bool],
    ) -> PreparedEvidence:
        candidate = self.capture(binding, authorize=authorize)
        if set(proposal.args.artifact_ids) != {
            ref.artifact_id for ref in candidate.artifact_refs
        } or set(proposal.args.check_operation_ids) != set(
            candidate.required_check_ids
        ):
            raise EvidenceBlocked("publication_exact_reference_set_required")
        with self.controller.store.transaction() as tx:
            artifacts, checks = self.recheck(
                tx, graph, binding, candidate, authorize=authorize
            )
            submitted = self.handoff_proposal(tx, graph, candidate, proposal)
        ended = graph.attempt.model_copy(
            update={
                "state": "ended",
                "exit_reason": "completed",
                "last_durable_turn": turn_index,
            }
        )
        publication = PublicationEvidence(
            handoff_id=handoff_id,
            base_snapshot=candidate.base_snapshot,
            candidate_snapshot=candidate.candidate_snapshot,
            changed_files=candidate.changed_files,
            required_check_ids=candidate.required_check_ids,
            ended_attempt=ended,
        )
        host = _AssemblyHost(binding, submitted, publication, candidate, checks)
        handoff = assemble_handoff(binding, submitted, host=host)
        verdict = score_handoff(
            candidate.fixture_id,
            handoff,
            candidate.candidate_snapshot,
            lambda operation_id: next(
                (check for check in checks if check.operation_id == operation_id), None
            ),
            lambda value, snapshot: (
                value == handoff
                and snapshot == candidate.candidate_snapshot
                and value.worker_exit_reason == "completed"
            ),
        )
        if verdict.outcome == "accepted" and (
            proposal.args.claimed_outcome != "completed"
            or proposal.args.remaining_issues
            or handoff.unresolved_issues
        ):
            verdict = AcceptanceVerdict(
                "inconclusive",
                "Worker completion remains incomplete.",
                candidate.fixture_id,
            )
        return PreparedEvidence(
            candidate, artifacts, checks, handoff, verdict, self.config.fingerprint(), submitted
        )


class _AssemblyHost:
    """An exact, prevalidated immutable input for B's unchanged assembler."""

    def __init__(self, binding, proposal, publication, candidate, checks):
        self.binding, self.proposal = binding, proposal
        self.publication, self.candidate, self.checks = publication, candidate, checks

    def publication_evidence(self, binding):
        return self.publication if binding == self.binding else None

    def authorize_handoff(self, binding, proposal, evidence):
        return (
            binding == self.binding
            and proposal == self.proposal
            and evidence == self.publication
        )

    def resolve_candidate(self, binding, artifact_id):
        if binding != self.binding:
            return None
        return next(
            (
                ref
                for ref in self.candidate.artifact_refs
                if ref.artifact_id == artifact_id
            ),
            None,
        )

    def resolve_check(self, binding, operation_id):
        if binding != self.binding:
            return None
        return next(
            (check for check in self.checks if check.operation_id == operation_id), None
        )
