"""Evidence requirements for the v1.3 fixed Coder-Reviewer comparison."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from typing import Literal

from pydantic import Field, model_validator

from macp.contracts.domain import (
    ArtifactRef,
    AttemptId,
    ContractModel,
    NonNegativeInt,
    Sha256,
    SnapshotRef,
    TaskId,
)
from macp.contracts.handoff import OperationObservation
from macp.telemetry.summary import RunSummary
from macp.telemetry.workspace import WorkspaceKey

EMPTY_NOTES_HASH = hashlib.sha256(b"[]").hexdigest()


def _summed_seconds(
    durations_ms: Iterable[int | None], *, complete: bool
) -> float | None:
    if not complete:
        return None
    total = 0
    for duration in durations_ms:
        if duration is None:
            return None
        total += duration
    return total / 1000


class FixedPipelineConfig(ContractModel):
    """Freeze note/profile/check snapshots in addition to the common conditions."""

    schema_version: Literal["fixed-coder-reviewer/1"] = "fixed-coder-reviewer/1"
    notes_mode: Literal["empty", "fixed"]
    notes_hash: Sha256
    profiles_hash: Sha256
    required_checks_hash: Sha256
    root_wall_seconds: int = Field(gt=0)
    maximum_rework_cycles: int = Field(default=1, ge=1, le=1)

    @model_validator(mode="after")
    def fixed_notes(self) -> FixedPipelineConfig:
        if self.notes_mode == "empty" and self.notes_hash != EMPTY_NOTES_HASH:
            raise ValueError("Empty notes must use the canonical empty-list hash.")
        return self


class WorkItemTrace(ContractModel):
    workspace_id: WorkspaceKey
    work_item_id: WorkspaceKey
    thread_id: WorkspaceKey
    claim_revision: NonNegativeInt
    input_revision: NonNegativeInt


class PipelineStage(ContractModel):
    """Host-observed stage binding; retries remain separate run attempts."""

    task_id: TaskId
    role: Literal["single", "coordinator", "coder", "reviewer"]
    cycle: NonNegativeInt = Field(le=1)
    notes_hash: Sha256
    input_revision: NonNegativeInt
    input_candidate: SnapshotRef | None = None
    output_candidate: SnapshotRef | None = None


class AttributedOperation(ContractModel):
    task_id: TaskId
    attempt_id: AttemptId
    generation: NonNegativeInt
    observation: OperationObservation


class PipelineEvidence(ContractModel):
    """Complete stage attribution, even for failed runs; never execution authority."""

    workspace: WorkItemTrace
    stages: tuple[PipelineStage, ...] = Field(min_length=1)
    final_candidate: SnapshotRef | None = None
    operations: tuple[AttributedOperation, ...] = ()
    tool_coverage_complete: bool = False
    raw_evidence_refs: tuple[ArtifactRef, ...] = ()

    def validate_run(
        self,
        run: RunSummary,
        *,
        mode: str,
        outcome: str,
        config: FixedPipelineConfig,
    ) -> None:
        expected = (
            [("single", 0)]
            if mode == "single"
            else [
                ("coordinator", 0),
                ("coder", 0),
                ("reviewer", 0),
                ("coder", 1),
                ("reviewer", 1),
            ]
        )
        observed = [(item.role, item.cycle) for item in self.stages]
        if observed != expected[: len(observed)] or len(observed) > len(expected):
            raise ValueError(
                "Stages must follow the fixed pipeline with at most one rework pair."
            )
        stage_ids = {item.task_id for item in self.stages}
        if len(stage_ids) != len(self.stages) or stage_ids != {
            item.task_id for item in run.attempts
        }:
            raise ValueError(
                "Every recorded task must belong to exactly one pipeline stage."
            )
        root = self.stages[0].task_id
        attempts = {item.attempt_id: item for item in run.attempts}
        generations = set()
        for attempt in run.attempts:
            if attempt.parent_task_id != (None if attempt.task_id == root else root):
                raise ValueError(
                    "All pipeline stages must share the same depth-one root."
                )
            key = (attempt.task_id, attempt.generation)
            if key in generations:
                raise ValueError(
                    "Each task generation must have exactly one recorded attempt."
                )
            generations.add(key)
        if any(item.notes_hash != config.notes_hash for item in self.stages):
            raise ValueError("Every stage must use the frozen note snapshot.")
        if any(
            item.input_revision > self.workspace.input_revision for item in self.stages
        ):
            raise ValueError("Stages cannot consume a future input revision.")
        if len({item.artifact_id for item in self.raw_evidence_refs}) != len(
            self.raw_evidence_refs
        ):
            raise ValueError("Raw evidence references cannot be duplicated.")
        latest = {
            task: max(
                (item for item in run.attempts if item.task_id == task),
                key=lambda item: item.generation,
            )
            for task in stage_ids
        }
        candidate = None
        for stage in self.stages:
            if stage.role == "reviewer":
                if stage.output_candidate is not None:
                    raise ValueError("A reviewer cannot replace the coding candidate.")
                if (
                    stage.input_candidate is not None
                    and stage.input_candidate != candidate
                ):
                    raise ValueError(
                        "Review must refer to the preceding coding candidate."
                    )
            elif stage.role in {"single", "coder"}:
                if stage.cycle == 1 and stage.input_candidate != candidate:
                    raise ValueError("Rework must start from the preceding candidate.")
                candidate = stage.output_candidate
            elif (
                stage.input_candidate is not None or stage.output_candidate is not None
            ):
                raise ValueError(
                    "The coordinator stage cannot masquerade as a coding stage."
                )
        operations = {}
        for item in self.operations:
            attempt = attempts.get(item.attempt_id)
            if attempt is None or (item.task_id, item.generation) != (
                attempt.task_id,
                attempt.generation,
            ):
                raise ValueError(
                    "Tool observations must belong to recorded run attempts."
                )
            key = item.observation.operation_id
            if key in operations:
                raise ValueError("A tool operation cannot be counted twice.")
            operations[key] = item
        checked_snapshots: dict[str, SnapshotRef] = {}
        for attempt in run.attempts:
            if attempt.handoff is None:
                continue
            for check in attempt.handoff.checks:
                snapshot = checked_snapshots.setdefault(
                    check.operation_id, check.checked_snapshot
                )
                if snapshot != check.checked_snapshot:
                    raise ValueError(
                        "A check operation cannot refer to multiple snapshots."
                    )
                if self.tool_coverage_complete:
                    observed_check = OperationObservation.model_validate(
                        check.model_dump(exclude={"checked_snapshot"})
                    )
                    recorded = operations.get(check.operation_id)
                    if recorded is None or recorded.observation != observed_check:
                        raise ValueError(
                            "Complete tool coverage must include every captured check."
                        )
        if outcome != "accepted":
            return
        if len(self.stages) not in ((1,) if mode == "single" else (3, 5)):
            raise ValueError(
                "Accepted pipelines require a completed coding and review pair."
            )
        if candidate is None or self.final_candidate != candidate:
            raise ValueError(
                "Accepted pipelines require the exact final coding candidate."
            )
        final_stages = (
            self.stages if mode == "single" else (self.stages[0], *self.stages[-2:])
        )
        if any(
            item.input_revision != self.workspace.input_revision
            for item in final_stages
        ):
            raise ValueError(
                "Final coding, review and root evaluation must use current input."
            )
        if not self.raw_evidence_refs:
            raise ValueError(
                "Accepted pipelines require immutable raw evidence references."
            )
        if (
            not self.tool_coverage_complete
            or run.elapsed_seconds > config.root_wall_seconds
        ):
            raise ValueError(
                "Acceptance requires complete tool coverage within the root deadline."
            )
        for stage in self.stages:
            attempt = latest[stage.task_id]
            if (
                not attempt.schema_valid
                or attempt.worker_exit_reason != "completed"
                or attempt.handoff is None
            ):
                raise ValueError(
                    "Accepted pipelines require completed, evidence-linked stages."
                )
            if not attempt.handoff.artifact_refs:
                raise ValueError(
                    "Each completed stage requires an immutable output artifact."
                )
            if stage.role == "reviewer" and stage.input_candidate is None:
                raise ValueError("A completed review must identify its candidate.")
            if stage.role != "coordinator" and not any(
                item.attempt_id == attempt.attempt_id for item in run.usage
            ):
                raise ValueError(
                    "Completed agent stages require observed model requests for the completing attempt."
                )
            if stage in final_stages and stage.role != "reviewer":
                if (
                    stage.role in {"coder", "single"}
                    and attempt.acceptance != "accepted"
                ):
                    raise ValueError(
                        "An accepted trial requires an accepted final coding verdict."
                    )
                if not any(
                    operations[check.operation_id].attempt_id == attempt.attempt_id
                    for check in attempt.handoff.checks
                ):
                    raise ValueError(
                        "Each completing verifier must cite its own candidate check."
                    )
            if stage.role in {"single", "coder"}:
                if stage.output_candidate is None or not attempt.handoff.checks:
                    raise ValueError(
                        "Completed coding stages require candidate-bound checks."
                    )
                if any(
                    check.checked_snapshot != stage.output_candidate
                    for check in attempt.handoff.checks
                ):
                    raise ValueError(
                        "Coding checks must inspect the published stage candidate."
                    )
        root_handoff = latest[root].handoff
        if root_handoff is None or any(
            check.checked_snapshot != candidate for check in root_handoff.checks
        ):
            raise ValueError("Final root checks must inspect the final candidate.")

    def root_metrics(self, run: RunSummary) -> dict[str, object]:
        """Report the whole trial, counting each physical request and operation once."""
        return {
            **run.metrics(),
            "retry_attempts": len(run.attempts) - len(self.stages),
            "model_seconds": _summed_seconds(
                (request.duration_ms for request in run.usage),
                complete=run.usage_complete,
            ),
            "observed_tool_calls": len(self.operations),
            "tool_coverage_complete": self.tool_coverage_complete,
            "tool_seconds": _summed_seconds(
                (item.observation.duration_ms for item in self.operations),
                complete=self.tool_coverage_complete,
            ),
        }

    def metrics(self, run: RunSummary) -> list[dict[str, object]]:
        """Sum recorded work by stage; these sums are not root wall time."""
        rows = []
        for stage in self.stages:
            attempts = [item for item in run.attempts if item.task_id == stage.task_id]
            usage = [item for item in run.usage if item.task_id == stage.task_id]
            operations = [
                item.observation
                for item in self.operations
                if item.task_id == stage.task_id
            ]
            tokens_known = (
                run.usage_complete
                and bool(usage)
                and all(item.total_tokens is not None for item in usage)
            )
            costs_known = (
                run.usage_complete
                and bool(usage)
                and all(item.actual_cost is not None for item in usage)
            )
            currencies = {item.currency for item in usage}
            costs_known = costs_known and len(currencies) == 1
            rows.append(
                {
                    "role": stage.role,
                    "cycle": stage.cycle,
                    "task_id": stage.task_id,
                    "attempts": len(attempts),
                    "retry_attempts": len(attempts) - 1,
                    "summed_attempt_seconds": sum(
                        item.elapsed_seconds for item in attempts
                    ),
                    "observed_model_calls": len(usage),
                    "model_seconds": _summed_seconds(
                        (item.duration_ms for item in usage),
                        complete=run.usage_complete,
                    ),
                    "observed_tool_calls": len(operations),
                    "tool_seconds": _summed_seconds(
                        (item.duration_ms for item in operations),
                        complete=self.tool_coverage_complete,
                    ),
                    "total_tokens": sum(item.total_tokens for item in usage)
                    if tokens_known
                    else None,
                    "actual_cost": str(sum(item.actual_cost for item in usage))
                    if costs_known
                    else None,
                    "currency": next(iter(currencies)) if costs_known else None,
                }
            )
        return rows
