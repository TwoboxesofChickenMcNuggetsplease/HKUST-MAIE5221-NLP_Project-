"""Derive acceptance outcomes from observable validation evidence."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Outcome = Literal["accepted", "rejected", "inconclusive"]


@dataclass(frozen=True)
class RepairEvidence:
    """The minimal immutable evidence required to accept a repair."""

    fixture_id: str
    test_exit_code: int | None
    elapsed_seconds: float | None
    agent_exit_reason: str
    schema_valid: bool
    artifact_hashes: tuple[str, ...]


@dataclass(frozen=True)
class AcceptanceVerdict:
    """A trustworthy acceptance decision separated from agent self-reporting."""

    outcome: Outcome
    reason: str
    fixture_id: str


def score_repair_evidence(evidence: RepairEvidence) -> AcceptanceVerdict:
    """Accept only an evidenced, valid test pass; never trust an agent claim."""
    if not evidence.schema_valid:
        return AcceptanceVerdict("rejected", "The execution record is invalid.", evidence.fixture_id)
    if evidence.test_exit_code is None:
        return AcceptanceVerdict("inconclusive", "No test exit status was recorded.", evidence.fixture_id)
    if evidence.test_exit_code != 0:
        return AcceptanceVerdict("rejected", "The public tests failed.", evidence.fixture_id)
    if evidence.elapsed_seconds is None or evidence.elapsed_seconds < 0:
        return AcceptanceVerdict("rejected", "A valid elapsed duration is required.", evidence.fixture_id)
    if not evidence.artifact_hashes:
        return AcceptanceVerdict("rejected", "No repair artifact hash was recorded.", evidence.fixture_id)
    return AcceptanceVerdict("accepted", "Public tests passed with recorded evidence.", evidence.fixture_id)
