"""Validated run evidence and plain-text exports for Week 2 integration."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from macp.contracts.domain import (
    AgentId,
    AttemptExitReason,
    AttemptId,
    ContractModel,
    NonNegativeInt,
    RunId,
    Sha256,
    TaskId,
    Usage,
)
from macp.contracts.handoff import HandoffResult


class AttemptSummary(ContractModel):
    """Retain failed and partial attempts independently of worker claims."""

    task_id: TaskId
    parent_task_id: TaskId | None = None
    attempt_id: AttemptId
    agent_id: AgentId
    generation: NonNegativeInt
    worker_exit_reason: AttemptExitReason
    schema_valid: bool
    acceptance: Literal["accepted", "rejected", "inconclusive"]
    elapsed_seconds: float = Field(ge=0, allow_inf_nan=False)
    failures: tuple[str, ...] = ()
    handoff: HandoffResult | None = None

    @model_validator(mode="after")
    def validate_handoff(self) -> AttemptSummary:
        if self.acceptance == "accepted" and (
            not self.schema_valid or self.handoff is None
        ):
            raise ValueError("Accepted attempts require a valid schema and a handoff.")
        if self.acceptance == "accepted" and self.handoff is not None:
            if not self.handoff.artifact_refs or not self.handoff.checks:
                raise ValueError(
                    "Accepted attempts require artifact and check evidence."
                )
            if any(
                not check.ok
                or check.error_code is not None
                or check.exit_code != 0
                or check.timed_out is not False
                or check.duration_ms is None
                for check in self.handoff.checks
            ):
                raise ValueError(
                    "Accepted attempts cannot contain failed or incomplete checks."
                )
        if self.handoff is not None and (
            self.handoff.task_id != self.task_id
            or self.handoff.attempt_id != self.attempt_id
            or self.handoff.generation != self.generation
            or self.handoff.worker_exit_reason != self.worker_exit_reason
        ):
            raise ValueError("Handoff attribution must match its attempt.")
        return self


class RunSummary(ContractModel):
    """A host-supplied snapshot; validation does not establish evidence authority."""

    run_id: RunId
    fixture_id: str = Field(min_length=1)
    fixture_hash: Sha256
    evidence_mode: Literal["deterministic", "sandbox", "live"]
    elapsed_seconds: float = Field(ge=0, allow_inf_nan=False)
    attempts: tuple[AttemptSummary, ...] = Field(min_length=1)
    usage: tuple[Usage, ...] = ()
    usage_complete: bool = False

    @model_validator(mode="after")
    def validate_attribution(self) -> RunSummary:
        attempts = {item.attempt_id: item for item in self.attempts}
        if len(attempts) != len(self.attempts):
            raise ValueError("Attempt identities cannot be duplicated.")
        parents: dict[str, str | None] = {}
        for attempt in self.attempts:
            if (
                attempt.task_id in parents
                and parents[attempt.task_id] != attempt.parent_task_id
            ):
                raise ValueError("A task cannot change its parent between attempts.")
            parents[attempt.task_id] = attempt.parent_task_id
        if sum(parent is None for parent in parents.values()) != 1:
            raise ValueError("Run evidence must contain exactly one root task.")
        for task_id in parents:
            visited: set[str] = set()
            current: str | None = task_id
            while current is not None:
                if current in visited or current not in parents:
                    raise ValueError(
                        "Task ancestry must be acyclic and entirely recorded."
                    )
                visited.add(current)
                current = parents[current]
        for attempt in self.attempts:
            if attempt.handoff is not None and attempt.handoff.run_id != self.run_id:
                raise ValueError("Handoff belongs to another run.")
        requests: set[tuple[str, int]] = set()
        usage_ids: set[str] = set()
        for item in self.usage:
            owner = attempts.get(item.attempt_id)
            if (
                owner is None
                or item.run_id != self.run_id
                or (item.task_id, item.agent_id, item.generation)
                != (owner.task_id, owner.agent_id, owner.generation)
            ):
                raise ValueError("Usage must belong to a recorded attempt in this run.")
            key = (item.request_id, item.request_attempt_index)
            if key in requests or item.usage_id in usage_ids:
                raise ValueError("Physical request attempts cannot be counted twice.")
            requests.add(key)
            usage_ids.add(item.usage_id)
            if (self.evidence_mode == "live") == (item.provider == "fake"):
                raise ValueError(
                    "Provider provenance does not match the evidence mode."
                )
        return self

    def metrics(self) -> dict[str, object]:
        """Unknown contributors keep aggregates unknown, including empty usage."""
        tokens = [item.total_tokens for item in self.usage]
        costs = [item.actual_cost for item in self.usage]
        currencies = {item.currency for item in self.usage}
        complete = self.usage_complete and bool(self.usage)
        cost_known = (
            complete
            and all(value is not None for value in costs)
            and len(currencies) == 1
        )
        return {
            "attempt_count": len(self.attempts),
            "task_count": len({item.task_id for item in self.attempts}),
            "accepted_attempt_rate": sum(
                item.acceptance == "accepted" for item in self.attempts
            )
            / len(self.attempts),
            "elapsed_seconds": self.elapsed_seconds,
            "observed_request_attempts": len(self.usage),
            "usage_complete": self.usage_complete,
            "total_tokens": sum(tokens)
            if complete and all(value is not None for value in tokens)
            else None,
            "actual_cost": str(sum(costs)) if cost_known else None,
            "currency": next(iter(currencies)) if cost_known else None,
        }


def export_run(summary: RunSummary, output_root: Path) -> Path:
    """Write a fresh run directory; refuse overwrite and preserve host records.

    output_root is a host-selected authorized export directory, never model input.
    Export errors propagate to the caller rather than reporting a successful save.
    """
    directory = output_root.resolve() / summary.run_id
    directory.mkdir(parents=True, exist_ok=False)
    payload = {"summary": summary.model_dump(mode="json"), "metrics": summary.metrics()}
    files = {
        "summary.json": json.dumps(payload, indent=2).encode("utf-8"),
        "handoff.md": render_handoff(summary).encode("utf-8"),
    }
    for name, content in files.items():
        with (directory / name).open("xb") as stream:
            stream.write(content)
    # This marker is written last. Readers reject incomplete or corrupt bundles.
    marker = {
        "schema_version": 1,
        "run_id": summary.run_id,
        "sha256": {
            name: hashlib.sha256(content).hexdigest() for name, content in files.items()
        },
    }
    with (directory / "complete.json").open("x", encoding="utf-8") as stream:
        json.dump(marker, stream, indent=2)
    return directory


def render_handoff(summary: RunSummary) -> str:
    """Render only the recorded evidence, including partial and failed attempts."""
    lines = [
        "# Run Evidence",
        "",
        f"Run: `{summary.run_id}`",
        f"Fixture: `{summary.fixture_id}`",
        f"Fixture SHA-256: `{summary.fixture_hash}`",
        f"Evidence mode: {summary.evidence_mode}",
        "",
    ]
    for attempt in summary.attempts:
        lines.extend(
            [
                f"## Attempt `{attempt.attempt_id}`",
                f"Task: `{attempt.task_id}`",
                f"Parent task: {attempt.parent_task_id or 'root'}",
                f"Agent: `{attempt.agent_id}`",
                f"Generation: {attempt.generation}",
                f"Worker exit: {attempt.worker_exit_reason}",
                f"Schema valid: {attempt.schema_valid}",
                f"Trusted acceptance: {attempt.acceptance}",
                f"Elapsed seconds: {attempt.elapsed_seconds}",
                f"Failures: {json.dumps(attempt.failures)}",
                "",
            ]
        )
        if attempt.handoff is not None:
            lines.extend(
                [
                    "### Handoff record",
                    "",
                    "```json",
                    attempt.handoff.model_dump_json(indent=2),
                    "```",
                    "",
                ]
            )
    lines.extend(
        [
            "## Metrics",
            "",
            "```json",
            json.dumps(summary.metrics(), indent=2),
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def load_run_export(directory: Path) -> RunSummary:
    """Check bundle completeness, byte integrity and derived metrics.

    Hashes detect accidental corruption, not malicious replacement of an entire
    bundle. The caller must obtain the directory from a trusted host evidence store.
    """
    if directory.is_symlink():
        raise ValueError("Evidence directories cannot be symbolic links.")
    names = ("complete.json", "summary.json", "handoff.md")
    for name in names:
        path = directory / name
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_size > 32 * 1024 * 1024
        ):
            raise ValueError(
                "Evidence files must be present, regular, and at most 32 MiB."
            )
    marker = json.loads((directory / "complete.json").read_text(encoding="utf-8"))
    if (
        not isinstance(marker, dict)
        or set(marker) != {"schema_version", "run_id", "sha256"}
        or type(marker["schema_version"]) is not int
        or marker["schema_version"] != 1
    ):
        raise ValueError("Unknown evidence bundle schema.")
    if not isinstance(marker["sha256"], dict) or set(marker["sha256"]) != {
        "summary.json",
        "handoff.md",
    }:
        raise ValueError("Evidence bundle must contain the exact required file hashes.")
    files = {name: (directory / name).read_bytes() for name in names[1:]}
    for name, content in files.items():
        if hashlib.sha256(content).hexdigest() != marker["sha256"][name]:
            raise ValueError("Evidence file hash mismatch.")
    payload = json.loads(files["summary.json"])
    if not isinstance(payload, dict) or set(payload) != {"summary", "metrics"}:
        raise ValueError("Unexpected exported summary fields.")
    summary = RunSummary.model_validate_json(json.dumps(payload["summary"]))
    if summary.run_id != marker["run_id"] or summary.run_id != directory.name:
        raise ValueError("Evidence directory and record identities do not match.")
    if payload["metrics"] != summary.metrics() or files["handoff.md"].decode(
        "utf-8"
    ) != render_handoff(summary):
        raise ValueError(
            "Exported metrics or handoff do not match recorded observations."
        )
    return summary
