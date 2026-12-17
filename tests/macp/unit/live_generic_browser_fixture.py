"""Browser-only test server with deterministic responses and no network transport."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import sleep

import httpx

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from macp.workspace.live_generic import LiveGenericRuns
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
PLAN = {
    "intent": "Make the community library easier to navigate.",
    "deliverable": "A tactile wayfinding guide",
    "acceptance": ["Address three locations", "Include Braille and raised lettering"],
    "roles": [
        {
            "id": "access",
            "name": "Access Specialist",
            "responsibility": "Specify tactile cues.",
            "capabilities": ["Braille"],
        },
        {
            "id": "routes",
            "name": "Route Designer",
            "responsibility": "Describe accessible routes.",
        },
    ],
    "steps": [
        {"id": "signs", "role": "access", "task": "Design signs."},
        {"id": "path", "role": "routes", "task": "Trace the path."},
        {
            "id": "check",
            "role": "access",
            "task": "Check the route against the signs.",
            "depends_on": ["signs", "path"],
        },
    ],
}
FEEDBACK = "Add directions from the entrance to the service desk."
REVISED = (
    "Use tactile markers from the entrance to the service desk and at corridor turns."
)
WORK = {
    "signs": {"text": "Use Braille and raised lettering."},
    "path": {
        "text": "Start at the service desk, then follow the corridor to the restroom."
    },
    "check": {
        "text": "The start of the route is missing.",
        "messages": [{"kind": "feedback", "target_step": "path", "text": FEEDBACK}],
    },
}
FINAL = f"@@FILE {FILE}\n{GUIDE}\n@@END"


def assignment(system: str) -> str:
    if system.startswith("Plan this task"):
        return "planning"
    if system.startswith("Synthesize the final"):
        return "synthesis"
    return json.loads(system.split("\nAssignment: ", 1)[1].splitlines()[0])["step_id"]


def previous(payload: dict) -> list:
    if len(payload["messages"]) == 2:
        return []
    return json.loads(payload["messages"][1]["content"].partition("\n")[2])[
        "authorized_group_history"
    ]


class TactileLibraryMock:
    """Identify requests by the assignment, not by arrival order."""

    def __init__(self, question: str | None = None, *, delay: float = 0) -> None:
        self.question = question
        self.delay = delay
        self.payloads: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        payload = json.loads(request.content)
        assert not payload["stream"]
        messages = payload["messages"]
        if self.question:
            assert messages[-1] == {"role": "user", "content": self.question}
        system = messages[0]["content"]
        step = assignment(system)
        self.payloads.append(payload)
        sleep(self.delay)
        if step == "planning":
            return completion(json.dumps(PLAN))
        if step in WORK:
            if step == "check":
                assert [x["step_id"] for x in previous(payload)] == ["signs", "path"]
            else:
                assert not previous(payload)
            return completion(json.dumps(WORK[step]))
        if step.startswith("revision_"):
            assert FEEDBACK in system
            assert [x["step_id"] for x in previous(payload)] == ["path", "check"]
            return completion(REVISED)
        assert step == "synthesis"
        assert [x["text"] for x in previous(payload)] == [
            WORK["signs"]["text"],
            REVISED,
            WORK["check"]["text"],
        ]
        return completion(FINAL)


def completion(text: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"finish_reason": "stop", "message": {"content": text}}],
            "usage": {"prompt_tokens": 40, "completion_tokens": 15, "total_tokens": 55},
        },
    )


class ControlsMock(TactileLibraryMock):
    """Exercise additional browser controls on the same loopback-only transport."""

    def __init__(self) -> None:
        super().__init__(delay=0.25)
        self.attempts: Counter[tuple[str, str]] = Counter()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        messages = json.loads(request.content)["messages"]
        question = messages[-1]["content"]
        if not question.startswith("Offline controls: "):
            return super().__call__(request)
        case = question.removeprefix("Offline controls: ")
        system = messages[0]["content"]
        if system.startswith("Review the latest"):
            return completion(
                json.dumps(
                    {
                        "criteria": [
                            {"index": i, "status": "met", "reason": criterion}
                            for i, criterion in enumerate(PLAN["acceptance"])
                        ],
                        "conflicts": [],
                        "additional_steps": [],
                    }
                )
            )
        step = assignment(system)
        self.attempts[case, step] += 1
        attempt = self.attempts[case, step]
        if step == "planning":
            if case == "automatic":
                return completion(json.dumps({**PLAN, "output": {"extension": "html"}}))
            if case == "partial":
                steps = [*PLAN["steps"][:2], {**PLAN["steps"][2], "optional": True}]
                return completion(json.dumps({**PLAN, "steps": steps}))
            return completion(json.dumps(PLAN))
        if step == "synthesis":
            return completion(FINAL)
        if step == "signs" and attempt == 1:
            if case == "unknown":
                raise httpx.ReadTimeout("No response", request=request)
            if case == "resume":
                raise httpx.ConnectError("Not sent", request=request)
        if step == "signs" and case == "automatic" and attempt == 1:
            return completion(
                json.dumps(
                    {
                        "tool_calls": [
                            {
                                "name": "data.analyze",
                                "arguments": {"values": [1, 2, 3]},
                            },
                            {
                                "name": "file.write",
                                "arguments": {
                                    "filename": "signs.txt",
                                    "content": WORK["signs"]["text"],
                                },
                            },
                        ]
                    }
                )
            )
        if step == "check":
            if case == "partial" and attempt == 1:
                raise httpx.ConnectError("Optional step unavailable", request=request)
            return completion(json.dumps({"text": "The route includes tactile signs."}))
        return completion(json.dumps(WORK[step]))


if __name__ == "__main__":
    state_root = ROOT / ".macp"
    state_root.mkdir(exist_ok=True)
    with TemporaryDirectory(
        prefix="live-generic-browser-", dir=state_root
    ) as temporary:
        browser_mock = ControlsMock()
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
