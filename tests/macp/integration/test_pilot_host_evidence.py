"""Real workspace records with only sandbox.run replaced: no Docker acceptance."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_fixture_host import BoundaryDouble

from macp.evaluation.pilot import PilotConfig, PilotTrial
from macp.evaluation.pipeline import EMPTY_NOTES_HASH
from macp.runtime.evidence import CheckOrigin
from macp.workspace.fixture_host import (
    PILOT_BUDGET,
    PILOT_WALL_SECONDS,
    _FixtureWorkspaceService,
)
from macp.workspace.pilot_capture import capture
from macp.workspace.pilot_evidence import (
    _config,
    _usage_complete,
    assemble_matrix,
    assemble_report,
    export_trial,
    freeze_conditions,
)
from macp.workspace.store import WorkspaceAuthorizationError


def test_plain_cli_checks_paths_without_importing_the_fixture_executor(tmp_path):
    # The full suite often preloads fixture_host. Use a fresh interpreter so
    # a parser dependency cannot hide behind a cached executor module.
    probe = """\
import sys
from macp.workspace.__main__ import _parser, main
assert _parser().parse_args(['serve']).fixture is None
try:
    main(['serve', '--database', sys.argv[1], '--token-file', sys.argv[1]])
except SystemExit as exc:
    assert exc.code == 1
else:
    raise AssertionError('overlapping control paths were accepted')
assert 'macp.workspace.fixture_host' not in sys.modules
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[3] / "src")}
    path = tmp_path / "must-not-be-opened"
    subprocess.run([sys.executable, "-c", probe, str(path)], env=env, capture_output=True,
                   check=True, timeout=30)
    assert not path.exists()


def _start(service, token):
    def post(route, **body):
        return service.request(token, "POST", "/v1/" + route, json.dumps(body).encode())["data"]

    msg = post("messages", body=service.spec.objective, thread_id=service.setup.thread.thread_id,
               idempotency_key="pilot-message")
    item = post("items", source_message_id=msg["message_id"], objective=service.spec.objective,
                idempotency_key="pilot-item")
    identity = item["work_item_id"]
    post("claims", work_item_id=identity, expected_revision=item["revision"], idempotency_key="pilot-claim",
         budget=PILOT_BUDGET.model_dump(), deadline_seconds=PILOT_WALL_SECONDS)
    queued = service.request(token, "GET", "/v1/item?work_item_id=" + identity)["data"]
    result = post("start", work_item_id=identity, expected_revision=queued["revision"], idempotency_key="pilot-start")
    return identity, result["command"]


@pytest.mark.parametrize(("mode", "count"), [("single", 1), ("coder_reviewer", 3)])
def test_host_retains_actual_usage_checks_and_fails_closed_on_synthetic_results(tmp_path, week02_no_network, mode, count):
    with _FixtureWorkspaceService(tmp_path / "db", tmp_path / "scratch", BoundaryDouble(),
                                  CheckOrigin(backend="test_double"), pilot_mode=mode) as service:
        owner, other = service.setup.members
        identity, start = _start(service, service.setup.tokens[owner.user_id])
        with pytest.raises(WorkspaceAuthorizationError):
            export_trial(service, other, identity, tmp_path / "private")
        folder = export_trial(service, owner, identity, tmp_path / "private")
        with pytest.raises(FileExistsError):
            export_trial(service, owner, identity, tmp_path / "private")
        raw_bytes = (folder / "raw.json").read_bytes()
        assert all(token.encode() not in raw_bytes for token in service.setup.tokens.values())
        raw = json.loads(raw_bytes)
        assert raw["run"]["run_id"] == folder.name and raw["item"]["work_item_id"] == identity
        assert len(raw["tasks"]) == len(raw["attempts"]) == count
        assert len(raw["usage"]) == start["model_requests"] == (5 if mode == "single" else 7), start
        assert raw["origin"] == {"backend": "test_double", "image_id": None}
        assert all(u["total_tokens"] is None and u["actual_cost"] is None for u in raw["usage"])
        assert all(t["included_notes"] == [] for t in raw["turns"])
        assert len(raw["tools"]) == (3 if mode == "single" else 4)
        assert all(f["receipt"]["result"]["operation_id"] == f["request"]["identity"]["operation_id"] for f in raw["tools"])
        config = PilotConfig.model_validate_json((folder / "config.json").read_bytes())
        assert (config.root_request_budget, config.root_token_budget, config.pipeline.root_wall_seconds) == (14, 65536, 600)
        name = "trial.json" if mode == "single" else "incomplete.json"
        if mode == "single":
            trial = PilotTrial.model_validate_json((folder / name).read_bytes())
            assert trial.outcome == "inconclusive" and trial.reason == "synthetic_root_observation"
            assert trial.run.usage_complete and trial.pipeline.tool_coverage_complete
            assert trial.pipeline.raw_evidence_refs[0].content_hash == hashlib.sha256(raw_bytes).hexdigest()
            facts = capture(service, owner, identity)
            assert not _usage_complete(facts.model_copy(update={"usage": facts.usage[:-1]}), config)
            assert not _usage_complete(facts.model_copy(update={"turns": facts.turns[:-1]}), config)
            different_image = freeze_conditions(CheckOrigin(backend="docker", image_id="sha256:" + "a" * 64))
            assert _config(facts, different_image).sandbox_hash != config.sandbox_hash
        else:
            assert json.loads((folder / name).read_bytes())["reason"] == "run_or_attempt_not_terminal"
        with pytest.raises(ValueError):
            assemble_report([folder])
        if mode == "single":
            (folder / "raw.json").write_bytes(raw_bytes + b" ")
            with pytest.raises(ValueError, match="hash check"):
                assemble_report([folder])


