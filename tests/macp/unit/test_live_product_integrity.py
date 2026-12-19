"""Offline integrity checks for stored work deltas and synthesis decisions."""

import hashlib
import json

import pytest
from test_live_copy import COPY, LONG
from test_live_recovery import Scenario, _completion_with_limit

from macp.workspace.live_generic import RunProblem
from scripts.check_live_generic_acceptance import audit_run

pytestmark = pytest.mark.usefixtures("week02_no_network")

TEXT = "Plant asters."
FULL = f"@@FILE answer.md\n{TEXT}\n@@END"
DELTA = {"prior_edits": [{"find": "roses", "replace": "asters"}]}


def _update(tmp_path, synthesis):
    first = Scenario(tmp_path, LONG, draft=[{"text": "Plant roses."}], synthesis=[COPY])
    first.start()
    first.wait()
    case = Scenario(tmp_path, LONG, draft=[DELTA], synthesis=synthesis)
    case.start("Use asters instead.", session_id=first.run_id)
    return case


def _save(folder, state):
    (folder / "run.json").write_bytes(json.dumps(state).encode())


def test_resume_rejects_rehashed_product_before_replaying_synthesis(tmp_path):
    case = _update(tmp_path, [_completion_with_limit(), COPY])
    state = case.wait("failed")
    final = state["stages"][-1]
    assert final["kind"] == "synthesis" and final["status"] == "failed"
    work = next(s for s in state["stages"] if s["id"] == "draft")
    assert work["status"] == "succeeded" and work["reply"]["text"] == TEXT
    folder = tmp_path / case.run_id
    reply = work["reply"]
    raw = folder / (reply["id"] + ".txt")
    assert json.loads(raw.read_bytes()) == DELTA
    reply["text"] = "Plant lilies."
    reply["sha256"] = hashlib.sha256(reply["text"].encode()).hexdigest()
    _save(folder, state)
    before = case.counts()
    case.restart()
    with pytest.raises(RunProblem, match="invalid_checkpoint"):
        case.control("resume")
    assert case.counts() == before


def test_full_file_synthesis_cannot_hide_a_missing_edit_base(tmp_path):
    case = _update(tmp_path, [FULL])
    state = case.wait()
    assert state["stages"][-1]["reply"]["text"] == FULL
    assert audit_run(tmp_path, case.run_id)["issues"] == ["httpx_mock"]
    work = next(s for s in state["stages"] if s["id"] == "draft")
    del work["edit_base"]
    _save(tmp_path / case.run_id, state)
    assert audit_run(tmp_path, case.run_id)["issues"] == ["artifact"]


def test_same_bytes_cannot_disguise_substitution_of_the_synthesis_reply(tmp_path):
    case = Scenario(tmp_path, LONG, draft=[{"text": TEXT}], synthesis=[FULL])
    case.start()
    state = case.wait()
    assert case.runs.download(case.run_id) == ("answer.md", TEXT.encode())
    assert audit_run(tmp_path, case.run_id)["issues"] == ["httpx_mock"]
    folder = tmp_path / case.run_id
    final = state["stages"][-1]
    reply = final["reply"]
    assert final["attempts"][-1]["sha256"] == hashlib.sha256(FULL.encode()).hexdigest()
    (folder / (reply["id"] + ".txt")).write_bytes(COPY.encode())
    reply["text"] = COPY
    reply["sha256"] = hashlib.sha256(COPY.encode()).hexdigest()
    _save(folder, state)
    assert audit_run(tmp_path, case.run_id)["issues"] == ["artifact"]
