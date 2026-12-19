"""Candidate-bound review and a pure plan for at most one same-root revision."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from pydantic import Field, model_validator

from macp.adapters.provider_usage import RequestIdentity, TurnFailure
from macp.agents.decisions import DecisionValidator
from macp.contracts.decisions import (
    ReportResultArgs,
    ReportResultDecision,
    SubmitHandoffDecision,
    TurnDecision,
)
from macp.contracts.domain import (
    ArtifactRef,
    ContractModel,
    NonNegativeInt,
    OperationId,
    SnapshotRef,
)
from macp.contracts.handoff import HandoffResult
from macp.workspace.teammates import TeammateBinding


def _scope(binding: TeammateBinding) -> tuple[str, str, str, int]:
    source = binding.source
    return (
        source.workspace_id,
        source.work_item_id,
        source.thread_id,
        source.claim_revision,
    )


def _execution_ids(binding: TeammateBinding) -> frozenset[str]:
    return frozenset(
        (
            binding.task.task_id,
            binding.attempt.attempt_id,
            binding.session.session_id,
            binding.session.agent_id,
            binding.grant.grant_id,
        )
    )


class ReviewPair(ContractModel):
    """Host-admitted sibling children; admission does not release the Reviewer."""

    coder: TeammateBinding
    reviewer: TeammateBinding

    @model_validator(mode="after")
    def _check_pair(self) -> ReviewPair:
        coder, reviewer = self.coder, self.reviewer
        if (
            coder.teammate.role != "coder"
            or reviewer.teammate.role != "reviewer"
            or coder.run != reviewer.run
            or _scope(coder) != _scope(reviewer)
            or coder.session.parent_agent_id != reviewer.session.parent_agent_id
            or _execution_ids(coder) & _execution_ids(reviewer)
            or reviewer.grant.writable_resources
            or reviewer.grant.tool_capabilities
            or set(reviewer.grant.readable_resources)
            & set(coder.grant.writable_resources)
        ):
            raise ValueError(
                "Review requires fresh, read-only sibling execution under one root."
            )
        return self


class ReviewEvidence(ContractModel):
    """The host binds accepted Coder handoff, exact target, snapshot, and required checks.

    Construct this only from persisted evidence, not from the model's proposal
    alone. The host still checks current access and receipt status at dispatch.
    """

    pair: ReviewPair
    input_revision: NonNegativeInt
    handoff_proposal: SubmitHandoffDecision
    handoff: HandoffResult
    snapshot: SnapshotRef
    required_check_ids: tuple[OperationId, ...] = Field(min_length=1, max_length=8)

    @property
    def candidate(self) -> ArtifactRef:
        return self.handoff.artifact_refs[0]

    @model_validator(mode="after")
    def _check_evidence(self) -> ReviewEvidence:
        coder, reviewer = self.pair.coder, self.pair.reviewer
        handoff, args = self.handoff, self.handoff_proposal.args
        artifact_ids = tuple(ref.artifact_id for ref in handoff.artifact_refs)
        check_ids = frozenset(self.required_check_ids)
        if (
            (handoff.run_id, handoff.task_id, handoff.attempt_id, handoff.generation)
            != (
                coder.run.run_id,
                coder.task.task_id,
                coder.attempt.attempt_id,
                coder.attempt.generation,
            )
            or (args.target_task_id, args.target_agent_id)
            != (reviewer.task.task_id, reviewer.session.agent_id)
            or len(artifact_ids) != 1
            or artifact_ids != args.artifact_ids
            or artifact_ids != reviewer.source.input_artifact_ids
            or len(check_ids) != len(self.required_check_ids)
            or check_ids != frozenset(args.check_operation_ids)
            or check_ids != frozenset(check.operation_id for check in handoff.checks)
            or any(check.checked_snapshot != self.snapshot for check in handoff.checks)
            or self.input_revision
            < max(coder.source.input_revision, reviewer.source.input_revision)
        ):
            raise ValueError(
                "The handoff, target, candidate, checks, and review revision must agree."
            )
        return self


def _bound_report(decision: TurnDecision, evidence: ReviewEvidence) -> bool:
    if not isinstance(decision, ReportResultDecision):
        return False
    args = decision.args
    return (
        args.artifact_ids == (evidence.candidate.artifact_id,)
        and set(args.check_operation_ids) == set(evidence.required_check_ids)
        and len(args.summary) <= 1024
        and len(args.remaining_issues) <= 8
        and all(issue.strip() and len(issue) <= 512 for issue in args.remaining_issues)
        and (args.claimed_outcome != "partial" or bool(args.remaining_issues))
        and (args.claimed_outcome != "completed" or not args.remaining_issues)
    )


class ReviewDecisionValidator(DecisionValidator):
    """Keep the frozen parser and policy; further narrow this worker to one report."""

    def __init__(self, validator: DecisionValidator, evidence: ReviewEvidence) -> None:
        context = validator.context
        refs = frozenset((evidence.candidate.artifact_id, *evidence.required_check_ids))
        if not refs.issubset(validator.visible_reference_ids):
            raise TurnFailure("review_reference_scope_mismatch")
        authorize = context.authorize

        def authorize_report(decision: TurnDecision) -> bool:
            return (
                _bound_report(decision, evidence)
                and authorize is not None
                and authorize(decision) is True
            )

        super().__init__(
            context=replace(
                context,
                known_profile_ids=frozenset(),
                known_reference_ids=refs,
                known_capabilities=frozenset(),
                tool_argument_models={},
                tool_reference_validators={},
                authorize=authorize_report,
            ),
            visible_reference_ids=refs,
            max_response_bytes=validator.max_response_bytes,
        )

    @property
    def allowed_kinds(self) -> frozenset[str]:
        return super().allowed_kinds & {"report_result"}


class ReviewReport(ContractModel):
    """Advisory report tied to the exact reviewed evidence and Reviewer request."""

    evidence: ReviewEvidence
    decision: ReportResultDecision
    request: RequestIdentity

    @model_validator(mode="after")
    def _check_report(self) -> ReviewReport:
        reviewer, req = self.evidence.pair.reviewer, self.request
        if (
            req.run_id,
            req.task_id,
            req.attempt_id,
            req.session_id,
            req.agent_id,
            req.generation,
        ) != (
            reviewer.run.run_id,
            reviewer.task.task_id,
            reviewer.attempt.attempt_id,
            reviewer.session.session_id,
            reviewer.session.agent_id,
            reviewer.attempt.generation,
        ) or not _bound_report(self.decision, self.evidence):
            raise ValueError(
                "Review report must cite only the bound candidate and captured checks."
            )
        return self


def require_current_review(
    evidence: ReviewEvidence, current_input_revision: int
) -> None:
    if (
        type(current_input_revision) is not int
        or current_input_revision != evidence.input_revision
    ):
        raise TurnFailure("stale_review_input_revision")


class RevisionPair(ContractModel):
    requested_by: ReviewReport
    pair: ReviewPair

    @model_validator(mode="after")
    def _check_revision(self) -> RevisionPair:
        prior = self.requested_by.evidence
        if self.requested_by.decision.args.claimed_outcome != "partial":
            raise ValueError("Only a bound request for changes permits rework.")
        for old, new in (
            (prior.pair.coder, self.pair.coder),
            (prior.pair.reviewer, self.pair.reviewer),
        ):
            if (
                old.run != new.run
                or old.teammate != new.teammate
                or old.session.parent_agent_id != new.session.parent_agent_id
                or _scope(old) != _scope(new)
                or new.source.input_revision != prior.input_revision
                or (
                    _execution_ids(prior.pair.coder)
                    | _execution_ids(prior.pair.reviewer)
                )
                & _execution_ids(new)
            ):
                raise ValueError(
                    "Rework needs fresh children without changing root limits or claim."
                )
        return self


class ReviewPlan(ContractModel):
    """Persist transitions under the host's existing work-item claim and root ledger."""

    initial: ReviewPair
    revision: RevisionPair | None = None

    @model_validator(mode="after")
    def _check_history(self) -> ReviewPlan:
        if (
            self.revision is not None
            and self.revision.requested_by.evidence.pair != self.initial
        ):
            raise ValueError("Rework must follow the initial pair's review.")
        return self

    def with_revision(
        self,
        report: ReviewReport,
        pair: ReviewPair,
        *,
        current_input_revision: int,
        current_candidate: ArtifactRef,
    ) -> ReviewPlan:
        """Produce a transition for atomic host persistence, without dispatching."""
        if self.revision is not None:
            raise TurnFailure("review_revision_limit")
        require_current_review(report.evidence, current_input_revision)
        if current_candidate != report.evidence.candidate:
            raise TurnFailure("stale_review_candidate")
        if (
            pair.coder.run.state != "active"
            or pair.coder.run.wall_deadline_at <= datetime.now(UTC)
        ):
            raise TurnFailure("review_root_not_active")
        try:
            return self.model_copy(
                update={"revision": RevisionPair(requested_by=report, pair=pair)}
            )
        except ValueError:
            raise TurnFailure("review_revision_not_admissible") from None


