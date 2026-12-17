"""Browser-only test server with deterministic responses and no network transport."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import sleep

import httpx

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from macp.workspace.live_generic import ROLE_ORDER, LiveGenericRuns
from macp.workspace.midtest_b_receipt import COURSE_MODEL
from scripts.live_generic_server import LiveGenericServer

QUESTION = (
    "Write a tactile wayfinding guide for a community library.\n"
    "Use both Braille and raised lettering; cover the entrance, service desk, and accessible restroom. Deliver one HTML file."
)
FILE = "tactile-library.html"
GUIDE = """<!doctype html>
<html lang="en"><meta charset="utf-8"><title>Tactile Library Guide</title>
<h1>Community Library Tactile Guide</h1>
<ol>
  <li>Entrance: Mount a sign with Braille and raised lettering on a fixed wall beside the door.</li>
  <li>Service desk: Provide a tactile direction sign from the entrance, and label the desk by name.</li>
  <li>Accessible restroom: Provide a tactile direction sign at corridor turns and a label beside the door.</li>
</ol>
<p>Before installation, have Braille readers review sign positions and wording. This is not a compliance assessment.</p>
<script>window.__liveGenericCandidateRan = true;</script>
</html>"""
REPLIES = (
    "Acceptance checklist: use Braille and raised lettering at the entrance, service desk, and accessible restroom. Deliver one HTML file.",
    "Draft: install a tactile sign beside the entrance door, label the service desk, and add tactile signs at corridor turns and the restroom door.",
    "Review: Three locations are covered. Add directions from entrance to service desk and state that reader validation remains pending.",
    f"@@FILE {FILE}\n{GUIDE}\n@@END",
)


class TactileLibraryMock:
    def __init__(self, question: str = QUESTION, *, delay: float = 0) -> None:
        self.question = question
        self.delay = delay
        self.payloads: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://live-generic.invalid/v1/chat/completions"
        assert request.method == "POST"
        payload = json.loads(request.content)
        turn = len(self.payloads)
        assert payload["model"] == COURSE_MODEL and not payload["stream"]
        assert payload["chat_template_kwargs"] == {"enable_thinking": False}
        messages = payload["messages"]
        assert (
            messages[0]["role"] == "system"
            and f"You are {ROLE_ORDER[turn].title()}" in messages[0]["content"]
        )
        assert messages[-1] == {"role": "user", "content": self.question}
        assert len(messages) == (3 if turn else 2)
        if turn:
            assert messages[1]["role"] == "user"
            prefix, _, data = messages[1]["content"].partition("\n")
            assert "same-run context" in prefix
            history = json.loads(data)["authorized_group_history"]
            assert [item["role"] for item in history] == list(ROLE_ORDER[:turn])
            assert [item["text"] for item in history] == list(REPLIES[:turn])
            ids = [item["reply_id"] for item in history]
            assert (
                all(re.fullmatch(r"reply_[a-f0-9]{32}", item) for item in ids)
                and len(set(ids)) == turn
            )
        self.payloads.append(payload)
        sleep(self.delay)
        return completion(REPLIES[turn])


def completion(text: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"finish_reason": "stop", "message": {"content": text}}],
            "usage": {"prompt_tokens": 40, "completion_tokens": 15, "total_tokens": 55},
        },
    )


if __name__ == "__main__":
    state_root = ROOT / ".macp"
    state_root.mkdir(exist_ok=True)
    with TemporaryDirectory(
        prefix="live-generic-browser-", dir=state_root
    ) as temporary:
        browser_mock = TactileLibraryMock(
            question=QUESTION.replace("\n", "\r\n"), delay=0.55
        )
        runs = LiveGenericRuns(
            Path(temporary), transport=httpx.MockTransport(browser_mock)
        )
        with LiveGenericServer(runs, port=0) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            print(f"http://127.0.0.1:{server.server_port}", flush=True)
            try:
                sys.stdin.read()  # The browser check owns this process and closes its pipe.
            finally:
                server.shutdown()
                worker.join(timeout=5)
