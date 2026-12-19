"""Truncated replies must never be mistaken for finished work."""

import json
import shutil
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest

from macp.workspace.live_generic import LiveGenericRuns, RunProblem
from macp.workspace.live_generic_hkgai import GenericConfig, GenericProvider
from macp.workspace.live_segments import MAX_SEGMENTS, generate

pytestmark = pytest.mark.usefixtures("week02_no_network")


def completion(text, finish="stop"):
    return httpx.Response(
        200, json={"choices": [{"finish_reason": finish, "message": {"content": text}}]}
    )


def at(prefix):
    return f"@@CONTINUE {len(prefix.encode('utf-8'))}"


def run(handle, *, kind="work", **options):
    provider = GenericProvider(httpx.MockTransport(handle))
    return generate(
        provider,
        role="member",
        kind=kind,
        system="Draft a guide.",
        question="Write a guide to local materials.",
        previous=[],
        **options,
    )


def test_length_and_explicit_segments_are_position_checked_and_joined():
    prefix = "A café guide\n"
    part = "Ingredient: crème"
    requests = []

    def handle(request):
        messages = json.loads(request.content)["messages"]
        requests.append(messages)
        assert messages[0]["content"].count("at most 4500 visible tokens") == 1
        if len(requests) == 1:
            assert "@@CONTINUE" not in messages[0]["content"]
            return completion(prefix + "@@MORE")
        previous = prefix if len(requests) == 2 else prefix + part
        assert messages[-2] == {"role": "assistant", "content": previous}
        assert messages[-1]["content"].endswith(at(previous))
        system = messages[0]["content"]
        assert system.endswith(at(previous)) and system.count("@@CONTINUE") == 1
        assert previous not in system
        if len(requests) == 2:
            return completion(at(previous) + "\n" + part, "length")
        return completion(at(previous) + "\n fraîche.")

    result = run(handle, long_form=True)
    assert result.text == prefix + part + " fraîche."
    assert len(requests) == len(result.receipts) == 3
    assert not result.checkpoint and result.error is None
    assert result.receipts[1]["error_type"] == "truncated_reply"


def test_reopened_fenced_json_is_not_spliced_after_a_partial_escape():
    fence = chr(96) * 3
    opening = fence + 'json\n{"text":"'
    prefix = opening + "café " * 1000 + 'Building a map: {\\"'
    restarted = opening + 'map: {\\"name\\": \\"north\\"}"}\n' + fence
    calls = []

    def handle(request):
        calls.append(json.loads(request.content)["messages"])
        if len(calls) == 1:
            return completion(prefix, "length")
        return completion(restarted)

    result = run(handle, long_form=True)
    assert len(calls) == len(result.receipts) == 2
    assert calls[1][0]["content"].endswith(at(prefix))
    assert "Do not reopen a code fence" in calls[1][0]["content"]
    assert result.error == "invalid_continuation" and not result.text
    assert result.checkpoint == prefix and result.rejected == restarted


@pytest.mark.parametrize("kind", ["work", "revision", "synthesis"])
def test_split_literal_blocks_preserve_whitespace_and_do_not_reopen(kind):
    header = "@@FILE guide.md" if kind == "synthesis" else "@@WORK"
    prefix = header + "\r\nFirst café.\r\n"
    suffix = '    Leave indentation and "quotes" intact.\r\n@@END'
    requests = []

    def handle(request):
        messages = json.loads(request.content)["messages"]
        requests.append(messages)
        if len(requests) == 1:
            return completion(prefix + "@@MORE\r\n")
        return completion(at(prefix) + "\r\n" + suffix)

    result = run(handle, kind=kind, long_form=True)
    assert result.text == prefix + suffix
    assert len(requests) == 2
    prompt = requests[-1][0]["content"]
    assert "Do not repeat its header" in prompt and prompt.endswith(at(prefix))
    assert "First café." not in prompt


_PAGE_START = (
    "@@FILE dashboard.html\r\n<!doctype html>\r\n"
    "<html><body><h1>Café usage — daily overview</h1>\r\n"
    + ("<div>Average: 26 °C</div>\r\n" * 50)
)


@pytest.mark.parametrize("header", ["@@FILE dashboard.html", "  @@WORK"])
@pytest.mark.parametrize("legacy", [False, True])
def test_malformed_synthesis_prefix_is_never_checkpointed_or_continued(header, legacy):
    broken = _PAGE_START + header + "\r\n<html><body><script>function draw() {"
    calls = []

    def handle(request):
        calls.append(request)
        assert len(calls) == 1 and not legacy
        return completion(broken, "length")

    def admit():
        assert not calls and not legacy, "Reserved a continuation of a broken file."
        return True

    result = run(
        handle,
        kind="synthesis",
        prefix=broken if legacy else "",
        admit=admit,
        on_fragment=lambda *_: pytest.fail("Saved a broken checkpoint."),
    )
    assert result.error == "invalid_artifact" and result.text is None
    assert result.rejected == broken and not result.checkpoint
    assert len(result.receipts) == len(calls) == (0 if legacy else 1)


