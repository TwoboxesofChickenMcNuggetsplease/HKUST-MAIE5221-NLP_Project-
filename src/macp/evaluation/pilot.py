"""Freeze comparable pilot conditions and report every planned trial."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from macp.contracts.domain import AttemptId, ContractModel, RunId, Sha256
from macp.evaluation.pipeline import FixedPipelineConfig, PipelineEvidence
from macp.telemetry.summary import RunSummary


class PilotConfig(ContractModel):
    """Host-selected conditions shared by both execution modes."""

    provider: Literal["deepseek", "hkgai", "fake"]
    model: str = Field(min_length=1)
    tools_hash: Sha256
    fixtures_hash: Sha256
    evaluator_hash: Sha256
    sandbox_hash: Sha256
    root_request_budget: int = Field(gt=0)
    root_token_budget: int = Field(gt=0)
    pipeline: FixedPipelineConfig | None = None

    def fingerprint(self) -> str:
        payload = json.dumps(
            self.model_dump(
                mode="json", exclude={"pipeline"} if self.pipeline is None else None
            ),
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class PilotTrial(ContractModel):
    """One planned trial, including missing, interrupted, and cancelled runs.

    The host supplies the root outcome after trusted evaluation. The reporter
    validates provenance but cannot authenticate host observations by itself.
    """

    trial_id: str = Field(min_length=1)
    repetition: int = Field(default=0, ge=0)
    mode: Literal["single", "parent_child", "coder_reviewer"]
    fixture_id: str = Field(min_length=1)
    fixture_hash: Sha256
    config_hash: Sha256
    outcome: Literal[
        "accepted", "rejected", "inconclusive", "interrupted", "cancelled", "not_run"
    ]
    run: RunSummary | None = None
    root_attempt_id: AttemptId | None = None
    reason: str = Field(min_length=1)
    interventions: tuple[str, ...] = ()
    pipeline: PipelineEvidence | None = None

    @property
    def pair_key(self) -> tuple[str, str, int]:
        return self.fixture_id, self.fixture_hash, self.repetition

    @model_validator(mode="after")
    def validate_run(self) -> PilotTrial:
        if self.outcome == "not_run":
            if (
                self.run is not None
                or self.root_attempt_id is not None
                or self.pipeline is not None
            ):
                raise ValueError(
                    "A not-run trial cannot contain executed run evidence."
                )
            return self
        if (
            self.run is None
            or self.fixture_id != self.run.fixture_id
            or self.fixture_hash != self.run.fixture_hash
        ):
            raise ValueError(
                "Executed trials require matching fixture and run evidence."
            )
        root = next(
            (
                item
                for item in self.run.attempts
                if item.attempt_id == self.root_attempt_id
            ),
            None,
        )
        if root is None:
            raise ValueError("The root attempt must be present in the run record.")
        if root.parent_task_id is not None or any(
            item.task_id == root.task_id and item.generation > root.generation
            for item in self.run.attempts
        ):
            raise ValueError(
                "A child or superseded root attempt cannot determine the run outcome."
            )
        task_count = len({item.task_id for item in self.run.attempts})
        if (self.mode == "single" and task_count != 1) or (
            self.mode == "parent_child" and task_count < 2
        ):
            raise ValueError("Recorded task topology does not match the pilot mode.")
        if self.outcome == "accepted" and (
            root.acceptance != "accepted" or not self.run.usage_complete
        ):
            raise ValueError(
                "Accepted pilot trials require root acceptance and complete request accounting."
            )
        return self


class PilotReport(ContractModel):
    config: PilotConfig
    trials: tuple[PilotTrial, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_conditions(self) -> PilotReport:
        seen: set[str] = set()
        runs: set[RunId] = set()
        work_items: set[tuple[str, str]] = set()
        modes: dict[tuple[str, str, int], set[str]] = {}
        for trial in self.trials:
            if trial.mode not in self.execution_modes():
                raise ValueError(
                    "The trial mode does not match the declared comparison."
                )
            if trial.trial_id in seen or trial.config_hash != self.config.fingerprint():
                raise ValueError(
                    "Trials must be unique and use the frozen pilot configuration."
                )
            seen.add(trial.trial_id)
            pair = modes.setdefault(trial.pair_key, set())
            if trial.mode in pair:
                raise ValueError(
                    "A fixture repetition cannot appear twice in the same mode."
                )
            pair.add(trial.mode)
            if trial.run is not None:
                if self.config.pipeline is not None:
                    if trial.pipeline is None:
                        raise ValueError(
                            "Fixed pipeline trials require stage and workspace evidence."
                        )
                    trial.pipeline.validate_run(
                        trial.run,
                        mode=trial.mode,
                        outcome=trial.outcome,
                        config=self.config.pipeline,
                    )
                    item = trial.pipeline.workspace
                    work_item = (item.workspace_id, item.work_item_id)
                    if work_item in work_items:
                        raise ValueError(
                            "Each pilot trial requires its own work item and root budget."
                        )
                    work_items.add(work_item)
                    if (self.config.provider == "fake") == (
                        trial.run.evidence_mode == "live"
                    ):
                        raise ValueError(
                            "Run provenance does not match the fixed pilot provider."
                        )
                elif trial.pipeline is not None:
                    raise ValueError(
                        "Pipeline evidence requires a frozen pipeline configuration."
                    )
                if trial.run.run_id in runs:
                    raise ValueError("A run cannot be reused as an independent trial.")
                runs.add(trial.run.run_id)
                # Unknown token contributors remain unknown in metrics. This sum
                # is only a lower bound for detecting an already-proven overrun.
                if trial.outcome == "accepted" and (
                    len(trial.run.usage) > self.config.root_request_budget
                    or sum(
                        item.total_tokens
                        if item.total_tokens is not None
                        else (item.input_tokens or 0) + (item.output_tokens or 0)
                        for item in trial.run.usage
                    )
                    > self.config.root_token_budget
                ):
                    raise ValueError(
                        "Observed root budget exhaustion cannot be accepted."
                    )
                for usage in trial.run.usage:
                    if (
                        usage.provider != self.config.provider
                        or usage.model != self.config.model
                    ):
                        raise ValueError(
                            "Observed provider/model differs from the frozen configuration."
                        )
        if any(values != set(self.execution_modes()) for values in modes.values()):
            raise ValueError(
                "Every fixture must be scheduled in both modes, including not-run trials."
            )
        return self

    def execution_modes(self) -> tuple[str, str]:
        return (
            "single",
            "coder_reviewer" if self.config.pipeline is not None else "parent_child",
        )

    def metrics(self) -> dict[str, dict[str, object]]:
        result = {}
        for mode in self.execution_modes():
            trials = [item for item in self.trials if item.mode == mode]
            executed = [item for item in trials if item.outcome != "not_run"]
            accepted = sum(item.outcome == "accepted" for item in executed)
            result[mode] = {
                "planned": len(trials),
                "executed": len(executed),
                "not_run": len(trials) - len(executed),
                "accepted": accepted,
                "completion_rate": accepted / len(executed) if executed else None,
                "outcomes": {
                    state: sum(item.outcome == state for item in trials)
                    for state in (
                        "accepted",
                        "rejected",
                        "inconclusive",
                        "interrupted",
                        "cancelled",
                        "not_run",
                    )
                },
            }
        return result

    def markdown(self) -> str:
        lines = [
            "# Descriptive Pilot Report",
            "",
            f"Configuration SHA-256: `{self.config.fingerprint()}`",
            "",
            "Small descriptive pilot; no statistical significance is claimed.",
            "Fixed-team results do not isolate effects of dynamic collaboration, memory or the interface."
            if self.config.pipeline is not None
            else "Generic parent-child comparison; not a fixed Coder-Reviewer experiment.",
            "Fake-provider evidence verifies mechanics only, not model task performance."
            if self.config.provider == "fake"
            else "Live model provenance does not by itself establish real Docker execution.",
            "",
            "## Frozen configuration",
            "",
            "```json",
            self.config.model_dump_json(indent=2),
            "```",
            "",
            "## Metrics",
            "",
            "```json",
            json.dumps(self.metrics(), indent=2),
            "```",
            "",
        ]
        if self.config.pipeline is not None:
            lines.extend([
                "## Matched fixture repetitions",
                "",
                "A pair counts as executed when both arms ran, including failed or cancelled runs.",
                "",
                "```json",
                json.dumps(self.paired_metrics(), indent=2),
                "```",
                "",
            ])
        for trial in self.trials:
            lines.extend(
                [
                    f"## Trial {json.dumps(trial.trial_id)}",
                    "",
                    "```json",
                    trial.model_dump_json(indent=2),
                    "```",
                    "",
                ]
            )
            if trial.pipeline is not None and trial.run is not None:
                lines.extend(
                    [
                        "### Root totals across all stages",
                        "",
                        "```json",
                        json.dumps(trial.pipeline.root_metrics(trial.run), indent=2),
                        "```",
                        "",
                        "### Stage work including retries and failures",
                        "",
                        "```json",
                        json.dumps(trial.pipeline.metrics(trial.run), indent=2),
                        "```",
                        "",
                    ]
                )
        return "\n".join(lines)

    def paired_metrics(self) -> dict[str, object]:
        """Use a common denominator for arms run on the same fixture revision and repetition."""
        grouped: dict[tuple[str, str, int], dict[str, PilotTrial]] = {}
        for trial in self.trials:
            grouped.setdefault(trial.pair_key, {})[trial.mode] = trial

        matched = 0
        accepted = dict.fromkeys(self.execution_modes(), 0)
        pairs = []
        for (fixture, digest, repetition), arms in sorted(grouped.items()):
            if all(trial.run is not None for trial in arms.values()):
                matched += 1
                for mode, trial in arms.items():
                    accepted[mode] += int(trial.outcome == "accepted")
            pairs.append({
                "fixture_id": fixture, "fixture_hash": digest, "repetition": repetition,
                "outcomes": {mode: arms[mode].outcome for mode in self.execution_modes()},
            })
        return {
            "planned_pairs": len(grouped),
            "both_arms_executed": matched,
            "accepted_in_matched_pairs": accepted,
            "completion_rate_in_matched_pairs": {
                mode: count / matched if matched else None for mode, count in accepted.items()
            },
            "pairs": pairs,
        }


def main() -> int:
    """Render validated host-supplied pilot evidence without executing agents."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Host-supplied PilotReport JSON")
    args = parser.parse_args()
    try:
        report = PilotReport.model_validate_json(args.input.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        parser.exit(2, "Cannot validate pilot input; check schema and file access.\n")
    print(report.markdown())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
