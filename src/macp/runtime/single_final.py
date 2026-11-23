"""Read a single worker's independent host verdict from its own captured check.

The root is the coder, so the coding check and root check are the same physical
operation. No second command, model request, stage or worker exit is invented.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from macp.contracts.handoff import HandoffResult, OperationObservation
from macp.contracts.ports import OperationReceipt
from macp.runtime.evidence import CodingStageRecord

if TYPE_CHECKING:
    from macp.runtime.engine import RuntimeAdmission
    from macp.runtime.fixture_final import RootFinalRecord


def single_final_record(
    graph: RuntimeAdmission,
    stage: CodingStageRecord,
    handoff: HandoffResult,
    operation: OperationReceipt | None,
) -> RootFinalRecord | None:
    """Project already authorized, host-scored evidence; missing is not a pass."""
    from macp.runtime.fixture_final import RootFinalRecord

    origin = stage.check_origin
    if (
        not graph.single_root
        or origin is None
        or operation is None
        or not operation.job_id
        or operation.state not in {"completed", "failed"}
        or operation.result is None
        or len(handoff.checks) != 1
        or len(stage.artifact_refs) != 1
        or stage.artifact_refs != handoff.artifact_refs
        or stage.handoff_id != handoff.handoff_id
        or (stage.run_id, stage.task_id, stage.attempt_id, stage.generation)
        != (
            graph.run.run_id,
            graph.task.task_id,
            graph.attempt.attempt_id,
            graph.attempt.generation,
        )
        or (
            operation.fence.task_id,
            operation.fence.attempt_id,
            operation.fence.generation,
        )
        != (stage.task_id, stage.attempt_id, stage.generation)
    ):
        return None
    check = handoff.checks[0]
    observed = OperationObservation.model_validate(
        check.model_dump(exclude={"checked_snapshot"})
    )
    if (
        check.checked_snapshot != stage.candidate_snapshot
        or observed != operation.result
        or stage.required_check_ids != (check.operation_id,)
        or operation.identity.operation_id != check.operation_id
    ):
        return None
    checked = (
        observed.exit_code in {0, 1}
        and observed.timed_out is False
        and observed.error_code is None
        and not observed.artifact_ids
        and observed.ok is (observed.exit_code == 0)
    )
    verdict = ("passed" if observed.ok else "failed") if checked else "inconclusive"
    if verdict == "passed" and stage.verdict != "accepted":
        # The check alone does not override incomplete worker or host evidence.
        return None
    reason, validation = (
        ("synthetic_root_observation", "not_accepted")
        if origin.backend == "test_double"
        else {
            "passed": ("root_check_passed", "accepted"),
            "failed": ("root_check_failed", "rejected"),
            "inconclusive": ("root_check_incomplete", "inconclusive"),
        }[verdict]
    )
    return RootFinalRecord(
        operation_id=check.operation_id,
        job_id=operation.job_id,
        run_id=stage.run_id,
        task_id=stage.task_id,
        attempt_id=stage.attempt_id,
        generation=stage.generation,
        source_report_operation_id=stage.report_operation_id,
        handoff_id=stage.handoff_id,
        candidate_snapshot=stage.candidate_snapshot,
        artifact_refs=stage.artifact_refs,
        source_claim_revision=stage.source_claim_revision,
        source_input_revision=stage.source_input_revision,
        verdict=verdict,
        reason_code=reason,
        check_origin=origin,
        observation=observed,
        root_final_validation=validation,
    )
