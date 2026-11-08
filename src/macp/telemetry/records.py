"""Data structures for telemetry reported by runtime components."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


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
