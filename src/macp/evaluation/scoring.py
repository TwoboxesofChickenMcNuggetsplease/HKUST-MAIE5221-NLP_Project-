"""Derive acceptance outcomes from observable validation evidence."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite
from sqlite3 import Error as SQLiteError
from typing import Literal

from macp.contracts.domain import SnapshotRef
from macp.contracts.handoff import CheckEvidence, HandoffResult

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
    if (
        type(evidence.elapsed_seconds) not in (int, float)
        or not isfinite(evidence.elapsed_seconds)
        or evidence.elapsed_seconds < 0
    ):
        return AcceptanceVerdict("rejected", "A valid elapsed duration is required.", evidence.fixture_id)
    if not evidence.artifact_hashes:
        return AcceptanceVerdict("rejected", "No repair artifact hash was recorded.", evidence.fixture_id)
    if any(
        not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None
        for value in evidence.artifact_hashes
    ):
        return AcceptanceVerdict("rejected", "A valid SHA-256 artifact hash is required.", evidence.fixture_id)
    return AcceptanceVerdict("accepted", "Public tests passed with recorded evidence.", evidence.fixture_id)


def score_handoff(
    fixture_id: str,
    handoff: HandoffResult,
    candidate_snapshot: SnapshotRef,
    resolve_check: Callable[[str], CheckEvidence | None],
    verify_handoff: Callable[[HandoffResult, SnapshotRef], bool],
) -> AcceptanceVerdict:
    """Evaluate host evidence after current identity, scope and artifact checks.

    The host verifier must validate current generation, artifact hashes, ownership
    and the required test operation set. The resolver reads durable broker results;
    neither callback may use model text as evidence. This function changes no state.
    """
    def verdict(outcome: Outcome, reason: str) -> AcceptanceVerdict:
        return AcceptanceVerdict(outcome, reason, fixture_id)

    try:
        if verify_handoff(handoff, candidate_snapshot) is not True:
            return verdict("rejected", "Host reference and scope verification failed.")
        if not handoff.artifact_refs or not handoff.checks:
            return verdict("inconclusive", "Artifact and check evidence are required.")
    except (OSError, LookupError, ValueError, RuntimeError, SQLiteError):
        return verdict("inconclusive", "Host evidence verification is unavailable.")

    failures: set[str] = set()
    incomplete = False
    for check in handoff.checks:
        try:
            observed = resolve_check(check.operation_id)
            if observed is None:
                incomplete = True
                continue
            if observed != check or observed.checked_snapshot != candidate_snapshot:
                failures.add("The check evidence or candidate snapshot does not match.")
                continue
            if observed.timed_out is True or not observed.ok or observed.error_code is not None:
                failures.add("The trusted check failed or timed out.")
                continue
            if observed.exit_code is not None and observed.exit_code != 0:
                failures.add("The public tests failed.")
                continue
            if observed.exit_code is None or observed.timed_out is None or observed.duration_ms is None:
                incomplete = True
        except (OSError, LookupError, ValueError, RuntimeError, SQLiteError):
            incomplete = True
    if failures:
        return verdict("rejected", " ".join(sorted(failures)))
    if incomplete:
        return verdict("inconclusive", "Host check evidence is unavailable or incomplete.")
    return verdict("accepted", "Host-verified candidate checks passed.")
