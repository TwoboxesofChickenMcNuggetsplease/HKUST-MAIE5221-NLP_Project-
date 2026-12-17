"""Offline checks for artifact boundaries and interrupted receipt persistence."""

from threading import Barrier, Event

import httpx
import pytest
from test_live_recovery import PARALLEL, Scenario, _by_id, _completion_with_limit

from macp.workspace import live_execution
from macp.workspace.live_generic import RunProblem

pytestmark = pytest.mark.usefixtures("week02_no_network")


@pytest.mark.parametrize(
    "marker", ["@@WORK", " \t@@WORK", "  @@FILE b.txt", "\t@@END  "]
)
def test_complete_nested_file_never_publishes(tmp_path, marker):
    bad = f"@@FILE a.txt\r\nFirst.\r\n{marker}\r\nSecond.\r\n@@END"
    case = Scenario(tmp_path, synthesis=[bad])
    case.start()
    state = case.wait("failed")
    assert state["issue"]["code"] == "invalid_artifact"
    assert case.counts() == {"planning": 1, "draft": 1, "synthesis": 3}
    assert state["artifact"] is None and state["answer"] is None
    assert case.runs.download(case.run_id) is None
    assert not (tmp_path / case.run_id / "artifact").exists()


def test_complete_nested_file_repair_preserves_inline_marker_examples(tmp_path):
    bad = "@@FILE a.txt\nFirst.\n@@WORK\nSecond.\n@@END"
    body = "Inline @@WORK and @@FILE examples.\n@@WORKSHOP\n@@FILES"
    case = Scenario(tmp_path, synthesis=[bad, f"@@FILE a.txt\n{body}\n@@END"])
    case.start()
    state = case.wait()
    assert case.counts() == {"planning": 1, "draft": 1, "synthesis": 2}
    assert state["stages"][-1]["diagnostics"][0]["code"] == "invalid_artifact"
    assert case.runs.download(case.run_id) == ("a.txt", body.encode())


def _interrupt_first_draft_receipt(monkeypatch):
    original = live_execution._event
    interrupted = Event()

    def write(folder, event, **fields):
        if (
            event == "provider_receipt"
            and fields["step_id"] == "draft"
            and not interrupted.is_set()
        ):
            interrupted.set()
            raise OSError("Transient journal failure")
        return original(folder, event, **fields)

    monkeypatch.setattr(live_execution, "_event", write)
    return interrupted


@pytest.mark.parametrize("after_headers", [False, True])
def test_log_failure_does_not_hide_lost_continuation_or_erase_prefix(
    tmp_path, monkeypatch, after_headers
):
    class InterruptedBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"{"
            raise httpx.ReadTimeout("Interrupted body")

    failure = (
        httpx.Response(200, stream=InterruptedBody())
        if after_headers
        else httpx.ReadTimeout("Lost acknowledgement")
    )
    prefix = '{"text":"Café garden: '
    suffix = f'@@CONTINUE {len(prefix.encode())}\nasters."}}'
    case = Scenario(tmp_path, draft=[_completion_with_limit(prefix), failure, suffix])
    interrupted = _interrupt_first_draft_receipt(monkeypatch)
    case.start()
    stopped = case.wait("failed")
    assert interrupted.is_set() and stopped["issue"]["code"] == "local_storage_error"
    draft = _by_id(stopped, "draft")
    first, last = draft["receipts"]
    assert first["finish_reason"] == "length"
    assert draft["receipt"] == last and last["error_type"] == "provider_timeout"
    assert last["outcome"] == ("http_response" if after_headers else "send_unknown")
    assert draft["checkpoint"] == prefix and not draft.get("generation_id")
    assert draft["error"] == "provider_outcome_unknown"
    case.restart()
    with pytest.raises(RunProblem, match="unknown_delivery"):
        case.control("resume")
    with pytest.raises(RunProblem, match="unknown_delivery"):
        case.control("retry", step_id="draft")
    assert case.counts() == {"planning": 1, "draft": 2}
    assert case.control("retry", step_id="draft", acknowledge_unknown=True)[0]
    final = case.wait()
    assert case.counts() == {"planning": 1, "draft": 3, "synthesis": 1}
    assert case.calls["draft"][-1]["messages"][-2]["content"] == prefix
    assert _by_id(final, "draft")["receipts"][:-1] == [first, last]
    assert _by_id(final, "draft")["reply"]["text"] == "Café garden: asters."


def test_parallel_log_failure_requires_ack_for_uncollected_continuation(
    tmp_path, monkeypatch
):
    both_sending = Barrier(2, timeout=4)
    interrupted = _interrupt_first_draft_receipt(monkeypatch)

    def draft():
        both_sending.wait()
        return {"text": "Plant asters."}

    def lost():
        # Keep this future out of the first completed batch so the coordinator
        # aborts on the sibling's event write before collecting this outcome.
        both_sending.wait()
        assert interrupted.wait(4)
        raise httpx.ReadTimeout("Lost acknowledgement")

    prefix = '{"text":"Asters'
    suffix = f'@@CONTINUE {len(prefix.encode())}\n."}}'
    case = Scenario(
        tmp_path,
        PARALLEL,
        draft=[draft],
        plants=[_completion_with_limit(prefix), lost, suffix],
    )
    case.start()
    stopped = case.wait("failed")
    plants = _by_id(stopped, "plants")
    assert stopped["issue"]["code"] == "local_storage_error"
    assert plants["error"] == "provider_outcome_unknown" and plants["generation_id"]
    assert plants["receipt"] is None
    case.restart()
    with pytest.raises(RunProblem, match="unknown_delivery"):
        case.control("resume")
    with pytest.raises(RunProblem, match="unknown_delivery"):
        case.control("retry", step_id="plants")
    assert case.counts() == {"planning": 1, "draft": 1, "plants": 2}
    assert case.control("retry", step_id="plants", acknowledge_unknown=True)[0]
    # The separately failed draft still needs its own recovery.
    state = case.wait("failed")
    assert _by_id(state, "plants")["reply"]["text"] == "Asters."
    assert case.calls["plants"][-1]["messages"][-2]["content"] == prefix
    assert case.counts() == {"planning": 1, "draft": 1, "plants": 3}
