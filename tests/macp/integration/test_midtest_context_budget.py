"""Host-to-provider regressions with synthetic, in-process completions."""

import json

import httpx

from macp.workspace.midtest_b_bridge import OfflineBGroupAdapter
from macp.workspace.midtest_host import MidTestHost
from tests.macp.integration.test_midtest_b_host import (
    group,
    model_response,
    question,
)
from tests.macp.integration.test_midtest_host import api


def _capture(wire, response, *, prompts=None):
    def handle(request):
        wire.append(request.content)
        return model_response(response(len(wire)))

    return OfflineBGroupAdapter(prompts=prompts, transport=httpx.MockTransport(handle))


def _context(body):
    messages = json.loads(body)["messages"]
    assert [message["role"] for message in messages] == ["system", "user", "user"]
    return messages[-1]["content"], json.loads(messages[1]["content"].split("\n", 1)[1])


def _ask(call, gid, n):
    return call("owner", "questions", body=question(gid, f"ask-{n}", text=f"Question {n}?"))


def _answer(call, gid, n, target):
    return call("owner", "answers", body={
        "group_id": gid, "idempotency_key": f"answer-{n}", "text": "Yes, proceed.",
        "reply_to": target["reply"]["message_id"],
    })


def _assert_target(body, target):
    text, context = _context(body)
    assert text == "Yes, proceed."
    link = context["current_answer"]
    history = context["authorized_group_history"]
    assert history[link["original_question_history_index"]] == {
        "author": "user", "content": target["input"]["text"],
    }
    assert history[link["reply_to_history_index"]] == {
        "author": "lead", "content": target["reply"]["text"],
    }
    assert link["original_question_sequence"] == target["input"]["sequence"]
    assert link["reply_to_sequence"] == target["reply"]["sequence"]
    assert target["reply"]["message_id"].encode() not in body
    return context


def _long_reply(n):
    # Each candidate fits the host reply cap. The nested provider JSON escapes
    # quotes, backslashes and line breaks twice, so wire bytes differ from text bytes.
    return f"Reply {n}: " + '\u754c"\\\n' * 2200


def test_same_answer_text_preserves_two_distinct_reply_targets(tmp_path, week02_no_network):
    wire = []
    with MidTestHost(tmp_path / "state", adapter=_capture(wire, lambda n: f"Reply {n}?")) as host:
        call = api(host)
        gid = group(call)["group_id"]
        first, second = _ask(call, gid, 1), _ask(call, gid, 2)
        assert _answer(call, gid, 1, first)["receipt"]["outcome"] == "publishable_text"
        assert _answer(call, gid, 2, second)["receipt"]["outcome"] == "publishable_text"

    earlier = _assert_target(wire[2], first)["current_answer"]
    later = _assert_target(wire[3], second)["current_answer"]
    assert earlier["reply_to_history_index"] != later["reply_to_history_index"]


def test_valid_long_replies_leave_room_for_later_question(tmp_path, week02_no_network):
    wire = []
    with MidTestHost(tmp_path / "state", adapter=_capture(wire, _long_reply)) as host:
        call = api(host)
        gid = group(call)["group_id"]
        results = [_ask(call, gid, i) for i in range(1, 6)]
        assert all(result["receipt"]["outcome"] == "publishable_text" for result in results)

    assert len(wire) == 5 and all(len(body) <= 65536 for body in wire)
    text, context = _context(wire[-1])
    assert text == results[-1]["input"]["text"]
    sent_messages = [entry["content"] for entry in context["authorized_group_history"]]
    previous_text = [result[kind]["text"] for result in results[:-1] for kind in ("input", "reply")]
    assert 0 < len(sent_messages) < len(previous_text)
    assert sent_messages == previous_text[-len(sent_messages):]
    receipt = results[-1]["receipt"]
    assert receipt["history_count"] == len(sent_messages)
    assert receipt["artifact_ref_count"] == len(context["authorized_artifact_refs"])


def test_wire_budget_keeps_original_and_target_beyond_rolling_window(tmp_path, week02_no_network):
    wire = []
    with MidTestHost(tmp_path / "state", adapter=_capture(wire, _long_reply)) as host:
        call = api(host)
        gid = group(call)["group_id"]
        first = _ask(call, gid, 1)
        previous = [_ask(call, gid, i) for i in range(2, 11)]
        result = _answer(call, gid, 1, first)
        assert result["receipt"]["outcome"] == "publishable_text"
        assert result["input"]["sequence"] - first["reply"]["sequence"] > 16

    assert len(wire) == 11 and all(len(body) <= 65536 for body in wire)
    context = _assert_target(wire[-1], first)
    history = context["authorized_group_history"]
    assert 2 < len(history) < 15
    assert history[-1]["content"] == previous[-1]["reply"]["text"]
    assert result["receipt"]["history_count"] == len(history)
    assert result["receipt"]["artifact_ref_count"] == len(context["authorized_artifact_refs"])


def test_oversize_required_answer_context_is_not_sent_or_left_unresolved(tmp_path, week02_no_network):
    wire = []
    # The first prompt and resulting reply fit individually, but their JSON
    # representation cannot fit together when the reply is pinned as history.
    adapter = _capture(wire, _long_reply, prompts={"lead": "Lead role.\n" + "x" * 48000})
    with MidTestHost(tmp_path / "state", adapter=adapter) as host:
        call = api(host)
        gid = group(call)["group_id"]
        first = _ask(call, gid, 1)
        assert first["receipt"]["outcome"] == "publishable_text"
        rejected = _answer(call, gid, 1, first)
        receipt = rejected["receipt"]
        assert rejected["reply"] is None
        assert receipt["outcome"] == "preflight_not_sent"
        assert receipt["error_type"] == "request_too_large"
        assert receipt["request_attempts"] == 0 and receipt["request_sent"] is False
        assert receipt["history_count"] == receipt["artifact_ref_count"] == 0
        assert _answer(call, gid, 1, first) == rejected
        assert len(wire) == 1
        assert _ask(call, gid, 2)["receipt"]["outcome"] == "publishable_text"

    assert len(wire) == 2 and all(len(body) <= 65536 for body in wire)
    _, context = _context(wire[-1])
    assert first["reply"]["text"] not in {
        entry["content"] for entry in context["authorized_group_history"]
    }