def test_nested_header_after_valid_offset_rejects_the_full_incomplete_file():
    suffix = "<section>Details</section>\n@@FILE details.html\n<html>\n"
    replies = iter(
        [
            completion(_PAGE_START, "length"),
            completion(at(_PAGE_START) + "\n" + suffix + "@@MORE"),
        ]
    )
    saved = []
    result = run(
        lambda _: next(replies),
        kind="synthesis",
        long_form=True,
        on_fragment=lambda text, _: saved.append(text),
    )
    assert result.error == "invalid_artifact" and result.text is None
    assert result.rejected == _PAGE_START + suffix and not result.checkpoint
    assert saved == [_PAGE_START] and len(result.receipts) == 2


def test_complete_synthesis_still_reaches_the_ordinary_artifact_validator():
    raw = _PAGE_START + "@@FILE second.html\n</body></html>\n@@END"
    result = run(lambda _: completion(raw), kind="synthesis")
    assert result.text == raw and result.error is None
    assert not result.rejected and not result.checkpoint


def test_work_is_not_reclassified_as_a_malformed_synthesis_on_unknown_delivery():
    prefix = _PAGE_START + "@@FILE second.html\n"

    def handle(_):
        raise httpx.ReadTimeout("Unknown delivery.")

    result = run(handle, kind="work", prefix=prefix)
    assert result.text is None and result.checkpoint == prefix
    assert len(result.receipts) == 1 and result.receipts[0]["outcome"] == "send_unknown"


@pytest.mark.parametrize(
    "suffix",
    [
        "@@WORK\nRestarted.\n@@END",
        "@@FILE guide.md\nRestarted.\n@@END",
        "More.\n@@CONTINUE 0\nEnd.\n@@END",
        "More.\n@@MORE\nMore.\n@@END",
        "More.\n@@END\n@@MORE",
        "\t \r\n",
    ],
)
def test_correct_offset_cannot_authorize_restarts_or_stray_markers(suffix):
    prefix = "@@WORK\nFirst café.\n"
    raw = at(prefix) + "\n" + suffix
    result = run(lambda _: completion(raw), prefix=prefix, long_form=True)
    assert result.error == "invalid_continuation" and result.text is None
    assert result.checkpoint == prefix and result.rejected == raw
    assert len(result.receipts) == 1


def test_only_an_unambiguous_exact_seam_can_replace_the_position_header():
    tail = "This substantive line identifies a unique position."
    prefix = "@@WORK\nIntro.\n" + tail
    ending = "\nConclusion.\n@@END"
    for echoed in (tail, prefix):
        result = run(lambda _, seam=echoed: completion(seam + ending), prefix=prefix)
        assert result.text == prefix + ending
    repeated = prefix + "\n" + tail
    result = run(lambda _: completion(tail + ending), prefix=repeated)
    assert result.error == "invalid_continuation" and result.checkpoint == repeated


@pytest.mark.parametrize(
    "bad",
    ["@@CONTINUE 0\nmore", "a continuation with no position", "unfinished"],
)
def test_rejected_seam_fails_closed_and_saves_prior_fragment(bad):
    replies = iter([completion("unfinished", "length"), completion(bad)])
    result = run(lambda _: next(replies))
    assert result.error == "invalid_continuation" and result.text is None
    assert result.checkpoint == "unfinished" and len(result.receipts) == 2


def test_exhausted_segments_and_manual_continuation():
    def handle(req):
        messages = json.loads(req.content)["messages"]
        line = messages[-1]["content"].splitlines()[-1]
        return completion(
            line + "\nnext" if line.startswith("@@CONTINUE") else "start", "length"
        )

    result = run(handle)
    assert result.text is None and result.error == "truncated_reply"
    assert len(result.receipts) == MAX_SEGMENTS
    assert result.checkpoint == "start" + "next" * (MAX_SEGMENTS - 1)
    resumed = run(
        lambda _: completion(at(result.checkpoint) + "\nend"),
        prefix=result.checkpoint,
    )
    assert resumed.text == result.checkpoint + "end" and len(resumed.receipts) == 1


def test_no_automatic_resend_on_uncertain_continuation_or_exhausted_global_budget():
    calls = []

    def handle(_):
        calls.append(1)
        if len(calls) == 1:
            return completion("draft", "length")
        raise httpx.ReadTimeout("unknown delivery")

    result = run(handle)
    assert result.text is None and result.checkpoint == "draft"
    assert len(calls) == 2 and result.receipts[-1]["outcome"] == "send_unknown"
    calls.clear()
    result = run(handle, admit=lambda: len(calls) < 1)
    assert result.text is None and result.error == "request_budget_exhausted"
    assert len(calls) == 1 and result.checkpoint == "draft"


