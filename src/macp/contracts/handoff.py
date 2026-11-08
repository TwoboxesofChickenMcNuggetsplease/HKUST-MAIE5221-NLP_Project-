"""Host-verified handoffs and captured operation evidence, distinct from claims."""

from __future__ import annotations

from pydantic import model_validator

from macp.contracts.domain import (
    ArtifactId,
    ArtifactRef,
    AttemptExitReason,
    AttemptId,
    BoundedText,
    HandoffId,
    HostRecord,
    NonEmptyText,
    NonNegativeInt,
    OperationId,
    RelativePath,
    RunId,
    SnapshotRef,
    TaskId,
    VersionId,
)


class OperationObservation(HostRecord):
    """Facts captured by a trusted tool broker, never accepted as model facts.

    An operation completing successfully does not establish test acceptance.
    Unavailable streams and measurements remain null; an observed empty stream
    is an empty string. References require separate storage and scope checks.
    """

    operation_id: OperationId
    ok: bool
    error_code: VersionId | None
    stdout: BoundedText | None
    stderr: BoundedText | None
    exit_code: int | None
    timed_out: bool | None
    duration_ms: NonNegativeInt | None
    artifact_ids: tuple[ArtifactId, ...] = ()
    safe_summary: BoundedText = ""

    @model_validator(mode="after")
    def check_observation_consistency(self) -> OperationObservation:
        if self.timed_out is True and self.ok:
            raise ValueError("A timed-out operation cannot be reported as successful.")
        if self.ok and self.exit_code not in (None, 0):
            raise ValueError("A nonzero exit code cannot be reported as successful.")
        if self.ok and self.error_code is not None:
            raise ValueError("A successful operation cannot carry an error code.")
        if len(self.artifact_ids) != len(set(self.artifact_ids)):
            raise ValueError("Observed artifact identifiers cannot contain duplicates.")
        return self


class CheckEvidence(OperationObservation):
    """A host-captured check result bound to the exact snapshot it inspected.

    The evaluator resolves operation_id against its durable result and checks
    checked_snapshot against the candidate artifact. A model's claimed pass is
    not a permitted substitute for either observation.
    """

    checked_snapshot: SnapshotRef


class HandoffResult(HostRecord):
    """A host-published result assembled from claims and verified references.

    Only summary, unresolved_issues, and proposed_next_action originate as model
    narrative. The host binds identities, generation, baseline, actual changes,
    immutable artifact references, captured checks, and worker exit reason.
    Publication requires current authority and generation. Trusted acceptance
    remains a separate evaluator decision; completed is only a worker exit.
    """

    handoff_id: HandoffId
    run_id: RunId
    task_id: TaskId
    attempt_id: AttemptId
    generation: NonNegativeInt
    summary: BoundedText
    artifact_refs: tuple[ArtifactRef, ...]
    base_snapshot: SnapshotRef
    changed_files: tuple[RelativePath, ...]
    checks: tuple[CheckEvidence, ...]
    unresolved_issues: tuple[NonEmptyText, ...]
    worker_exit_reason: AttemptExitReason
    proposed_next_action: NonEmptyText

    @model_validator(mode="after")
    def check_unique_evidence(self) -> HandoffResult:
        identities = tuple(ref.artifact_id for ref in self.artifact_refs)
        if len(identities) != len(set(identities)):
            raise ValueError("A handoff cannot repeat an artifact identifier.")
        operations = tuple(check.operation_id for check in self.checks)
        if len(operations) != len(set(operations)):
            raise ValueError("A handoff cannot repeat a check operation.")
        if len(self.changed_files) != len(set(self.changed_files)):
            raise ValueError("Changed file paths cannot contain duplicates.")
        return self


__all__ = ["CheckEvidence", "HandoffResult", "OperationObservation"]
