"""Fixed-team reporting checks use simulated host evidence, not an agent pilot."""

import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from macp.contracts.domain import ArtifactRef, SnapshotRef, Usage, derive_operation_id
from macp.contracts.handoff import CheckEvidence, HandoffResult, OperationObservation
from macp.evaluation.pilot import PilotConfig, PilotReport, PilotTrial
from macp.evaluation.pipeline import (
    EMPTY_NOTES_HASH,
    AttributedOperation,
    FixedPipelineConfig,
    PipelineEvidence,
    PipelineStage,
    WorkItemTrace,
)
from macp.telemetry.summary import AttemptSummary, RunSummary


def identity(prefix):
    return f"{prefix}_{uuid4().hex}"


@pytest.fixture
def config():
    return PilotConfig(
        provider="fake",
        model="offline",
        tools_hash="a" * 64,
        fixtures_hash="b" * 64,
        evaluator_hash="c" * 64,
        sandbox_hash="d" * 64,
        root_request_budget=20,
        root_token_budget=1000,
        pipeline=FixedPipelineConfig(
            notes_mode="empty",
            notes_hash=EMPTY_NOTES_HASH,
            profiles_hash="e" * 64,
            required_checks_hash="f" * 64,
            root_wall_seconds=60,
        ),
    )


def planned(config, mode):
    return PilotTrial(
        trial_id=identity("trial"),
        mode=mode,
        fixture_id="repair",
        fixture_hash="a" * 64,
        config_hash=config.fingerprint(),
        outcome="not_run",
        reason="Runtime unavailable.",
    )


def executed(config, mode, *, rework=False):
    """Simulate complete evidence; every fake measurement is labeled explicitly."""
    roles = (
        [("single", 0)]
        if mode == "single"
        else [("coordinator", 0), ("coder", 0), ("reviewer", 0)]
    )
    if rework:
        roles += [("coder", 1), ("reviewer", 1)]
    candidates = [
        SnapshotRef(
            snapshot_id=identity("snapshot"),
            content_hash=letter * 64,
            revision="candidate_v1",
        )
        for letter in ("1", "2")
    ]
    final = candidates[1 if rework else 0]
    run_id, root_id = identity("run"), identity("task")
    attempts, stages, usage, operations = [], [], [], []
    for index, (role, cycle) in enumerate(roles):
        task_id = root_id if index == 0 else identity("task")
        attempt_id, agent_id = identity("attempt"), identity("agent")
        candidate = final if role == "coordinator" else candidates[cycle]
        check = CheckEvidence(
            operation_id=derive_operation_id(attempt_id, 0, 0),
            ok=True,
            error_code=None,
            stdout="Simulated check passed.",
            stderr="",
            exit_code=0,
            timed_out=False,
            duration_ms=200,
            safe_summary="Simulated host observation.",
            checked_snapshot=candidate,
        )
        handoff = HandoffResult(
            handoff_id=identity("handoff"),
            run_id=run_id,
            task_id=task_id,
            attempt_id=attempt_id,
            generation=0,
            summary="Simulated result.",
            artifact_refs=(
                ArtifactRef(artifact_id=identity("artifact"), content_hash="b" * 64),
            ),
            base_snapshot=candidates[0],
            changed_files=("calculator.py",),
            checks=(check,),
            unresolved_issues=(),
            worker_exit_reason="completed",
            proposed_next_action="Host review.",
        )
        attempts.append(
            AttemptSummary(
                task_id=task_id,
                parent_task_id=None if index == 0 else root_id,
                attempt_id=attempt_id,
                agent_id=agent_id,
                generation=0,
                worker_exit_reason="completed",
                schema_valid=True,
                acceptance="accepted",
                elapsed_seconds=1.0,
                handoff=handoff,
            )
        )
        stages.append(
            PipelineStage(
                task_id=task_id,
                role=role,
                cycle=cycle,
                notes_hash=EMPTY_NOTES_HASH,
                input_revision=1,
                input_candidate=candidate
                if role == "reviewer"
                else candidates[0]
                if cycle == 1
                else None,
                output_candidate=candidate if role in {"single", "coder"} else None,
            )
        )
        now = datetime.now(UTC)
        usage.append(
            Usage(
                usage_id=identity("usage"),
                run_id=run_id,
                task_id=task_id,
                attempt_id=attempt_id,
                session_id=identity("session"),
                agent_id=agent_id,
                generation=0,
                request_id=identity("request"),
                request_attempt_index=0,
                reservation_id=identity("reservation"),
                provider="fake",
                model="offline",
                started_at=now,
                finished_at=now + timedelta(milliseconds=100),
                duration_ms=100,
                total_tokens=10,
                actual_cost=Decimal("0.01"),
                currency="USD",
                usage_source="fake",
            )
        )
        operations.append(
            AttributedOperation(
                task_id=task_id,
                attempt_id=attempt_id,
                generation=0,
                observation=OperationObservation.model_validate(
                    check.model_dump(exclude={"checked_snapshot"})
                ),
            )
        )
    run = RunSummary(
        run_id=run_id,
        fixture_id="repair",
        fixture_hash="a" * 64,
        evidence_mode="deterministic",
        elapsed_seconds=5.0,
        attempts=tuple(attempts),
        usage=tuple(usage),
        usage_complete=True,
    )
    return planned(config, mode).model_copy(
        update={
            "outcome": "accepted",
            "reason": "Simulated acceptance for reporting tests only.",
            "run": run,
            "root_attempt_id": attempts[0].attempt_id,
            "pipeline": PipelineEvidence(
                workspace=WorkItemTrace(
                    workspace_id="workspace_demo",
                    work_item_id=identity("workitem"),
                    thread_id="thread_demo",
                    claim_revision=1,
                    input_revision=1,
                ),
                stages=tuple(stages),
                final_candidate=final,
                operations=tuple(operations),
                tool_coverage_complete=True,
                raw_evidence_refs=(
                    ArtifactRef(
                        artifact_id=identity("artifact"), content_hash="c" * 64
                    ),
                ),
            ),
        }
    )