def test_failed_team_trial_keeps_observed_prefix_without_inventing_reviewer_work(tmp_path, week02_no_network):
    with _FixtureWorkspaceService(tmp_path / "db", tmp_path / "scratch", BoundaryDouble(code=1),
                                  CheckOrigin(backend="test_double"), pilot_mode="coder_reviewer") as service:
        owner = service.setup.members[0]
        identity, _ = _start(service, service.setup.tokens[owner.user_id])
        folder = export_trial(service, owner, identity, tmp_path / "private")
        raw = json.loads((folder / "raw.json").read_bytes())
        assert raw["run"]["state"] == "failed"
        assert len(raw["tasks"]) == 3
        assert len(raw["reviews"]) == 0
        trial = PilotTrial.model_validate_json((folder / "trial.json").read_bytes())
        assert trial.outcome != "accepted"
        assert [s.role for s in trial.pipeline.stages] == ["coordinator", "coder"]
        assert len(trial.run.attempts) == 2
        assert sum(op.observation.exit_code == 1 for op in trial.pipeline.operations) == 1


def test_rework_keeps_both_reviewed_snapshots_and_the_actual_input_of_round_one(tmp_path, week02_no_network):
    with _FixtureWorkspaceService(tmp_path / "db", tmp_path / "scratch", BoundaryDouble(),
                                  CheckOrigin(backend="test_double"), pilot_mode="coder_reviewer",
                                  fixture_id="display-name", review_mode="request_changes") as service:
        owner = service.setup.members[0]
        identity, start = _start(service, service.setup.tokens[owner.user_id])
        directory = export_trial(service, owner, identity, tmp_path / "private")
        raw = json.loads((directory / "raw.json").read_bytes())
        assert len(raw["usage"]) == start["model_requests"] == 14, start
        assert len(raw["coding"]) == len(raw["reviews"]) == 2
        first, second = raw["coding"]
        first_review, last_review = raw["reviews"]
        actual = next(f["request"] for f in raw["tools"] if f["request"]["fence"]["task_id"] == second["task_id"]
                      and f["request"]["tool_name"] == "fs.read")
        assert first_review["report"]["evidence"]["snapshot"] == first["candidate_snapshot"]
        assert actual["snapshot"]["content_hash"] == first["candidate_snapshot"]["content_hash"]
        assert last_review["report"]["evidence"]["snapshot"] == second["candidate_snapshot"]
        assert second["candidate_snapshot"]["content_hash"] != first["candidate_snapshot"]["content_hash"]


def test_complete_host_matrix_keeps_failed_cells_and_refuses_partial_pairs(tmp_path, week02_no_network):
    directories = []
    for fixture in ("inclusive-sum", "display-name"):
        for mode in ("single", "coder_reviewer"):
            state = tmp_path / f"{fixture}-{mode}"
            state.mkdir()
            # Deliberate failed checks keep every synthetic run terminal and exportable.
            with _FixtureWorkspaceService(
                state / "db", state / "scratch", BoundaryDouble(code=1),
                CheckOrigin(backend="test_double"), fixture_id=fixture, pilot_mode=mode,
            ) as host:
                member = host.setup.members[0]
                item, _ = _start(host, host.setup.tokens[member.user_id])
                directories.append(export_trial(host, member, item, state / "pilot"))
    # An honest complete pair can be used on its own, but is not the requested matrix.
    assert len(assemble_report(directories[:2]).trials) == 2
    with pytest.raises(ValueError, match="four-cell"):
        assemble_matrix(directories[:2])
    matrix = assemble_matrix(directories)
    assert len({t.run.run_id for t in matrix.trials}) == 4
    assert all(t.outcome != "accepted" for t in matrix.trials)
    assert {t.config_hash for t in matrix.trials} == {matrix.config.fingerprint()}
    assert matrix.config.pipeline.notes_hash == EMPTY_NOTES_HASH
    for folder in directories:
        raw = json.loads((folder / "raw.json").read_bytes())
        assert all(turn["included_notes"] == [] for turn in raw["turns"])
        if raw["mode"] == "single":
            (session,), (task,) = raw["sessions"], raw["tasks"]
            assert session["profile_id"] == "coder_v1" and session["parent_agent_id"] is None
            assert task["task_id"] == raw["run"]["root_task_id"] and task["parent_task_id"] is None
