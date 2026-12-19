"""Retired human question actions must never suspend a generic run."""

import json

import httpx
import pytest
from live_generic_browser_fixture import previous
from test_live_recovery import PARALLEL, Scenario, _by_id

from macp.workspace.live_generic import RunProblem

pytestmark = pytest.mark.usefixtures("week02_no_network")


def _assert_no_human_exchange(case, state):
    assert not state.get("questions")
    assert not any(s.get("question_rounds") for s in state["stages"])
    events = json.loads(case.runs.attachment(case.run_id, "export")[1])["events"]
    assert not any(
        event["event"] in {"ask_user", "waiting_for_user"}
        or (event["event"] == "user_action" and event["action"] == "answer")
        for event in events
    )


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"text": "Fabricated preference."},
        {"answer": "Fabricated preference.", "automatic": True},
        {
            "tool_calls": [
                {
                    "name": "file.write",
                    "arguments": {"filename": "note.txt", "content": "Not authorized."},
                }
            ]
        },
    ],
    ids=["question", "mixed-product", "forged-answer", "mixed-action"],
)
def test_retired_question_repairs_only_the_requesting_step(tmp_path, extra):
    question = "Which private entrance?"
    case = Scenario(
        tmp_path,
        PARALLEL,
        draft=[
            {"ask_user": [question], **extra},
            {"text": "Assume the public entrance for this draft."},
        ],
    )
    case.start()
    final = case.wait()
    _assert_no_human_exchange(case, final)
    assert case.counts() == {
        "planning": 1,
        "draft": 2,
        "plants": 1,
        "merge": 1,
        "synthesis": 1,
    }
    draft = _by_id(final, "draft")
    assert [a["purpose"] for a in draft["attempts"]] == ["initial", "repair"]
    assert draft["diagnostics"][0]["code"] == "invalid_work"
    assert not final["evidence"] and not final["files"]
    assert not final.get("tool_grants")
    for key in ("plants", "merge", "synthesis"):
        payload = json.dumps(case.calls[key])
        assert question not in payload and "Fabricated preference" not in payload
        assert "user_decisions" not in payload
    assert previous(case.calls["merge"][0])[0]["text"] == draft["reply"]["text"]


@pytest.mark.parametrize(
    ("limit", "error", "calls"),
    [(3, "request_budget_exhausted", 3), (12, "invalid_work", 4)],
)
def test_repeated_user_requests_stop_at_the_repair_or_call_limit(
    tmp_path, limit, error, calls
):
    case = Scenario(tmp_path, draft=[{"ask_user": ["Which plant?"]}])
    case.start(max_calls=limit)
    failed = case.wait("failed")
    _assert_no_human_exchange(case, failed)
    assert failed["issue"]["code"] == error
    assert failed["calls"] == sum(case.counts().values()) == calls
    assert len(case.calls["draft"]) == calls - 1
    assert not case.calls["synthesis"] and case.runs.download(case.run_id) is None


def test_peer_questions_still_trigger_revision_but_cannot_ask_the_user(tmp_path):
    request = {"target_step": "plants", "kind": "question", "text": "Which variety?"}
    case = Scenario(
        tmp_path,
        {**PARALLEL, "steps": PARALLEL["steps"][:2]},
        draft=[{"text": "Guide.", "messages": [request]}],
        plants=[{"text": "Asters."}],
        revision=[
            {"ask_user": ["What is your favorite variety?"]},
            {"edits": [{"find": "Asters.", "replace": "Plant native asters."}]},
        ],
    )
    case.start()
    final = case.wait()
    _assert_no_human_exchange(case, final)
    (revision,) = (s for s in final["stages"] if s["kind"] == "revision")
    assert revision["diagnostics"][0]["code"] == "invalid_work"
    assert len(case.calls["revision"]) == 2
    assert previous(case.calls["synthesis"][0])[1]["text"] == "Plant native asters."
    assert [m["kind"] for m in final["messages"]] == ["question", "response"]


def test_answer_is_not_a_control_and_does_not_resume_a_blocked_run(tmp_path):
    case = Scenario(
        tmp_path,
        draft=[httpx.ConnectError("not sent"), {"text": "Plant asters."}],
    )
    case.start()
    blocked = case.wait("blocked")
    case.restart()
    with pytest.raises(RunProblem, match="invalid_action"):
        case.control("answer")
    assert case.runs.status(case.run_id) == blocked
    assert case.counts() == {"planning": 1, "draft": 1}
    assert case.control("resume")[0]
    final = case.wait()
    _assert_no_human_exchange(case, final)
    assert case.counts() == {"planning": 1, "draft": 2, "synthesis": 1}


def test_resume_legacy_pause_skips_unanswered_question_and_reuses_work(tmp_path):
    product = "Plant native asters along the path."
    case = Scenario(
        tmp_path, PARALLEL, merge=[httpx.ConnectError("not sent"), {"text": product}]
    )
    case.start()
    saved = case.wait("blocked")
    # Reconstruct the retired pause format using only this test's local snapshot.
    question = {
        "step_id": "merge",
        "question": "Which entrance do you prefer?",
        "status": "pending",
        "answer": None,
    }
    saved.update(status="waiting_for_user", questions=[question], issue=None)
    saved["plan"]["steps"][-1]["requires_user_input"] = True
    merge = _by_id(saved, "merge")
    merge.update(status="waiting_for_user", question_rounds=1)
    merge.pop("error")
    (tmp_path / case.run_id / "run.json").write_text(
        json.dumps(saved), encoding="utf-8"
    )

    case.restart()
    assert case.runs.status(case.run_id) == saved
    assert case.control("resume")[0]
    final = case.wait()
    (skipped,) = final["questions"]
    assert skipped["question"] == question["question"]
    assert skipped["status"] == "skipped" and skipped["answer"] is None
    events = json.loads(case.runs.attachment(case.run_id, "export")[1])["events"]
    assert sum(e["event"] == "legacy_pause_closed" for e in events) == 1
    assert [e["action"] for e in events if e["event"] == "user_action"] == ["resume"]
    assert case.counts() == {
        "planning": 1,
        "draft": 1,
        "plants": 1,
        "merge": 2,
        "synthesis": 1,
    }
    for step in ("draft", "plants"):
        assert _by_id(final, step)["reply"] == _by_id(saved, step)["reply"]
    assert previous(case.calls["merge"][1]) == previous(case.calls["merge"][0])
    assert _by_id(final, "merge")["reply"]["text"] == product
    assert previous(case.calls["synthesis"][0])[-1]["text"] == product
