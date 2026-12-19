"""Offline checks for verbatim publication from a current synthesis input."""

import hashlib
import json

import pytest
from test_live_recovery import FINAL, MISSING_PLANTS, PARALLEL, SINGLE, Scenario

from macp.workspace.live_records import resolve_artifact
from scripts.check_live_generic_acceptance import audit_run

pytestmark = pytest.mark.usefixtures("week02_no_network")

LONG = {**SINGLE, "long_form": True, "output": {"extension": "md"}}
COPY = "@@COPY draft"


def test_copy_preserves_product_bytes_and_accepts_only_one_step_id(tmp_path):
    text = "  Garden \u2600\r\n" + "Plant asters.  \r\n" * 200 + "\n"
    case = Scenario(
        tmp_path, LONG, draft=[f"@@WORK\r\n{text}\r\n@@END"], synthesis=[COPY]
    )
    case.start()
    state = case.wait()
    final = state["stages"][-1]
    assert case.counts() == {"planning": 1, "draft": 1, "synthesis": 1}
    assert "@@COPY step_id" in case.calls["synthesis"][0]["messages"][0]["content"]
    assert final["reply"]["text"] == COPY and state["answer"] == text
    expected = ("answer.md", text.encode())
    assert case.runs.download(case.run_id) == expected
    assert resolve_artifact(COPY + "\r\n", state, final) == expected
    assert audit_run(tmp_path, case.run_id)["issues"] == ["httpx_mock"]
    for invalid in (
        COPY + "\n" + COPY,
        COPY + "\n" + FINAL,
        "@@COPY ../draft",
        "@@COPY unknown",
        "@@COPY draft custom.md",
        "@@FILE guide.md\n@@COPY draft\n@@END",
    ):
        with pytest.raises(ValueError):
            resolve_artifact(invalid, state, final)
    with pytest.raises(ValueError):
        resolve_artifact(COPY, state, {**final, "read_reply_ids": []})


def test_original_step_id_copies_only_the_latest_revision(tmp_path):
    feedback = {"kind": "revision", "target_step": "draft", "text": "Use asters."}
    case = Scenario(
        tmp_path,
        {**LONG, "roles": PARALLEL["roles"], "steps": PARALLEL["steps"][:2]},
        draft=[{"text": "Plant roses."}],
        plants=[{"text": "Asters.", "messages": [feedback]}],
        revision=[{"edits": [{"find": "roses", "replace": "asters"}]}],
        synthesis=[COPY],
    )
    case.start()
    state = case.wait()
    original = next(s for s in state["stages"] if s["id"] == "draft")
    revision, final = state["stages"][-2:]
    assert revision["replaces"] == "draft"
    assert final["sources"]["draft"] == revision["id"]
    assert case.runs.download(case.run_id) == ("answer.md", b"Plant asters.")
    assert audit_run(tmp_path, case.run_id)["issues"] == ["httpx_mock"]
    with pytest.raises(ValueError):
        resolve_artifact("@@COPY " + revision["id"], state, final)
    # A stale handoff is invalid even when all its links agree with one another.
    final["sources"]["draft"] = final["depends_on"][0] = "draft"
    final["read_reply_ids"][0] = original["reply"]["id"]
    with pytest.raises(ValueError):
        resolve_artifact(COPY, state, final)


@pytest.mark.parametrize("problem", ["short", "extension", "format", "gap", "review"])
def test_ineligible_or_invalid_copy_requires_full_synthesis(tmp_path, problem):
    plan = LONG.copy()
    fallback = FINAL
    if problem == "short":
        plan["long_form"] = False
    elif problem == "extension":
        del plan["output"]
    elif problem == "format":
        plan["output"] = {"extension": "json"}
        fallback = "@@FILE guide.json\n{}\n@@END"
    elif problem == "gap":
        plan["steps"] = [{**SINGLE["steps"][0], "needs_public_evidence": True}]
    case = Scenario(
        tmp_path,
        plan,
        draft=[{"text": "Incomplete draft."}],
        review=[MISSING_PLANTS],
        synthesis=[COPY, fallback],
    )
    case.start(quality_review=problem == "review")
    partial = problem in {"gap", "review"}
    state = case.wait("partial_success" if partial else "succeeded")
    assert len(case.calls["synthesis"]) == 2
    assert state["stages"][-1]["diagnostics"][0]["code"] == "invalid_artifact"
    assert state["answer"] == fallback.splitlines()[1]
    issues = ["httpx_mock"]
    if partial:
        issues += ["incomplete", "review" if problem == "review" else "evidence_gaps"]
    assert audit_run(tmp_path, case.run_id)["issues"] == issues


@pytest.mark.parametrize("damage", ["product", "download"])
def test_copy_audit_rechecks_product_and_file_across_versions(tmp_path, damage):
    first = Scenario(tmp_path, LONG, draft=[{"text": "Plant roses."}], synthesis=[COPY])
    first.start()
    initial = first.wait()
    second = Scenario(
        tmp_path,
        LONG,
        draft=[{"prior_edits": [{"find": "roses", "replace": "asters"}]}],
        synthesis=[COPY],
    )
    second.start("Use asters instead.", session_id=first.run_id)
    updated = second.wait()
    assert updated["context"]["artifact"]["text"] == "Plant roses."
    assert updated["answer"] == "Plant asters."
    assert audit_run(tmp_path, second.run_id)["issues"] == ["httpx_mock"]
    folder = tmp_path / first.run_id
    if damage == "product":
        work = next(s for s in initial["stages"] if s["kind"] == "work")
        # Even a matching raw digest cannot replace the product the host copied.
        raw = b'{"text":"Edited."}'
        (folder / (work["reply"]["id"] + ".txt")).write_bytes(raw)
        work["attempts"][-1]["sha256"] = hashlib.sha256(raw).hexdigest()
        (folder / "run.json").write_bytes(json.dumps(initial).encode())
    else:
        (folder / "artifact" / initial["artifact"]["filename"]).write_bytes(b"Edited.")
        assert first.runs.download(first.run_id) is None
    assert audit_run(tmp_path, first.run_id)["issues"] == ["artifact"]
    assert audit_run(tmp_path, second.run_id)["issues"] == ["session"]