def report_with(config, pipeline_trial):
    return PilotReport(
        config=config, trials=(planned(config, "single"), pipeline_trial)
    )


def test_legacy_configuration_hash_and_mode_remain_unchanged(config):
    legacy = config.model_copy(update={"pipeline": None})
    original = legacy.model_dump(mode="json", exclude={"pipeline"})
    expected = hashlib.sha256(
        json.dumps(original, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert legacy.fingerprint() == expected
    old = PilotReport(
        config=legacy,
        trials=(planned(legacy, "single"), planned(legacy, "parent_child")),
    )
    assert "parent_child" in old.metrics() and "coder_reviewer" not in old.metrics()
    assert "Matched fixture repetitions" not in old.markdown()
    with pytest.raises(ValidationError, match="declared comparison"):
        PilotReport(
            config=config,
            trials=(planned(config, "single"), planned(config, "parent_child")),
        )


def test_unexecuted_v13_plan_is_not_a_successful_pilot(config):
    report = PilotReport(
        config=config,
        trials=(planned(config, "single"), planned(config, "coder_reviewer")),
    )
    assert report.metrics()["coder_reviewer"]["completion_rate"] is None
    assert "mechanics only" in report.markdown()
    assert "dynamic collaboration" in report.markdown()
    assert "Root totals across all stages" not in report.markdown()
    paired = report.paired_metrics()
    assert (paired["planned_pairs"], paired["both_arms_executed"]) == (1, 0)
    assert paired["completion_rate_in_matched_pairs"] == {"single": None, "coder_reviewer": None}


@pytest.mark.parametrize("different", [{"repetition": 1}, {"fixture_hash": "b" * 64}, {"fixture_id": "other"}])
def test_separately_executed_arms_do_not_make_a_matched_pair(config, different):
    single, team = executed(config, "single"), executed(config, "coder_reviewer")
    team = team.model_copy(update={
        **different,
        "run": team.run.model_copy(update={k: v for k, v in different.items() if k != "repetition"}),
    })
    report = PilotReport(config=config, trials=(
        team, single, planned(config, "coder_reviewer"), planned(config, "single").model_copy(update=different),
    ))
    report = PilotReport.model_validate_json(report.model_dump_json())
    assert all(row["executed"] == 1 for row in report.metrics().values())
    paired = report.paired_metrics()
    assert (paired["planned_pairs"], paired["both_arms_executed"]) == (2, 0)
    assert paired["completion_rate_in_matched_pairs"] == {"single": None, "coder_reviewer": None}
    assert len(paired["pairs"]) == 2
    assert all(list(pair["outcomes"].values()).count("not_run") == 1 for pair in paired["pairs"])


@pytest.mark.parametrize("rework", [False, True])
def test_fixed_pipeline_stage_metrics_cover_all_work(config, rework):
    trial = executed(config, "coder_reviewer", rework=rework)
    report = PilotReport(config=config, trials=(executed(config, "single"), trial))
    rows = trial.pipeline.metrics(trial.run)
    assert sum(row["observed_model_calls"] for row in rows) == (5 if rework else 3)
    assert sum(row["observed_tool_calls"] for row in rows) == len(rows)
    assert sum(row["total_tokens"] for row in rows) == len(rows) * 10
    assert sum(Decimal(row["actual_cost"]) for row in rows) == len(rows) * Decimal(
        "0.01"
    )
    assert all(
        row["model_seconds"] == 0.1 and row["tool_seconds"] == 0.2 for row in rows
    )
    assert report.metrics()["coder_reviewer"]["completion_rate"] == 1
    markdown = report.markdown()
    assert "Stage work including retries and failures" in markdown
    sections = markdown.split("### Root totals across all stages\n\n```json\n")[1:]
    single, team = [json.loads(section.partition("\n```")[0]) for section in sections]
    assert single["task_count"] == 1
    assert team["elapsed_seconds"] == trial.run.elapsed_seconds
    assert team["observed_request_attempts"] == team["observed_tool_calls"] == len(rows)
    assert team["model_seconds"] == len(rows) / 10
    assert team["tool_seconds"] == len(rows) / 5
    assert team["total_tokens"] == len(rows) * 10
    assert Decimal(team["actual_cost"]) == len(rows) * Decimal("0.01")


@pytest.mark.parametrize(
    "case",
    [
        "missing_stage",
        "notes",
        "review_candidate",
        "final_candidate",
        "duplicate_tool",
        "missing_tool",
        "tool_attribution",
        "tool_coverage",
        "deadline",
        "generation",
    ],
)
def test_incomplete_or_misattributed_pipeline_evidence_cannot_pass(config, case):
    trial = executed(config, "coder_reviewer")
    evidence, run = trial.pipeline, trial.run
    if case == "missing_stage":
        evidence = evidence.model_copy(update={"stages": evidence.stages[:-1]})
    elif case == "notes":
        evidence = evidence.model_copy(
            update={
                "stages": (
                    evidence.stages[0].model_copy(update={"notes_hash": "a" * 64}),
                    *evidence.stages[1:],
                )
            }
        )
    elif case == "review_candidate":
        wrong = evidence.final_candidate.model_copy(update={"content_hash": "b" * 64})
        evidence = evidence.model_copy(
            update={
                "stages": (
                    *evidence.stages[:-1],
                    evidence.stages[-1].model_copy(update={"input_candidate": wrong}),
                )
            }
        )
    elif case == "final_candidate":
        evidence = evidence.model_copy(update={"final_candidate": None})
    elif case == "duplicate_tool":
        evidence = evidence.model_copy(update={"operations": evidence.operations * 2})
    elif case == "missing_tool":
        evidence = evidence.model_copy(update={"operations": evidence.operations[:-1]})
    elif case == "tool_attribution":
        evidence = evidence.model_copy(
            update={
                "operations": (
                    evidence.operations[0].model_copy(update={"generation": 1}),
                    *evidence.operations[1:],
                )
            }
        )
    elif case == "tool_coverage":
        evidence = evidence.model_copy(update={"tool_coverage_complete": False})
    elif case == "deadline":
        run = run.model_copy(update={"elapsed_seconds": 61.0})
    elif case == "generation":
        copy = run.attempts[-1].model_copy(
            update={
                "attempt_id": identity("attempt"),
                "acceptance": "rejected",
                "handoff": None,
            }
        )
        run = run.model_copy(update={"attempts": (*run.attempts, copy)})
    changed = trial.model_copy(update={"pipeline": evidence, "run": run})
    with pytest.raises(ValidationError):
        report_with(config, changed)


def test_early_coordinator_failure_is_counted_without_fabricated_children(config):
    trial = executed(config, "coder_reviewer")
    run = trial.run.model_copy(
        update={"attempts": trial.run.attempts[:1], "usage": trial.run.usage[:1]}
    )
    evidence = trial.pipeline.model_copy(
        update={
            "stages": trial.pipeline.stages[:1],
            "operations": trial.pipeline.operations[:1],
            "final_candidate": None,
        }
    )
    trial = trial.model_copy(
        update={"outcome": "interrupted", "run": run, "pipeline": evidence}
    )
    report = report_with(config, trial)
    assert report.metrics()["coder_reviewer"]["executed"] == 1
    assert report.metrics()["coder_reviewer"]["completion_rate"] == 0


@pytest.mark.parametrize("field", ["root_request_budget", "root_token_budget"])
def test_coordinator_and_review_usage_share_the_original_budget(config, field):
    config = config.model_copy(
        update={field: 2 if field == "root_request_budget" else 25}
    )
    with pytest.raises(ValidationError, match="budget exhaustion"):
        report_with(config, executed(config, "coder_reviewer"))


def test_unknown_usage_and_tool_time_remain_unknown(config):
    trial = executed(config, "coder_reviewer")
    usage = tuple(
        item.model_copy(
            update={
                "duration_ms": None,
                "total_tokens": None,
                "actual_cost": None,
                "usage_source": "unavailable",
            }
        )
        for item in trial.run.usage
    )
    run = trial.run.model_copy(update={"usage": usage, "usage_complete": False})
    evidence = trial.pipeline.model_copy(update={"tool_coverage_complete": False})
    trial = trial.model_copy(
        update={"outcome": "inconclusive", "run": run, "pipeline": evidence}
    )
    report_with(config, trial)
    totals = evidence.root_metrics(run)
    assert totals["observed_request_attempts"] == totals["observed_tool_calls"] == 3
    assert totals["model_seconds"] is totals["tool_seconds"] is None
    assert totals["total_tokens"] is totals["actual_cost"] is None
    for row in evidence.metrics(run):
        assert (
            row["model_seconds"]
            is row["tool_seconds"]
            is row["total_tokens"]
            is row["actual_cost"]
            is None
        )


def test_one_work_item_cannot_reset_budget_as_two_trials(config):
    single, pipeline = executed(config, "single"), executed(config, "coder_reviewer")
    pipeline = pipeline.model_copy(
        update={
            "pipeline": pipeline.pipeline.model_copy(
                update={"workspace": single.pipeline.workspace}
            )
        }
    )
    with pytest.raises(ValidationError, match="own work item"):
        PilotReport(config=config, trials=(single, pipeline))


def test_empty_notes_and_rework_bounds_are_strict(config):
    for update in (
        {"notes_hash": "a" * 64},
        {"maximum_rework_cycles": 2},
        {"maximum_rework_cycles": True},
    ):
        with pytest.raises(ValidationError):
            config.pipeline.model_copy(update=update)
    trial = executed(config, "coder_reviewer", rework=True)
    with pytest.raises(ValidationError):
        trial.pipeline.stages[-1].model_copy(update={"cycle": 2})
    with pytest.raises(ValidationError):
        trial.pipeline.stages[-1].model_copy(update={"cycle": True})


def test_existing_cli_renders_v13_records(config, tmp_path):
    report = PilotReport(
        config=config,
        trials=(planned(config, "single"), executed(config, "coder_reviewer")),
    )
    path = tmp_path / "pilot.json"
    path.write_text(report.model_dump_json(), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "macp.evaluation.pilot", str(path)],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert (
        "coder_reviewer" in result.stdout and "fixed-coder-reviewer/1" in result.stdout
    )
    assert result.stdout.count("### Root totals across all stages") == 1
    assert result.stdout == report.markdown() + "\n"


def test_failed_retry_remains_in_stage_usage_and_root_budget(config):
    trial = executed(config, "coder_reviewer")
    current = trial.run.attempts[1]
    previous = current.model_copy(
        update={
            "attempt_id": identity("attempt"),
            "handoff": None,
            "acceptance": "rejected",
            "worker_exit_reason": "failed",
            "schema_valid": False,
            "failures": ("provider_error",),
            "elapsed_seconds": 2.0,
        }
    )
    current = current.model_copy(
        update={
            "generation": 1,
            "handoff": current.handoff.model_copy(update={"generation": 1}),
        }
    )
    usage = trial.run.usage[1].model_copy(update={"generation": 1})
    failed_usage = usage.model_copy(
        update={
            "usage_id": identity("usage"),
            "attempt_id": previous.attempt_id,
            "generation": 0,
            "request_id": identity("request"),
            "reservation_id": identity("reservation"),
            "error_code": "provider_error",
            "total_tokens": 5,
            "actual_cost": Decimal("0.02"),
        }
    )
    run = trial.run.model_copy(
        update={
            "attempts": (
                trial.run.attempts[0],
                previous,
                current,
                trial.run.attempts[2],
            ),
            "usage": (trial.run.usage[0], failed_usage, usage, trial.run.usage[2]),
        }
    )
    operations = list(trial.pipeline.operations)
    operations[1] = operations[1].model_copy(update={"generation": 1})
    evidence = trial.pipeline.model_copy(update={"operations": tuple(operations)})
    trial = trial.model_copy(update={"run": run, "pipeline": evidence})
    report_with(config, trial)
    root = evidence.root_metrics(run)
    assert root["retry_attempts"] == 1
    assert root["observed_request_attempts"] == 4 and root["model_seconds"] == 0.4
    assert root["total_tokens"] == 35 and root["actual_cost"] == "0.05"
    old_requests_only = run.model_copy(
        update={
            "usage": tuple(
                item for item in run.usage if item.attempt_id != current.attempt_id
            )
        }
    )
    with pytest.raises(ValidationError, match="completing attempt"):
        report_with(config, trial.model_copy(update={"run": old_requests_only}))
    coder = evidence.metrics(run)[1]
    assert coder["retry_attempts"] == 1
    assert coder["observed_model_calls"] == 2
    assert coder["total_tokens"] == 15
    assert coder["actual_cost"] == "0.03"
    limited = config.model_copy(update={"root_request_budget": 3})
    limited_trial = trial.model_copy(update={"config_hash": limited.fingerprint()})
    with pytest.raises(ValidationError, match="budget exhaustion"):
        report_with(limited, limited_trial)


def test_root_check_cannot_accept_an_earlier_rework_candidate(config):
    trial = executed(config, "coder_reviewer", rework=True)
    root = trial.run.attempts[0]
    stale_check = root.handoff.checks[0].model_copy(
        update={
            "checked_snapshot": trial.pipeline.stages[1].output_candidate,
        }
    )
    root = root.model_copy(
        update={"handoff": root.handoff.model_copy(update={"checks": (stale_check,)})}
    )
    run = trial.run.model_copy(update={"attempts": (root, *trial.run.attempts[1:])})
    with pytest.raises(ValidationError, match="final candidate"):
        report_with(config, trial.model_copy(update={"run": run}))


@pytest.mark.parametrize("verdict,exit_code", [("rejected", 1), ("inconclusive", None)])
def test_accepted_report_requires_final_coder_verification(config, verdict, exit_code):
    trial = executed(config, "coder_reviewer", rework=True)
    payload = report_with(config, trial).model_dump(mode="json")
    team = payload["trials"][1]
    coder = team["run"]["attempts"][-2]
    coder["acceptance"] = verdict
    observed = {"ok": False, "exit_code": exit_code}
    coder["handoff"]["checks"][0].update(observed)
    team["pipeline"]["operations"][-2]["observation"].update(observed)
    with pytest.raises(ValidationError, match="final coding verdict"):
        PilotReport.model_validate_json(json.dumps(payload))

    team["outcome"] = verdict
    report = PilotReport.model_validate_json(json.dumps(payload))
    assert report.metrics()["coder_reviewer"]["outcomes"][verdict] == 1
    paired = PilotReport(config=config, trials=(executed(config, "single"), report.trials[1]))
    result = paired.paired_metrics()
    assert (result["planned_pairs"], result["both_arms_executed"]) == (1, 1)
    assert result["completion_rate_in_matched_pairs"] == {"single": 1, "coder_reviewer": 0}
    assert result["pairs"][0]["outcomes"] == {"single": "accepted", "coder_reviewer": verdict}
    section = paired.markdown().split("## Matched fixture repetitions", 1)[1].split("```json\n", 1)[1]
    assert json.loads(section.split("\n```", 1)[0]) == result


@pytest.mark.parametrize("receiver,source", [(0, 1), (1, 0)])
def test_final_checks_require_separate_coder_and_root_observations(
    config, receiver, source
):
    trial = executed(config, "coder_reviewer")
    payload = report_with(config, trial).model_dump(mode="json")
    team = payload["trials"][1]
    attempts = team["run"]["attempts"]
    own = attempts[receiver]["handoff"]["checks"][0]
    cited = attempts[source]["handoff"]["checks"][0]
    attempts[receiver]["handoff"]["checks"] = [cited]
    with pytest.raises(ValidationError, match="own candidate check"):
        PilotReport.model_validate_json(json.dumps(payload))

    attempts[receiver]["handoff"]["checks"].append(own)
    report = PilotReport.model_validate_json(json.dumps(payload))
    recorded = report.trials[1]
    assert recorded.pipeline.root_metrics(recorded.run)["observed_tool_calls"] == 3


@pytest.mark.parametrize("complete", [True, False], ids=["complete", "partial"])
def test_one_check_cannot_identify_two_rework_candidates(config, complete):
    trial = executed(config, "coder_reviewer", rework=True)
    payload = report_with(config, trial).model_dump(mode="json")
    team = payload["trials"][1]
    if not complete:
        team["outcome"] = "inconclusive"
        team["pipeline"]["tool_coverage_complete"] = False
    attempts = team["run"]["attempts"]
    first = attempts[1]["handoff"]["checks"][0]
    final = attempts[-2]["handoff"]["checks"]
    # Keep the final coder's and coordinator's independent checks intact.
    final.append({**first, "checked_snapshot": final[0]["checked_snapshot"]})
    with pytest.raises(ValidationError, match="multiple snapshots"):
        PilotReport.model_validate_json(json.dumps(payload))


def test_completed_agent_without_model_evidence_is_not_accepted(config):
    trial = executed(config, "coder_reviewer")
    run = trial.run.model_copy(update={"usage": trial.run.usage[:-1]})
    with pytest.raises(ValidationError, match="observed model requests"):
        report_with(config, trial.model_copy(update={"run": run}))


@pytest.mark.parametrize("stage_index", [0, 1, 2])
def test_success_rejects_stale_final_input_revision(config, stage_index):
    trial = executed(config, "coder_reviewer")
    stages = list(trial.pipeline.stages)
    stages[stage_index] = stages[stage_index].model_copy(update={"input_revision": 0})
    evidence = trial.pipeline.model_copy(update={"stages": tuple(stages)})
    with pytest.raises(ValidationError, match="current input"):
        report_with(config, trial.model_copy(update={"pipeline": evidence}))


def test_rework_retains_older_input_receipts_without_accepting_them_as_final(config):
    trial = executed(config, "coder_reviewer", rework=True)
    stages = list(trial.pipeline.stages)
    stages[1:3] = [
        item.model_copy(update={"input_revision": 0}) for item in stages[1:3]
    ]
    evidence = trial.pipeline.model_copy(update={"stages": tuple(stages)})
    report_with(config, trial.model_copy(update={"pipeline": evidence}))


def test_success_requires_raw_evidence_references(config):
    trial = executed(config, "coder_reviewer")
    evidence = trial.pipeline.model_copy(update={"raw_evidence_refs": ()})
    with pytest.raises(ValidationError, match="raw evidence"):
        report_with(config, trial.model_copy(update={"pipeline": evidence}))


@pytest.mark.parametrize("complete,seconds", [(True, 0.0), (False, None)])
def test_pre_dispatch_failure_records_zero_time_only_for_complete_coverage(
    config, complete, seconds
):
    trial = executed(config, "coder_reviewer")
    root = trial.run.attempts[0].model_copy(
        update={
            "worker_exit_reason": "failed",
            "acceptance": "inconclusive",
            "handoff": None,
        }
    )
    run = trial.run.model_copy(
        update={"attempts": (root,), "usage": (), "usage_complete": complete}
    )
    pipeline = trial.pipeline.model_copy(
        update={
            "stages": trial.pipeline.stages[:1],
            "final_candidate": None,
            "operations": (),
            "tool_coverage_complete": complete,
        }
    )
    failed = trial.model_copy(
        update={"outcome": "interrupted", "run": run, "pipeline": pipeline}
    )
    report = report_with(config, failed)
    assert report.metrics()["coder_reviewer"]["outcomes"]["interrupted"] == 1
    totals = pipeline.root_metrics(run)
    assert totals["model_seconds"] == totals["tool_seconds"] == seconds
    assert totals["observed_request_attempts"] == totals["observed_tool_calls"] == 0


def test_missing_durations_and_mixed_currencies_keep_independent_totals(config):
    trial = executed(config, "coder_reviewer")
    usage = list(trial.run.usage)
    usage[-1] = usage[-1].model_copy(update={"duration_ms": None, "currency": "HKD"})
    run = trial.run.model_copy(update={"usage": tuple(usage)})
    report_with(config, trial.model_copy(update={"run": run}))
    totals = trial.pipeline.root_metrics(run)
    assert (
        totals["model_seconds"] is totals["actual_cost"] is totals["currency"] is None
    )
    assert totals["total_tokens"] == 30 and totals["tool_seconds"] == 0.6