def test_cross_segment_secret_cannot_be_published_or_saved():
    prefix = "first-"
    suffix = "second"
    replies = iter(
        [completion(prefix, "length"), completion(at(prefix) + "\n" + suffix)]
    )
    settings = GenericConfig(
        model="mock-model", api_key=prefix + suffix, base_url="https://api.deepseek.com"
    )
    result = generate(
        GenericProvider(httpx.MockTransport(lambda _: next(replies)), config=settings),
        role="member",
        kind="work",
        system="Draft",
        question="Guide",
        previous=[],
    )
    assert result.error == "reply_contains_credential"
    assert result.text is None and not result.checkpoint
    assert prefix + suffix not in repr(result)


@pytest.mark.parametrize("framing", ["json", "fenced", "literal"])
def test_end_to_end_split_products_and_html_are_validated_and_receipted(
    tmp_path, framing
):
    plan = {
        "intent": "Publish a guide.",
        "deliverable": "An HTML page.",
        "acceptance": ["Complete page."],
        "roles": [{"id": "maker", "name": "Maker", "responsibility": "Write."}],
        "steps": [{"id": "draft", "role": "maker", "task": "Draft."}],
        "long_form": True,
    }
    text = 'Local food: "café".'
    product = json.dumps({"text": text}, ensure_ascii=False)
    if framing == "fenced":
        fence = chr(96) * 3
        product = f"{fence}json\n{product}\n{fence}"
    elif framing == "literal":
        product = f"@@WORK\n{text}\n@@END"
    # In JSON the byte before this quotation mark is an escape character.
    cut = product.index('"', product.index("café"))
    draft = product[:cut]
    page = "@@FILE page.html\n<html><head><title>Café</title></head><body>"
    replies = iter(
        [
            completion(json.dumps(plan)),
            completion(draft, "length"),
            completion(at(draft) + "\n" + product[cut:]),
            completion(page, "length"),
            completion(at(page) + "\nCafé.</body></html>\n@@END"),
        ]
    )
    runs = LiveGenericRuns(
        tmp_path, transport=httpx.MockTransport(lambda _: next(replies))
    )
    run_id = uuid4().hex
    runs.submit(run_id, "Publish a guide.")
    deadline = monotonic() + 5
    while monotonic() < deadline:
        state = runs.status(run_id)
        if state["status"] in ("succeeded", "failed", "blocked"):
            break
        sleep(0.01)
    assert state["status"] == "succeeded", state["issue"]
    assert state["stages"][1]["reply"]["text"] == text
    assert len(state["stages"][-1]["receipts"]) == 2
    assert runs.download(run_id) == ("page.html", state["answer"].encode())
    assert state["answer"].endswith("Café.</body></html>")
    events = (tmp_path / run_id / "events.jsonl").read_bytes().splitlines()
    assert sum(json.loads(row)["event"] == "provider_receipt" for row in events) == 5


def test_interrupted_continuation_recovers_only_after_explicit_acknowledgement(
    tmp_path,
):
    plan = {
        "intent": "Make a map.",
        "deliverable": "Directions.",
        "acceptance": ["One route."],
        "roles": [{"id": "writer", "name": "Writer", "responsibility": "Write."}],
        "steps": [{"id": "draft", "role": "writer", "task": "Draft."}],
    }
    run_id = uuid4().hex
    root, restart = tmp_path / "source", tmp_path / "snapshot"
    prefix = '{"text":"Walk east'
    sends = []

    def handle(request):
        sends.append(json.loads(request.content)["messages"])
        if len(sends) == 1:
            return completion(json.dumps(plan))
        if len(sends) == 2:
            return completion(prefix, "length")
        if len(sends) == 3:
            shutil.copytree(root / run_id, restart / run_id)
            raise httpx.ReadTimeout("Interrupted")
        if len(sends) == 4:
            return completion(at(prefix) + '\n."}')
        return completion("@@FILE route.md\nWalk east.\n@@END")

    def stopped(runs):
        deadline = monotonic() + 5
        while monotonic() < deadline:
            state = runs.status(run_id)
            if state["status"] in {"blocked", "failed", "succeeded"}:
                return state
            sleep(0.01)
        pytest.fail("Run did not stop.")

    transport = httpx.MockTransport(handle)
    original = LiveGenericRuns(root, transport=transport)
    original.submit(run_id, "Make a map.")
    assert stopped(original)["status"] == "blocked"
    recovered = LiveGenericRuns(restart, transport=transport)
    assert recovered.status(run_id)["issue"]["code"] == "run_interrupted"
    with pytest.raises(RunProblem, match="unknown_delivery"):
        recovered.control(run_id, "resume")
    assert len(sends) == 3
    recovered.control(run_id, "retry", step_id="draft", acknowledge_unknown=True)
    result = stopped(recovered)
    assert result["status"] == "succeeded"
    assert len(sends) == result["calls"] == 5
    assert sends[3][-2] == {"role": "assistant", "content": prefix}
    assert len(result["stages"][1]["receipts"]) == 2
    assert result["stages"][1]["reply"]["text"] == "Walk east."
