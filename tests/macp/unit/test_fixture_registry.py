"""Verify deterministic repair fixtures and evidence-based acceptance."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from macp.evaluation.fixtures import load_fixture_registry
from macp.evaluation.scoring import RepairEvidence, score_repair_evidence
from macp.telemetry.records import RunTelemetry, ToolObservation


@pytest.mark.parametrize("fixture", load_fixture_registry(), ids=lambda item: item.fixture_id)
@pytest.mark.parametrize("solution_name, expected_exit", [("correct", 0), ("incorrect", 1)])
def test_repair_fixtures_distinguish_correct_and_incorrect_solutions(
    fixture, solution_name: str, expected_exit: int, tmp_path: Path,
) -> None:
    shutil.copytree(fixture.root / "initial", tmp_path, dirs_exist_ok=True)
    shutil.copytree(fixture.root / "public_tests", tmp_path / "public_tests")
    shutil.copy2(fixture.root / "solutions" / solution_name / fixture.files[0].split("/", 1)[1], tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", fixture.public_test], cwd=tmp_path,
        capture_output=True, text=True, check=False, timeout=30,
    )
    assert result.returncode == expected_exit, result.stdout + result.stderr


def test_fixture_registry_rejects_tampered_content(tmp_path: Path) -> None:
    manifest = Path(__file__).resolve().parents[2] / "data" / "repair_fixtures" / "manifest.json"
    copied_root = tmp_path / "fixtures"
    shutil.copytree(manifest.parent, copied_root)
    target = copied_root / "inclusive-sum" / "initial" / "calculator.py"
    target.write_text("def inclusive_sum(numbers: list[int]) -> int:\n    return 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Fixture hash mismatch"):
        load_fixture_registry(copied_root / "manifest.json")


def test_scoring_rejects_failed_tests_despite_agent_completion_claim() -> None:
    evidence = RepairEvidence(
        fixture_id="inclusive-sum", test_exit_code=1, elapsed_seconds=0.1,
        agent_exit_reason="completed", schema_valid=True, artifact_hashes=("abc",),
    )
    verdict = score_repair_evidence(evidence)
    assert verdict.outcome == "rejected"
    assert verdict.reason == "The public tests failed."


def test_scoring_accepts_only_complete_observed_test_evidence() -> None:
    evidence = RepairEvidence(
        fixture_id="inclusive-sum", test_exit_code=0, elapsed_seconds=0.1,
        agent_exit_reason="failed", schema_valid=True,
        artifact_hashes=(hashlib.sha256(b"repair").hexdigest(),),
    )
    assert score_repair_evidence(evidence).outcome == "accepted"


def test_telemetry_exports_only_supplied_provider_usage() -> None:
    telemetry = RunTelemetry(
        run_id="run-fixture-001", outcome="accepted", elapsed_seconds=0.1, attempts=1,
        tool_observations=[ToolObservation("test-001", 0, 100, False)],
    )
    payload = telemetry.to_dict()
    assert payload["provider_usage"] is None
    assert payload["tool_observations"][0]["exit_code"] == 0
