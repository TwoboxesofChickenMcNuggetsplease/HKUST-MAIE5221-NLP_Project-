"""Data structures for telemetry reported by runtime components."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from macp.contracts.domain import Usage
from macp.contracts.handoff import OperationObservation


def export_observations(
    tools: tuple[OperationObservation, ...], usage: tuple[Usage, ...],
) -> dict[str, Any]:
    """Export A's validated records without inventing missing usage or totals.

    Request identities and fake/provider provenance remain attached to each
    observation. No aggregate is presented as complete when contributors are unknown.
    """
    return {
        "tools": [item.model_dump(mode="json") for item in tools],
        "usage": [item.model_dump(mode="json") for item in usage],
    }


@dataclass(frozen=True)
class ToolObservation:
    """An actual tool result, with unavailable fields represented as null."""

    operation_id: str
    exit_code: int | None
    duration_ms: int | None
    timed_out: bool


@dataclass
class RunTelemetry:
    """Aggregate only observed outcomes; provider usage is optional evidence."""

    run_id: str
    outcome: str
    elapsed_seconds: float
    attempts: int
    tool_observations: list[ToolObservation] = field(default_factory=list)
    provider_usage: dict[str, int] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Export JSON-compatible telemetry without estimating provider usage."""
        return asdict(self)
