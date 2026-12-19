"""Verify frozen conditions, explicit missing runs, and honest pilot rates."""

import subprocess
import sys
from uuid import uuid4

import pytest
from pydantic import ValidationError

from macp.evaluation.pilot import PilotConfig, PilotReport, PilotTrial
from macp.telemetry.summary import AttemptSummary, RunSummary


@pytest.fixture
def config():
    return PilotConfig(
        provider="fake",
        model="offline",
        tools_hash="a" * 64,
        fixtures_hash="b" * 64,
        evaluator_hash="c" * 64,
        sandbox_hash="d" * 64,
        root_request_budget=4,
        root_token_budget=1000,
    )


def trial(config, mode):
    return PilotTrial(
        trial_id=mode,
        mode=mode,
        fixture_id="repair",
        fixture_hash="e" * 64,
        config_hash=config.fingerprint(),
        outcome="not_run",
        reason="Runtime unavailable",
    )


def test_not_run_pilot_has_no_success_rate(config):
    report = PilotReport(
        config=config, trials=(trial(config, "single"), trial(config, "parent_child"))
    )
    assert report.metrics()["single"]["completion_rate"] is None
    assert report.metrics()["parent_child"]["not_run"] == 1
    assert "no statistical significance" in report.markdown()


@pytest.mark.parametrize("mutation", ["config", "pair", "duplicate"])
def test_invalid_comparisons_are_rejected(config, mutation):
    first, second = trial(config, "single"), trial(config, "parent_child")
    if mutation == "config":
        second = second.model_copy(update={"config_hash": "f" * 64})
    if mutation == "duplicate":
        second = second.model_copy(update={"trial_id": first.trial_id})
    with pytest.raises(ValidationError):
        PilotReport(
            config=config, trials=(first,) if mutation == "pair" else (first, second)
        )


@pytest.mark.parametrize(
    "outcome", ["rejected", "inconclusive", "cancelled", "interrupted"]
)
def test_unsuccessful_trials_remain_in_denominator(config, outcome):
    def identity(prefix):
        return f"{prefix}_{uuid4().hex}"

    attempt = AttemptSummary(
        task_id=identity("task"),
        attempt_id=identity("attempt"),
        agent_id=identity("agent"),
        generation=0,
        worker_exit_reason="failed",
        schema_valid=True,
        acceptance="rejected",
        elapsed_seconds=1.0,
    )
    run = RunSummary(
        run_id=identity("run"),
        fixture_id="repair",
        fixture_hash="e" * 64,
        evidence_mode="deterministic",
        elapsed_seconds=1.0,
        attempts=(attempt,),
    )
    first = trial(config, "single").model_copy(
        update={
            "outcome": outcome,
            "run": run,
            "root_attempt_id": attempt.attempt_id,
        }
    )
    report = PilotReport(config=config, trials=(first, trial(config, "parent_child")))
    assert report.metrics()["single"]["executed"] == 1
    assert report.metrics()["single"]["completion_rate"] == 0
    with pytest.raises(ValidationError):
        first.model_copy(update={"outcome": "accepted"})


def test_configuration_hash_changes_with_budget(config):
    assert (
        config.model_copy(update={"root_token_budget": 2000}).fingerprint()
        != config.fingerprint()
    )


def test_repetitions_require_matched_modes(config):
    first, second = trial(config, "single"), trial(config, "parent_child")
    extra = first.model_copy(update={"trial_id": "repeat", "repetition": 1})
    with pytest.raises(ValidationError, match="both modes"):
        PilotReport(config=config, trials=(first, second, extra))


def test_same_fixture_repetition_cannot_be_counted_twice(config):
    first, second = trial(config, "single"), trial(config, "parent_child")
    duplicate = first.model_copy(update={"trial_id": "another_id"})
    with pytest.raises(ValidationError, match="same mode"):
        PilotReport(config=config, trials=(first, second, duplicate))


def test_report_cli_validates_input_and_renders(config, tmp_path):
    report = PilotReport(
        config=config, trials=(trial(config, "single"), trial(config, "parent_child"))
    )
    path = tmp_path / "pilot.json"
    path.write_text(report.model_dump_json(), encoding="utf-8")
    command = [sys.executable, "-m", "macp.evaluation.pilot", str(path)]
    result = subprocess.run(
        command, capture_output=True, text=True, check=False, timeout=15
    )
    assert result.returncode == 0, result.stderr
    assert config.fingerprint() in result.stdout
    assert '"not_run": 1' in result.stdout
    path.write_text('{"trials": []}', encoding="utf-8")
    result = subprocess.run(
        command, capture_output=True, text=True, check=False, timeout=15
    )
    assert result.returncode != 0