def synthesize_report(
    evidence: ReviewEvidence,
    review: ReviewReport | None,
    *,
    current_input_revision: int,
    current_candidate: ArtifactRef,
) -> ReportResultDecision:
    """Cite captured evidence without issuing a trusted verdict or accepting delivery."""
    require_current_review(evidence, current_input_revision)
    if current_candidate != evidence.candidate:
        raise TurnFailure("stale_review_candidate")
    if review is not None and review.evidence != evidence:
        raise TurnFailure("review_report_evidence_mismatch")
    issues = list(review.decision.args.remaining_issues if review else ())
    checks_passed = all(
        check.ok and check.exit_code == 0 and check.timed_out is False
        for check in evidence.handoff.checks
    )
    if not checks_passed:
        issues.append("Required check evidence is failing or incomplete.")
    if evidence.handoff.worker_exit_reason != "completed":
        issues.append("Coder did not complete the bound attempt.")
    if review is None:
        issues.append("A bound Reviewer report is unavailable.")
    review_outcome = review.decision.args.claimed_outcome if review else "partial"
    if not checks_passed or evidence.handoff.worker_exit_reason != "completed":
        review_outcome = "failed"
    return ReportResultDecision(
        kind="report_result",
        args=ReportResultArgs(
            artifact_ids=(evidence.candidate.artifact_id,),
            check_operation_ids=evidence.required_check_ids,
            summary=(
                f"Candidate {evidence.candidate.content_hash}; snapshot {evidence.snapshot.content_hash}; "
                f"handoff {evidence.handoff.handoff_id}; input revision {evidence.input_revision}. "
                "Advisory synthesis; independent checks and human acceptance still apply. "
                + (f"Reviewer: {review.decision.args.summary}" if review else "")
            ),
            claimed_outcome=review_outcome,
            remaining_issues=tuple(issues),
        ),
    )
