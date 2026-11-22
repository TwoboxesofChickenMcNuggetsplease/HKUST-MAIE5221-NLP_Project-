"""Assemble a handoff from model narrative and separately resolved host facts."""

from __future__ import annotations

from typing import Protocol

from macp.adapters.provider_usage import TurnFailure
from macp.contracts.decisions import ReportResultDecision, SubmitHandoffDecision
from macp.contracts.domain import (
    ArtifactId,
    ArtifactRef,
    Attempt,
    ContractModel,
    HandoffId,
    OperationId,
    RelativePath,
    SnapshotRef,
)
from macp.contracts.handoff import CheckEvidence, HandoffResult
from macp.workspace.teammates import TeammateBinding

ResultProposal = ReportResultDecision | SubmitHandoffDecision


class PublicationEvidence(ContractModel):
    """Host-owned snapshot metadata and the exact required check set."""

    handoff_id: HandoffId
    base_snapshot: SnapshotRef
    candidate_snapshot: SnapshotRef
    changed_files: tuple[RelativePath, ...]
    required_check_ids: tuple[OperationId, ...]
    ended_attempt: Attempt


class HandoffHost(Protocol):
    """Resolve immutable evidence and check current publication/target authority.

    authorize_handoff also verifies candidate hashes, baseline, actual path diff,
    required checks and claim/input revisions against trusted storage. Assembly
    performs no publication; A repeats these checks when committing the result.
    """

    def publication_evidence(
        self, binding: TeammateBinding
    ) -> PublicationEvidence | None: ...

    def authorize_handoff(
        self,
        binding: TeammateBinding,
        proposal: ResultProposal,
        evidence: PublicationEvidence,
    ) -> bool: ...

    def resolve_candidate(
        self, binding: TeammateBinding, artifact_id: ArtifactId
    ) -> ArtifactRef | None: ...

    def resolve_check(
        self, binding: TeammateBinding, operation_id: OperationId
    ) -> CheckEvidence | None: ...


def assemble_handoff(
    binding: TeammateBinding,
    proposal: ResultProposal,
    *,
    host: HandoffHost,
) -> HandoffResult:
    """Preserve failing checks; only the independent evaluator accepts a task."""
    if not isinstance(proposal, (ReportResultDecision, SubmitHandoffDecision)):
        raise TurnFailure("invalid_handoff_proposal")
    try:
        evidence = host.publication_evidence(binding)
        if not isinstance(evidence, PublicationEvidence):
            raise TurnFailure("publication_evidence_unavailable")
        if host.authorize_handoff(binding, proposal, evidence) is not True:
            raise TurnFailure("handoff_unauthorized")
        ended = evidence.ended_attempt
        if ended.state != "ended" or (
            ended.attempt_id,
            ended.task_id,
            ended.session_id,
            ended.generation,
        ) != (
            binding.attempt.attempt_id,
            binding.task.task_id,
            binding.session.session_id,
            binding.task.current_generation,
        ):
            raise TurnFailure("handoff_attempt_mismatch")
        if len(set(evidence.required_check_ids)) != len(
            evidence.required_check_ids
        ) or set(proposal.args.check_operation_ids) != set(evidence.required_check_ids):
            raise TurnFailure("handoff_check_set_mismatch")
        artifacts = []
        for artifact_id in proposal.args.artifact_ids:
            artifact = host.resolve_candidate(binding, artifact_id)
            if (
                not isinstance(artifact, ArtifactRef)
                or artifact.artifact_id != artifact_id
            ):
                raise TurnFailure("handoff_artifact_unavailable")
            artifacts.append(artifact)
        checks = []
        for operation_id in proposal.args.check_operation_ids:
            check = host.resolve_check(binding, operation_id)
            if (
                not isinstance(check, CheckEvidence)
                or check.operation_id != operation_id
            ):
                raise TurnFailure("handoff_check_unavailable")
            if check.checked_snapshot != evidence.candidate_snapshot:
                raise TurnFailure("handoff_snapshot_mismatch")
            checks.append(check)
        issues = (
            proposal.args.remaining_issues
            if isinstance(proposal, ReportResultDecision)
            else proposal.args.unresolved_issues
        )
        next_action = (
            "Request independent host evaluation of this candidate."
            if isinstance(proposal, ReportResultDecision)
            else proposal.args.proposed_next_action
        )
        return HandoffResult(
            handoff_id=evidence.handoff_id,
            run_id=binding.run.run_id,
            task_id=binding.task.task_id,
            attempt_id=ended.attempt_id,
            generation=ended.generation,
            summary=proposal.args.summary,
            artifact_refs=tuple(artifacts),
            base_snapshot=evidence.base_snapshot,
            changed_files=evidence.changed_files,
            checks=tuple(checks),
            unresolved_issues=issues,
            worker_exit_reason=ended.exit_reason,
            proposed_next_action=next_action,
        )
    except TurnFailure:
        raise
    except Exception:  # noqa: BLE001 - evidence failures never become success.
        raise TurnFailure("handoff_evidence_unavailable") from None
