"""Offline integration tests for the 8773 coordinator and its durable controls."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from threading import Event, Lock
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest
from live_generic_browser_fixture import assignment, completion, previous

from macp.workspace.live_generic import LiveGenericRuns, RunProblem
from macp.workspace.live_generic_hkgai import HKCHAT_BASE_URL, HKCHAT_MODEL

pytestmark = pytest.mark.usefixtures("week02_no_network")

QUESTION = "Write a concise guide to restoring a community garden."
FINAL = "@@FILE guide.md\nPlant a pollinator border.\n@@END"
AUTHOR = {"id": "author", "name": "Author", "responsibility": "Draft the guide."}
PLANNER = {"id": "gardener", "name": "Gardener", "responsibility": "Choose plants."}
SINGLE = {
    "intent": "Restore the garden",
    "deliverable": "Garden guide",
    "acceptance": ["Describe the first planting."],
    "roles": [AUTHOR],
    "steps": [{"id": "draft", "role": "author", "task": "Write the first section."}],
}
PARALLEL = {
    **SINGLE,
    "roles": [AUTHOR, PLANNER],
    "steps": [
        *SINGLE["steps"],
        {"id": "plants", "role": "gardener", "task": "Choose plants."},
        {
            "id": "merge",
            "role": "author",
            "task": "Incorporate the plant list.",
            "depends_on": ["draft", "plants"],
        },
    ],
}
MISSING_PLANTS = {
    "criteria": [{"index": 0, "status": "gap", "reason": "No perennial selected."}],
    "conflicts": [],
    "additional_steps": [],
}
PLANTS_SELECTED = {
    "criteria": [{"index": 0, "status": "met", "reason": "Asters are specified."}],
    "conflicts": [],
    "additional_steps": [],
}


class Scenario:
    """Script responses by assignment ID, independently of worker ordering."""

    def __init__(self, root: Path, plan: dict = SINGLE, **script) -> None:
        self.root = root
        self.run_id = uuid4().hex
        self.calls: dict[str, list[dict]] = defaultdict(list)
        self.lock = Lock()
        self.script = {"planning": [plan], "synthesis": [FINAL], **script}
        self.restart()

    def restart(self) -> None:
        self.runs = LiveGenericRuns(self.root, transport=httpx.MockTransport(self))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        system = payload["messages"][0]["content"]
        step = (
            "review" if system.startswith("Review the latest") else assignment(system)
        )
        if step.startswith("revision_"):
            step = "revision"
        with self.lock:
            self.calls[step].append(payload)
            sequence = self.script.get(step, [{"text": step}])
            result = sequence[min(len(self.calls[step]) - 1, len(sequence) - 1)]
        if callable(result):
            result = result()
        if isinstance(result, Exception):
            raise result
        if isinstance(result, httpx.Response):
            return result
        return completion(json.dumps(result) if isinstance(result, dict) else result)

    def counts(self) -> dict[str, int]:
        return {step: len(entries) for step, entries in self.calls.items() if entries}

    def wait(self, status: str = "succeeded") -> dict:
        deadline = monotonic() + 6
        while monotonic() < deadline:
            snapshot = self.runs.status(self.run_id)
            if snapshot["status"] not in {"queued", "planning", "running", "retrying"}:
                assert snapshot["status"] == status, snapshot["issue"]
                return snapshot
            sleep(0.01)
        pytest.fail(f"Timed out waiting for {status}: {self.counts()}")

    def start(self, question: str = QUESTION, **kwargs) -> None:
        assert self.runs.submit(self.run_id, question, **kwargs)[0]

    def control(self, action: str, **kwargs) -> tuple[bool, dict]:
        return self.runs.control(self.run_id, action, **kwargs)


def _by_id(state: dict, step: str) -> dict:
    return next(s for s in state["stages"] if s["id"] == step)


def test_search_uses_the_approved_preview_not_another_gateways_key(tmp_path):
    url = "https://example.org/gardens"
    requests = []

    class SearchScenario(Scenario):
        def __call__(self, request):
            requests.append(request)
            if request.url.path == "/v1/tools/search":
                return httpx.Response(
                    200, json={"results": [{"url": url, "content": "Plant asters."}]}
                )
            return super().__call__(request)

    grant = {"author": ["deepseek.search"]}
    case = SearchScenario(
        tmp_path,
        draft=[
            {
                "tool_calls": [
                    {"name": "deepseek.search", "arguments": {"query": "asters"}}
                ]
            },
            {"text": f"We searched the web. Plant asters. Source: {url}"},
        ],
        synthesis=[f"@@FILE guide.md\nPlant asters. Source: {url}\n@@END"],
    )
    case.runs.configure(
        {
            "base_url": "https://api.deepseek.com",
            "api_key": "mock-first-key",
            "model": "mock",
        }
    )
    case.start(preview=True)
    case.wait("awaiting_confirmation")
    assert len(requests) == 1 and "deepseek.search" not in requests[0].content.decode()
    case.runs.configure(
        {"base_url": HKCHAT_BASE_URL, "api_key": "mock-second-key", "model": "mock"}
    )
    case.runs.confirm(case.run_id, tool_grants=grant)
    final = case.wait()
    assert final["calls"] == 4
    assert len(requests) == 5
    assert all(
        r.url.host == "api.deepseek.com"
        and r.headers["authorization"] == "Bearer mock-first-key"
        for r in requests
    )
    assert "deepseek.search" in requests[1].content.decode()
    assert requests[2].url.path == "/v1/tools/search"
    assert "Plant asters." in requests[3].content.decode()
    assert final["quality"]["artifact"]["citations"] == [
        {
            "url": url,
            "status": "retrieved",
            "operation_ids": [final["evidence"][0]["operation_id"]],
        }
    ]
    assert "mock-first-key" not in json.dumps(final)

    case.run_id = uuid4().hex
    case.start(preview=True)
    case.wait("awaiting_confirmation")
    with pytest.raises(RunProblem, match="invalid_grants"):
        case.runs.confirm(case.run_id, tool_grants=grant)
    assert len(requests) == 6
    assert requests[-1].headers["authorization"] == "Bearer mock-second-key"
    assert (
        not {"thinking", "reasoning_effort", "tools"}
        & json.loads(requests[-1].content).keys()
    )
    assert "deepseek.search" not in requests[-1].content.decode()


_PUBLIC_STEP = {**SINGLE["steps"][0], "needs_public_evidence": True}
_PUBLIC_URL = "https://example.org/asters"
_SEARCH_CALL = {
    "tool_calls": [{"name": "deepseek.search", "arguments": {"query": "asters"}}]
}
_PUBLIC_PAGE = {"url": _PUBLIC_URL, "content": "Asters support pollinators."}


class _EvidenceScenario(Scenario):
    """Count actual search requests separately from model calls and tool receipts."""

    def __init__(self, root, plan, *, results, **script):
        self.queries = []
        self.results = results
        super().__init__(root, plan, **script)
        self.runs.configure(_DEEPSEEK)

    def __call__(self, request):
        if request.url.path == "/v1/tools/search":
            self.queries.append(json.loads(request.content)["query"])
            return httpx.Response(200, json={"results": self.results})
        return super().__call__(request)

    def approve(self, *roles, **options):
        self.start(preview=True, **options)
        preview = self.wait("awaiting_confirmation")
        assert preview["plan"]["steps"][0]["needs_public_evidence"] is True
        assert not self.queries and not preview["evidence"]
        assert self.counts() == {"planning": 1}
        prompt = self.prompt("planning")
        assert "needs_public_evidence" in prompt and "deepseek.search" not in prompt
        grants = {role: ["deepseek.search"] for role in roles}
        assert self.runs.confirm(self.run_id, tool_grants=grants)[0]

    def prompt(self, step, index=0):
        return self.calls[step][index]["messages"][0]["content"]


def test_public_evidence_accepts_search_page_with_query_and_fragment(tmp_path):
    from scripts.check_live_generic_acceptance import audit_run

    url = _PUBLIC_URL + "?article_id=7&lang=en"
    case = _EvidenceScenario(
        tmp_path,
        {**SINGLE, "steps": [_PUBLIC_STEP]},
        results=[
            {**_PUBLIC_PAGE, "url": url + "&utm_medium=feed#planting"},
            {"url": _PUBLIC_URL + "?token=hidden", "content": "discarded"},
            {"url": "http://example.org/", "snippet": "discarded"},
        ],
        draft=[_SEARCH_CALL, {"text": f"Asters support pollinators. Source: {url}"}],
        synthesis=[f"@@FILE guide.md\nAsters support pollinators. {url}\n@@END"],
    )
    case.approve("author")
    state = case.wait()
    assert case.queries == ["asters"]
    assert '"name":"deepseek.search","arguments":{"query":' in case.prompt("draft")
    assert "Cite the exact retrieved URLs" in case.prompt("draft", 1)
    assert "evidence_gaps" not in state["quality"]
    (event,) = state["evidence"]
    assert json.loads(event["output"])["unsafe_url_reasons"] == {
        "query": 1,
        "not_https": 1,
    }
    assert state["quality"]["artifact"]["citations"] == [
        {"url": url, "status": "retrieved", "operation_ids": [event["operation_id"]]}
    ]
    audit = audit_run(tmp_path, case.run_id, require_retrieved=True)
    assert audit["retrieved_sources"] == 1 and audit["issues"] == ["httpx_mock"]
    _, export = case.runs.attachment(case.run_id, "export")
    assert not any(t in export for t in (b"token=hidden", b"discarded", b"utm_medium"))


@pytest.mark.parametrize("grant", [False, True], ids=["no-grant", "unused-grant"])
def test_public_evidence_requirement_never_forces_search(tmp_path, grant):
    case = _EvidenceScenario(
        tmp_path,
        {**SINGLE, "steps": [_PUBLIC_STEP]},
        results=[_PUBLIC_PAGE],
        draft=[{"text": "Asters are a proposal. Public evidence is missing."}],
        review=[PLANTS_SELECTED],
    )
    case.approve(*(["author"] if grant else []), quality_review=True)
    final = case.wait("partial_success")
    assert case.counts() == {"planning": 1, "draft": 1, "review": 1, "synthesis": 1}
    assert case.queries == final["evidence"] == []
    prompt = case.prompt("draft")
    if grant:
        assert "one minimal public query with deepseek.search" in prompt
        assert "no safe public query exists" in prompt
    else:
        assert "deepseek.search" not in prompt
        assert "public page evidence is unavailable" in prompt
    assert final["quality"]["review"] == PLANTS_SELECTED
    assert not final["quality"]["omissions"]
    assert final["quality"]["evidence_gaps"] == [
        {"step_id": "draft", "stage_id": "draft", "reason": "not_retrieved"}
    ]
    assert final["issue"]["code"] == "incomplete_delivery"
    assert "missing public evidence" in case.prompt("synthesis")
    assert "not_retrieved" in case.prompt("synthesis")
    assert case.runs.download(case.run_id)


def test_public_evidence_cannot_use_another_roles_search_grant(tmp_path):
    case = _EvidenceScenario(
        tmp_path,
        {**PARALLEL, "steps": [_PUBLIC_STEP, PARALLEL["steps"][1]]},
        results=[_PUBLIC_PAGE],
        draft=[_SEARCH_CALL, {"text": "No supporting page available."}],
    )
    case.approve("gardener")
    final = case.wait("partial_success")
    assert not case.queries
    assert "deepseek.search" not in case.prompt("draft")
    assert "deepseek.search" in case.prompt("plants")
    assert "one minimal public query" not in case.prompt("plants")
    (denied,) = final["evidence"]
    assert denied["role"] == "author" and denied["stage_id"] == "draft"
    assert not denied["ok"] and denied["error_code"] == "UNAUTHORIZED"
    assert not denied["external_sources"]
    (gap,) = final["quality"]["evidence_gaps"]
    assert gap["step_id"] == gap["stage_id"] == "draft"
    assert gap["reason"] == "not_retrieved"


@pytest.mark.parametrize(
    "results",
    [[], [{"url": _PUBLIC_URL, "snippet": "Asters are a possibility."}]],
    ids=["empty", "snippet"],
)
def test_public_evidence_requires_page_content_not_a_search_receipt(tmp_path, results):
    case = _EvidenceScenario(
        tmp_path,
        {**SINGLE, "steps": [_PUBLIC_STEP]},
        results=results,
        draft=[_SEARCH_CALL, {"text": "No supporting page available."}],
        synthesis=[f"@@FILE guide.md\nUnverified lead: {_PUBLIC_URL}\n@@END"],
    )
    case.approve("author")
    final = case.wait("partial_success")
    assert case.counts() == {"planning": 1, "draft": 2, "synthesis": 1}
    assert case.queries == ["asters"]
    (receipt,) = final["evidence"]
    assert receipt["ok"] and receipt["stage_id"] == "draft"
    statuses = [r["status"] for r in receipt["external_sources"]]
    assert statuses == ["snippet"] * len(results)
    assert "Do not repeat the request" in case.prompt("draft", 1)
    assert "one minimal public query" not in case.prompt("draft", 1)
    assert final["quality"]["evidence_gaps"] == [
        {"step_id": "draft", "stage_id": "draft", "reason": "no_page_content"}
    ]
    assert final["quality"]["artifact"]["citations"] == [
        {"url": _PUBLIC_URL, "status": "unverified", "operation_ids": []}
    ]


@pytest.mark.parametrize("search_on_revision", [False, True])
def test_public_evidence_revision_inherits_or_fills_its_own_gap(
    tmp_path, search_on_revision
):
    feedback = {"kind": "revision", "target_step": "draft", "text": "Cite a source."}
    draft = [{"text": "Consider asters."}]
    revision = [{"text": f"Asters support pollinators. Source: {_PUBLIC_URL}"}]
    (revision if search_on_revision else draft).insert(0, _SEARCH_CALL)
    case = _EvidenceScenario(
        tmp_path,
        {**PARALLEL, "steps": [_PUBLIC_STEP, PARALLEL["steps"][1]]},
        results=[_PUBLIC_PAGE],
        draft=draft,
        plants=[{"text": "Consider perennials.", "messages": [feedback]}],
        revision=revision,
        synthesis=[
            f"@@FILE guide.md\nAsters support pollinators. {_PUBLIC_URL}\n@@END"
        ],
    )
    case.approve("author")
    final = case.wait()
    amended = next(s for s in final["stages"] if s["kind"] == "revision")
    assert amended["replaces"] == "draft"
    assert case.queries == ["asters"]
    (receipt,) = final["evidence"]
    assert receipt["role"] == "author" and receipt["ok"]
    assert receipt["stage_id"] == (amended["id"] if search_on_revision else "draft")
    assert "deepseek.search" not in case.prompt("plants")
    assert "one minimal public query" in case.prompt("draft")
    assert ("one minimal public query" in case.prompt("revision")) == search_on_revision
    assert "Cite the exact retrieved URLs" in case.prompt("revision", -1)
    assert receipt["operation_id"] in case.prompt("revision", -1)
    assert "missing public evidence" not in case.prompt("synthesis")
    assert "evidence_gaps" not in final["quality"]
    assert final["quality"]["artifact"]["citations"] == [
        {
            "url": _PUBLIC_URL,
            "status": "retrieved",
            "operation_ids": [receipt["operation_id"]],
        }
    ]


def test_public_evidence_is_step_scoped_even_for_the_same_role(tmp_path):
    other = {**_PUBLIC_STEP, "id": "other", "task": "Check planting depth."}
    case = _EvidenceScenario(
        tmp_path,
        {**SINGLE, "steps": [_PUBLIC_STEP, other]},
        results=[_PUBLIC_PAGE],
        draft=[_SEARCH_CALL, {"text": "Asters support pollinators."}],
        other=[{"text": "Planting depth unknown."}],
    )
    case.approve("author")
    final = case.wait("partial_success")
    assert case.queries == ["asters"]
    (receipt,) = final["evidence"]
    assert receipt["stage_id"] == "draft" and receipt["role"] == "author"
    assert receipt["operation_id"] not in case.prompt("other")
    assert final["quality"]["evidence_gaps"] == [
        {"step_id": "other", "stage_id": "other", "reason": "not_retrieved"}
    ]


@pytest.mark.parametrize(
    "options", [{"long_form": True}, {"output": {"extension": "html"}}]
)
def test_long_literal_repair_and_continuation_preserve_exact_inert_source(
    tmp_path, options
):
    code = r"""<script>const label = 'a "quote"'; const path = "a\\b";</script>"""
    action = '{"tool_calls":[{"name":"file.write","arguments":{}}]}'
    prefix = f"@@WORK\n{code}\n"
    case = Scenario(
        tmp_path,
        {**SINGLE, **options},
        synthesis=[
            "@@FILE answer.html\n<!doctype html><html><body>Ready.</body></html>\n@@END"
            if "output" in options
            else FINAL
        ],
        draft=[
            '{"text":"bad "quotes""}',
            prefix + "@@MORE",
            f"@@CONTINUE {len(prefix.encode())}\n{action}\n@@END",
        ],
    )
    case.start()
    result = case.wait()
    assert not result["evidence"] and not result["files"]
    assert "@@WORK" in case.calls["draft"][0]["messages"][0]["content"]
    fix = case.calls["draft"][1]["messages"][0]["content"]
    assert "Invalid JSON at line" in fix and "switch to @@WORK" in fix
    assert previous(case.calls["synthesis"][0])[0]["text"] == code + "\n" + action


@pytest.mark.parametrize(
    "raw",
    [
        "@@WORK\nunfinished",
        "@@WORK\nbody\n@@END\nextra",
        "prefix\n@@WORK\nbody\n@@END",
        "@@WORK\none\n@@END\n@@WORK\ntwo\n@@END",
        "@@WORK\n@@FILE guide.md\nbody\n@@END",
        "@@WORK\n \n@@END",
        "@@WORK\nA\x00B\n@@END",
        "@@WORK\nI searched the web.\n@@END",
    ],
)
def test_literal_revision_cannot_bypass_validation(tmp_path, raw):
    feedback = {"kind": "feedback", "target_step": "plants", "text": "Change plant."}
    case = Scenario(
        tmp_path,
        {**PARALLEL, "steps": PARALLEL["steps"][:2], "long_form": True},
        draft=[{"text": "Plan", "messages": [feedback]}],
        revision=[raw, "@@WORK\r\nAsters.\r\n@@END\r\n"],
    )
    case.start()
    final = case.wait()
    assert len(case.calls["revision"]) == 2
    assert previous(case.calls["synthesis"][0])[1]["text"] == "Asters."
    assert not final["evidence"]


def test_literal_unavailable_for_short_assignments(tmp_path):
    case = Scenario(tmp_path, draft=["@@WORK\nBypass\n@@END", {"text": "Valid"}])
    case.start()
    assert _by_id(case.wait(), "draft")["reply"]["text"] == "Valid"
    assert "@@WORK" not in case.calls["draft"][0]["messages"][0]["content"]


def test_restart_resume_reuses_exact_dependencies_and_no_duplicate_handoffs(tmp_path):
    case = Scenario(
        tmp_path, PARALLEL, merge=[httpx.ConnectError("not sent"), {"text": "Ready."}]
    )
    case.start()
    blocked = case.wait("blocked")
    assert blocked["issue"]["code"] == "provider_connect_error"
    assert case.counts() == {"planning": 1, "draft": 1, "plants": 1, "merge": 1}
    assert case.runs.attachment(case.run_id, "steps", "plants")[1] == b"plants"
    assert case.runs.download(case.run_id) is None
    case.restart()
    assert case.runs.submit(case.run_id, QUESTION) == (False, blocked)
    with pytest.raises(RunProblem):
        case.control("retry", step_id="plants")
    assert case.control("resume")[0]
    finished = case.wait()
    assert case.counts() == {
        "planning": 1,
        "draft": 1,
        "plants": 1,
        "merge": 2,
        "synthesis": 1,
    }
    for step in ("draft", "plants"):
        assert _by_id(finished, step)["reply"] == _by_id(blocked, step)["reply"]
    assert previous(case.calls["merge"][0]) == previous(case.calls["merge"][1])
    assert len([m for m in finished["messages"] if m["kind"] == "handoff"]) == 2
    assert len(_by_id(finished, "merge")["receipts"]) == 2


def test_lost_acknowledgement_requires_specific_explicit_retry(tmp_path):
    case = Scenario(
        tmp_path, draft=[httpx.ReadTimeout("unknown outcome"), {"text": "Recovered."}]
    )
    case.start()
    state = case.wait("blocked")
    assert state["issue"]["code"] == "provider_outcome_unknown"
    case.restart()
    for action, kwargs in [
        ("resume", {}),
        ("retry", {"step_id": "draft"}),
        ("retry", {"step_id": "draft", "acknowledge_unknown": "yes"}),
        ("retry", {"step_id": "nonexistent", "acknowledge_unknown": True}),
    ]:
        with pytest.raises(RunProblem):
            case.control(action, **kwargs)
    assert case.counts() == {"planning": 1, "draft": 1}
    assert case.control("retry", step_id="draft", acknowledge_unknown=True)[0]
    final = case.wait()
    assert case.counts() == {"planning": 1, "draft": 2, "synthesis": 1}
    assert _by_id(final, "draft")["reply"]["text"] == "Recovered."


def test_cancel_fences_inflight_results_and_prevents_publication(tmp_path):
    entered = Event()
    release = Event()

    def late_product():
        entered.set()
        assert release.wait(5)
        return {"text": "The provider completed after cancellation."}

    case = Scenario(tmp_path, draft=[late_product])
    case.start()
    try:
        assert entered.wait(5)
        case.control("cancel")
    finally:
        release.set()
    cancelled = case.wait("cancelled")
    assert cancelled["artifact"] is None and cancelled["answer"] is None
    assert case.runs.download(case.run_id) is None
    case.restart()
    assert case.runs.status(case.run_id)["status"] == "cancelled"
    assert case.counts() == {"planning": 1, "draft": 1}


@pytest.mark.parametrize("stage", ["review", "synthesis"])
def test_upstream_retry_never_replays_uncertain_downstream_call(tmp_path, stage):
    plan = {
        **SINGLE,
        "steps": [
            *SINGLE["steps"],
            {"id": "bonus", "role": "author", "task": "Add notes.", "optional": True},
        ],
    }
    case = Scenario(
        tmp_path,
        plan,
        bonus=[httpx.ConnectError("not sent")],
        **{stage: [httpx.ReadTimeout("unknown delivery")]},
    )
    case.start(quality_review=stage == "review")
    blocked = case.wait("blocked")
    assert blocked["issue"]["code"] == "provider_outcome_unknown"
    case.restart()
    for acknowledge in (False, True):
        with pytest.raises(RunProblem, match="downstream_blocked"):
            case.control("retry", step_id="bonus", acknowledge_unknown=acknowledge)
    assert len(case.calls[stage]) == 1
    assert case.runs.status(case.run_id) == blocked


def test_edited_tool_grants_do_not_survive_a_restart(tmp_path):
    case = Scenario(tmp_path, draft=[httpx.ConnectError("not sent")])
    case.start(preview=True)
    case.wait("awaiting_confirmation")
    case.runs.confirm(case.run_id, tool_grants={"author": ["text.analyze"]})
    paused = case.wait("blocked")
    paused["tool_grants"]["author"].append("python.run")
    (tmp_path / case.run_id / "run.json").write_text(
        json.dumps(paused), encoding="utf-8"
    )
    case.restart()
    with pytest.raises(RunProblem, match="invalid_checkpoint"):
        case.control("resume")
    assert case.counts() == {"planning": 1, "draft": 1}


def test_unsubstantiated_claims_are_quarantined_in_side_channels(tmp_path):
    unsupported = "I searched the web."
    case = Scenario(
        tmp_path,
        PARALLEL,
        draft=[
            {
                "text": "Useful product.",
                "private_note": unsupported,
                "messages": [
                    {"target_step": "plants", "kind": "feedback", "text": unsupported}
                ],
            }
        ],
    )
    case.start()
    completed = case.wait()
    draft = _by_id(completed, "draft")
    assert draft["reply"]["text"] == "Useful product."
    assert not draft["private_note"]
    assert {d["code"] for d in draft["diagnostics"]} == {
        "message_rejected",
        "note_rejected",
    }
    assert unsupported not in json.dumps(completed["messages"])
    assert not case.calls["revision"]


def test_interrupted_worker_resumes_without_replaying_parallel_work(tmp_path):
    case = Scenario(
        tmp_path,
        PARALLEL,
        draft=[httpx.ConnectError("not sent"), {"text": "Suitable site."}],
    )
    case.start()
    blocked = case.wait("blocked")
    assert _by_id(blocked, "draft")["error"] == "provider_connect_error"
    other = _by_id(blocked, "plants")
    assert other["status"] == "succeeded" and other["reply"]["text"] == "plants"
    assert case.counts() == {"planning": 1, "draft": 1, "plants": 1}
    case.restart()
    assert case.control("resume")[0]
    final = case.wait()
    assert _by_id(final, "plants") == other
    assert case.counts() == {
        "planning": 1,
        "draft": 2,
        "plants": 1,
        "merge": 1,
        "synthesis": 1,
    }
    for step in ("merge", "synthesis"):
        assert [p["text"] for p in previous(case.calls[step][0])][:2] == [
            "Suitable site.",
            "plants",
        ]


def test_continuation_supplies_full_version_and_only_own_private_notes(tmp_path):
    original = "meadow " * 150 + "exact-end-of-version-one"
    initial = Scenario(
        tmp_path,
        PARALLEL,
        draft=[{"text": "Outline.", "private_note": "author-private-marker"}],
        plants=[{"text": "Lupines.", "private_note": "gardener-private-marker"}],
        synthesis=[f"@@FILE guide.md\n{original}\n@@END"],
    )
    initial.start()
    first = initial.wait()
    assert first["version"] == 1 and first["session_id"] == initial.run_id
    followup = Scenario(tmp_path, PARALLEL)
    followup.start(
        "Extend the guide with a maintenance plan.",
        session_id=initial.run_id,
        artifact_version=1,
    )
    second = followup.wait()
    assert second["version"] == 2 and second["session_id"] == initial.run_id
    assert first["identities"] == second["identities"]
    assert {s["agent_id"] for s in second["stages"] if s["kind"] == "work"} == set(
        first["identities"].values()
    )
    for step, payloads in followup.calls.items():
        prompt = json.dumps(payloads)
        assert ("author-private-marker" in prompt) == (step in ("draft", "merge"))
        assert ("gardener-private-marker" in prompt) == (step == "plants")
    assert original in json.dumps(followup.calls["draft"])
    assert followup.runs.download(initial.run_id) == ("guide.md", original.encode())
    assert followup.runs.download(followup.run_id)[1] == second["answer"].encode()
    assert [row["version"] for row in followup.runs.history()[0]["runs"]] == [1, 2]
    unrelated = Scenario(tmp_path, PARALLEL)
    unrelated.start()
    isolated = unrelated.wait()
    assert set(isolated["identities"].values()).isdisjoint(first["identities"].values())
    assert "private-marker" not in json.dumps(unrelated.calls)
    assert "exact-end-of-version-one" not in json.dumps(unrelated.calls)


def test_permission_grants_and_actual_tool_results_survive_a_checkpoint(tmp_path):
    call = {
        "tool_calls": [{"name": "data.analyze", "arguments": {"values": [1, 5, 9]}}]
    }
    case = Scenario(
        tmp_path,
        PARALLEL,
        plants=[call, {"text": "Mean: 5."}],
        draft=[call, {"text": "No tool access."}],
        merge=[httpx.ConnectError("not sent"), {"text": "Merged."}],
    )
    case.start(preview=True)
    case.wait("awaiting_confirmation")
    with pytest.raises(RunProblem):
        case.runs.confirm(case.run_id, tool_grants={"invented": ["data.analyze"]})
    assert case.counts() == {"planning": 1}
    assert case.runs.confirm(case.run_id, tool_grants={"gardener": ["data.analyze"]})[0]
    paused = case.wait("blocked")
    evidence = {r["role"]: r for r in paused["evidence"]}
    assert len(paused["evidence"]) == 2
    assert evidence["author"]["ok"] is False
    assert evidence["author"]["error_code"] == "UNAUTHORIZED"
    tool = evidence["gardener"]
    assert tool["ok"] and tool["stage_id"] == "plants"
    assert json.loads(tool["output"])["mean"] == 5
    assert "median" in json.dumps(case.calls["plants"][1])
    assert "median" not in json.dumps(case.calls["draft"][1])
    case.restart()
    assert case.control("resume")[0]
    final = case.wait()
    assert final["evidence"] == paused["evidence"]
    assert len(case.calls["plants"]) == len(case.calls["draft"]) == 2
    exported = json.loads(case.runs.attachment(case.run_id, "export")[1])
    assert exported["run"]["evidence"] == final["evidence"]
    assert exported["events"]


@pytest.mark.parametrize("quality_review", [False, True])
def test_optional_leaf_can_be_recovered_from_degraded_delivery(
    tmp_path, quality_review
):
    plan = {
        **SINGLE,
        "steps": [
            *SINGLE["steps"],
            {
                "id": "bonus",
                "task": "Suggest extra varieties.",
                "role": "author",
                "depends_on": ["draft"],
                "optional": True,
            },
        ],
    }
    case = Scenario(
        tmp_path,
        plan,
        bonus=[httpx.ConnectError("not sent"), {"text": "Asters."}],
        review=[MISSING_PLANTS, PLANTS_SELECTED],
        synthesis=[FINAL, "@@FILE guide.md\nPlant a border with asters.\n@@END"],
    )
    case.start(quality_review=quality_review)
    partial = case.wait("partial_success")
    assert _by_id(partial, "draft")["status"] == "succeeded"
    assert _by_id(partial, "bonus")["status"] in {"failed", "blocked"}
    assert case.runs.download(case.run_id)[1] == partial["answer"].encode()
    if quality_review:
        assert partial["quality"]["review"] == MISSING_PLANTS
    case.restart()
    assert case.control("retry", step_id="bonus")[0]
    complete = case.wait()
    assert "asters" in complete["answer"]
    assert "Asters." in json.dumps(case.calls["synthesis"][1])
    assert _by_id(partial, "draft")["reply"] == _by_id(complete, "draft")["reply"]
    assert not complete["quality"]["omissions"]
    counts = {"planning": 1, "draft": 1, "bonus": 2, "synthesis": 2}
    if quality_review:
        counts["review"] = 2
        assert complete["quality"]["review"] == PLANTS_SELECTED
        history = previous(case.calls["review"][1])
        assert history == previous(case.calls["synthesis"][1])
        assert [entry["reply_id"] for entry in history] == [
            _by_id(complete, step)["reply"]["id"] for step in ("draft", "bonus")
        ]
    assert case.counts() == counts


def test_retry_failed_revision_replaces_fallback_in_review_and_synthesis(tmp_path):
    plan = {**PARALLEL, "steps": PARALLEL["steps"][:2]}
    case = Scenario(
        tmp_path,
        plan,
        draft=[
            {
                "text": "Plant a perennial border.",
                "messages": [
                    {
                        "kind": "revision",
                        "target_step": "plants",
                        "text": "Use perennials.",
                    }
                ],
            }
        ],
        plants=[{"text": "Marigolds."}],
        revision=[
            httpx.ConnectError("not sent"),
            {"edits": [{"find": "Marigolds", "replace": "Asters"}]},
        ],
        review=[MISSING_PLANTS, PLANTS_SELECTED],
        synthesis=[FINAL, "@@FILE guide.md\nPlant a border with asters.\n@@END"],
    )
    case.start(quality_review=True)
    partial = case.wait("partial_success")
    revision = next(s for s in partial["stages"] if s["kind"] == "revision")
    assert revision["status"] in {"failed", "blocked"}
    assert partial["quality"]["omissions"][0]["fallback"] == "plants"
    assert partial["quality"]["review"] == MISSING_PLANTS
    case.restart()
    assert case.control("retry", step_id=revision["id"])[0]
    complete = case.wait()
    assert case.counts() == {
        "planning": 1,
        "draft": 1,
        "plants": 1,
        "revision": 2,
        "review": 2,
        "synthesis": 2,
    }
    assert complete["quality"]["review"] == PLANTS_SELECTED
    assert not complete["quality"]["omissions"]
    for step in ("draft", "plants"):
        assert _by_id(complete, step)["reply"] == _by_id(partial, step)["reply"]
    amended = _by_id(complete, revision["id"])["reply"]
    assert amended["text"] == "Asters."
    for stage in ("review", "synthesis"):
        before, after = map(previous, case.calls[stage])
        assert [entry["reply_id"] for entry in before] == [
            _by_id(partial, step)["reply"]["id"] for step in ("draft", "plants")
        ]
        assert [entry["reply_id"] for entry in after] == [
            _by_id(complete, "draft")["reply"]["id"],
            amended["id"],
        ]
    assert "asters" in complete["answer"]


def test_retry_only_synthesis_preserves_review_of_unchanged_work(tmp_path):
    case = Scenario(
        tmp_path,
        draft=[{"text": "Plant asters."}],
        review=[PLANTS_SELECTED],
        synthesis=[httpx.ConnectError("not sent"), FINAL],
    )
    case.start(quality_review=True)
    stopped = case.wait("blocked")
    assert stopped["quality"]["review"] == PLANTS_SELECTED
    synthesis_id = stopped["issue"]["step_id"]
    assert _by_id(stopped, synthesis_id)["kind"] == "synthesis"
    case.restart()
    assert case.control("retry", step_id=synthesis_id)[0]
    complete = case.wait()
    assert case.counts() == {"planning": 1, "draft": 1, "review": 1, "synthesis": 2}
    assert complete["quality"]["review"] == PLANTS_SELECTED
    assert previous(case.calls["synthesis"][0]) == previous(case.calls["synthesis"][1])


@pytest.mark.parametrize("action", ["retry", "resume"])
def test_planning_retry_regenerates_but_resume_keeps_the_saved_offset(tmp_path, action):
    raw = json.dumps(SINGLE)
    prefix = raw[: raw.index('": "draft"')]
    marker = f"@@CONTINUE {len(prefix.encode())}"
    answer = SINGLE if action == "retry" else marker + "\n" + raw[len(prefix) :]
    case = Scenario(
        tmp_path,
        planning=[_completion_with_limit(prefix), "unpositioned suffix", answer],
    )
    case.runs.configure({**_DEEPSEEK, "max_output_tokens": 3072})
    case.start(preview=True)
    failed = case.wait("failed")
    assert failed["issue"]["code"] == "invalid_continuation"
    assert case.counts() == {"planning": 2}
    case.restart()
    case.runs.configure(_DEEPSEEK)
    args = {"step_id": failed["issue"]["step_id"]} if action == "retry" else {}
    assert case.control(action, **args)[0]
    preview = case.wait("awaiting_confirmation")
    item = preview["stages"][0]
    assert case.counts() == {"planning": 3}
    assert item["status"] == "succeeded" and len(item["receipts"]) == 3
    assert item["receipts"][0]["max_output_tokens"] == 3072
    request = case.calls["planning"][-1]
    assert "unpositioned suffix" not in json.dumps(request)
    if action == "retry":
        assert request["max_tokens"] == 8192
        assert item["prior_checkpoints"] == [prefix]
        assert all(m["role"] != "assistant" for m in request["messages"])
        assert marker not in json.dumps(request)
    else:
        assert request["max_tokens"] == 16384
        assert request["messages"][-2]["content"] == prefix
        assert request["messages"][-1]["content"].endswith(marker)


@pytest.mark.parametrize("action", ["retry", "resume"])
def test_bad_seam_needs_explicit_recovery_at_the_same_byte_offset(tmp_path, action):
    prefix = "@@WORK\nCafé garden: asters,"
    rejected = ", discard this unpositioned text.\n@@END"
    marker = f"@@CONTINUE {len(prefix.encode())}"
    case = Scenario(
        tmp_path,
        plan={**SINGLE, "long_form": True},
        draft=[
            _completion_with_limit(prefix),
            rejected,
            marker + "\n thyme.\n@@END",
        ],
    )
    case.start(max_calls=5)
    failed = case.wait("failed")
    assert failed["issue"]["code"] == "invalid_continuation"
    assert failed["calls"] == 3 and case.runs.download(case.run_id) is None
    draft = _by_id(failed, "draft")
    assert draft["checkpoint"] == prefix
    attempt = draft["attempts"][-1]["reply_id"]
    assert (
        tmp_path / case.run_id / (attempt + ".txt")
    ).read_bytes() == rejected.encode()
    case.restart()
    assert case.control(action, **({"step_id": "draft"} if action == "retry" else {}))[
        0
    ]
    final = case.wait()
    assert final["calls"] == 5 and case.counts() == {
        "planning": 1,
        "draft": 3,
        "synthesis": 1,
    }
    assert _by_id(final, "draft")["reply"]["text"] == "Café garden: asters, thyme."
    messages = case.calls["draft"][-1]["messages"]
    assert messages[-2] == {"role": "assistant", "content": prefix}
    assert messages[-1]["content"].endswith(marker)
    assert "failed position validation" in messages[0]["content"]
    assert "unpositioned text" not in json.dumps(messages)
    assert "failed position validation" not in json.dumps(case.calls["synthesis"])


_NESTED_FILE = (
    "@@FILE guide.md\n# Café garden — rejected draft\n"
    "@@FILE appendix.md\nUnfinished appendix material"
)


@pytest.mark.parametrize("legacy", [False, True], ids=["fresh", "legacy-retry"])
def test_nested_synthesis_regenerates_only_the_file_and_logs_rejects(
    tmp_path, monkeypatch, legacy
):
    suffix = "Unpositioned continuation.\n@@END"
    script = [_completion_with_limit(_NESTED_FILE), FINAL]
    if legacy:
        script.insert(1, suffix)
    case = Scenario(
        tmp_path,
        draft=[{"text": "Plant asters."}],
        review=[PLANTS_SELECTED],
        synthesis=script,
    )
    if legacy:
        # Reproduce the old checkpoint and real request ledger in this test's
        # temporary run. Only the old host tried to continue a broken file.
        with monkeypatch.context() as old:
            old.setattr(
                "macp.workspace.live_segments.invalid_artifact_prefix", lambda *_: False
            )
            case.start(quality_review=True, max_calls=6)
            failed = case.wait("failed")
        assert failed["issue"]["code"] == "invalid_continuation"
        before = _by_id(failed, failed["issue"]["step_id"])
        assert before["checkpoint"] == _NESTED_FILE
        assert failed["calls"] == 5 and case.runs.download(case.run_id) is None
        case.restart()
        assert case.control("retry", step_id=before["id"])[0]
    else:
        case.start(quality_review=True, max_calls=5)
    final = case.wait()
    synthesis = final["stages"][-1]
    if legacy:
        assert final["stages"][:-1] == failed["stages"][:-1]
        assert synthesis["attempts"][0] == before["attempts"][0]
        assert synthesis["receipts"][:-1] == before["receipts"]
    assert case.counts() == {
        "planning": 1,
        "draft": 1,
        "review": 1,
        "synthesis": len(script),
    }
    assert final["calls"] == 3 + len(script)
    assert len(synthesis["receipts"]) == len(script)
    assert not synthesis.get("checkpoint") and synthesis["repairs"] == 1
    assert synthesis["diagnostics"][-1]["code"] == "invalid_artifact"
    calls = case.calls["synthesis"]
    assert previous(calls[0]) == previous(calls[-1])
    messages = calls[-1]["messages"]
    assert all(m["role"] != "assistant" for m in messages)
    assert "Regenerate" in messages[0]["content"]
    for marker in ("@@CONTINUE", "rejected draft", "appendix.md", "Unpositioned"):
        assert marker not in json.dumps(messages)
    attempts = synthesis["attempts"]
    saved = [
        (tmp_path / case.run_id / (a["reply_id"] + ".txt")).read_bytes()
        for a in attempts
    ]
    expected = [suffix, _NESTED_FILE, FINAL] if legacy else [_NESTED_FILE, FINAL]
    assert saved == [text.encode() for text in expected]
    assert attempts[-1]["purpose"] == "retry"
    assert final["artifact"]["source_reply_id"] == attempts[-1]["reply_id"]
    assert case.runs.download(case.run_id) == (
        "guide.md",
        b"Plant a pollinator border.",
    )


@pytest.mark.parametrize("unknown", [False, True], ids=["stalled", "unknown-send"])
def test_nested_synthesis_stops_at_repair_limit_or_unknown_delivery(tmp_path, unknown):
    def broken():
        return _completion_with_limit(_NESTED_FILE)

    script = [broken, httpx.ReadTimeout("No confirmation")] if unknown else [broken] * 3
    case = Scenario(tmp_path, synthesis=[*script, FINAL])
    case.start()
    failed = case.wait("blocked" if unknown else "failed")
    assert case.counts() == {"planning": 1, "draft": 1, "synthesis": len(script)}
    assert failed["calls"] == 2 + len(script)
    item = _by_id(failed, failed["issue"]["step_id"])
    assert not item.get("checkpoint") and case.runs.download(case.run_id) is None
    assert len(item["receipts"]) == len(script)
    if unknown:
        assert item["error"] == "provider_outcome_unknown"
        assert item["receipt"]["outcome"] == "send_unknown"
        case.restart()
        with pytest.raises(RunProblem, match="unknown_delivery"):
            case.control("retry", step_id=item["id"])
        assert len(case.calls["synthesis"]) == 2
    else:
        assert item["error"] == "invalid_artifact" and item["repairs"] == 2
        assert len(item["attempts"]) == 3


def test_malformed_work_is_repaired_then_retried_locally_with_receipts(tmp_path):
    case = Scenario(
        tmp_path,
        draft=[
            {"wrong_field": "No text."},
            {"text": 123},
            {"text": "Perennial border."},
        ],
    )
    case.start()
    final = case.wait()
    draft = _by_id(final, "draft")
    assert case.counts() == {"planning": 1, "draft": 3, "synthesis": 1}
    assert len(draft["receipts"]) == 3 and len(draft["diagnostics"]) >= 2
    assert "missing" in json.dumps(case.calls["draft"][1]).lower()
    assert draft["reply"]["text"] == "Perennial border."
    assert any(
        b"No text." in path.read_bytes()
        for path in (tmp_path / case.run_id).rglob("*")
        if path.is_file()
    )


def test_total_call_limit_includes_repairs_and_survives_restart(tmp_path):
    case = Scenario(tmp_path, draft=["malformed"])
    case.start(max_calls=2)
    failed = case.wait("failed")
    assert failed["issue"]["code"] == "request_budget_exhausted"
    assert case.counts() == {"planning": 1, "draft": 1}
    case.restart()
    try:
        case.control("resume")
    except RunProblem as exc:
        assert exc.status == 409
    else:
        case.wait("failed")
    assert case.counts() == {"planning": 1, "draft": 1}


def test_later_feedback_waits_for_the_recovered_revision(tmp_path):
    def message(target, request):
        return [{"kind": "feedback", "target_step": target, "text": request}]

    class OverlappingRevisions(Scenario):
        def __call__(self, request):
            payload = json.loads(request.content)
            if not assignment(payload["messages"][0]["content"]).startswith(
                "revision_"
            ):
                return super().__call__(request)
            original = previous(payload)[0]
            if original["step_id"] == "plants":
                return completion(
                    json.dumps(
                        {"edits": [], "messages": message("draft", "Add quantities.")}
                    )
                )
            self.calls["edit"].append(original)
            if len(self.calls["edit"]) == 1:
                raise httpx.ConnectError("not sent")
            return completion(json.dumps({"text": original["text"] + " improved"}))

    plan = {**PARALLEL, "steps": PARALLEL["steps"][:2]}
    case = OverlappingRevisions(
        tmp_path,
        plan,
        draft=[{"text": "Guide", "messages": message("plants", "Add planting dates.")}],
        plants=[{"text": "Asters", "messages": message("draft", "Add varieties.")}],
        synthesis=[FINAL, FINAL],
    )
    case.start()
    partial = case.wait("partial_success")
    assert len(case.calls["edit"]) == 1
    first = partial["quality"]["omissions"][0]["step_id"]
    case.restart()
    case.control("retry", step_id=first)
    full = case.wait()
    assert [r["text"] for r in case.calls["edit"]] == [
        "Guide",
        "Guide",
        "Guide improved",
    ]
    assert previous(case.calls["synthesis"][-1])[0]["text"] == "Guide improved improved"
    assert not full["quality"]["omissions"]


def test_checked_patch_revisions_route_the_latest_version_to_synthesis(tmp_path):
    def feedback(target: str) -> list[dict]:
        return [{"kind": "revision", "target_step": target, "text": "Use perennials."}]

    plan = {**PARALLEL, "steps": PARALLEL["steps"][:2]}
    case = Scenario(
        tmp_path,
        plan,
        draft=[{"text": "Choose annuals.", "messages": feedback("plants")}],
        plants=[{"text": "Marigolds."}],
        revision=[
            {
                "edits": [{"find": "Marigolds", "replace": "Asters"}],
                "messages": feedback("draft"),
            },
            {"edits": [{"find": "annuals", "replace": "perennials"}]},
        ],
    )
    case.start(max_rounds=2)
    final = case.wait()
    assert len(case.calls["revision"]) == 2
    assert _by_id(final, "plants")["reply"]["text"] == "Marigolds."
    assert _by_id(final, "draft")["reply"]["text"] == "Choose annuals."
    assert [s["text"] for s in previous(case.calls["synthesis"][0])] == [
        "Choose perennials.",
        "Asters.",
    ]


@pytest.mark.parametrize(
    ("status", "conflicts", "expected"),
    [
        ("met", [], "succeeded"),
        ("gap", [], "partial_success"),
        ("uncertain", [], "partial_success"),
        ("met", ["The two planting methods conflict."], "partial_success"),
    ],
)
def test_review_can_add_a_corrective_step_without_replaying_prior_work(
    tmp_path, status, conflicts, expected
):
    review = {
        "criteria": [
            {"index": 0, "status": "gap", "reason": "Planting depth is missing."}
        ],
        "conflicts": [],
        "additional_steps": [
            {
                "id": "depth",
                "role": "author",
                "task": "Clarify planting depth.",
                "depends_on": ["draft"],
            }
        ],
    }
    revised = {
        "criteria": [{"index": 0, "status": status, "reason": "Depth reassessed."}],
        "conflicts": conflicts,
        "additional_steps": [],
    }
    case = Scenario(
        tmp_path, review=[review, revised], depth=[{"text": "Cover lightly."}]
    )
    # Leave space under the step cap to ensure the one-replan limit is independent.
    case.start(quality_review=True, max_steps=4)
    final = case.wait(expected)
    assert _by_id(final, "depth")["status"] == "succeeded"
    assert case.counts() == {
        "planning": 1,
        "draft": 1,
        "depth": 1,
        "review": 2,
        "synthesis": 1,
    }
    assert previous(case.calls["depth"][0])[0]["text"] == "draft"
    second = case.calls["review"][1]
    assert "at most 0" in second["messages"][0]["content"]
    assert [entry["reply_id"] for entry in previous(second)] == [
        _by_id(final, step)["reply"]["id"] for step in ("draft", "depth")
    ]
    assert previous(second) == previous(case.calls["synthesis"][0])
    assert final["quality"]["review"] == revised
    assert "Depth reassessed." in json.dumps(case.calls["synthesis"][0])
    assert case.runs.download(case.run_id)[1] == final["answer"].encode()


@pytest.mark.parametrize(
    "product",
    [{"text": "Plant asters."}, "@@WORK\nPlant asters.\n@@END"],
    ids=["json", "literal"],
)
def test_legacy_input_flag_does_not_force_a_question_or_authorize_tools(
    tmp_path, product
):
    plan = {
        **SINGLE,
        "long_form": True,
        "steps": [{**SINGLE["steps"][0], "requires_user_input": True}],
    }
    attempt = {"name": "data.analyze", "arguments": {"values": [1, 5]}}
    case = Scenario(tmp_path, plan, draft=[{"tool_calls": [attempt]}, product])
    case.start()
    final = case.wait()
    assert case.counts() == {"planning": 1, "draft": 2, "synthesis": 1}
    assert not final.get("questions")
    assert not _by_id(final, "draft").get("repairs")
    assert not final.get("tool_grants")
    (receipt,) = final["evidence"]
    assert receipt["ok"] is False and receipt["error_code"] == "UNKNOWN_TOOL"
    assert previous(case.calls["synthesis"][0])[0]["text"] == "Plant asters."


def test_output_requirements_repair_only_synthesis(tmp_path):
    output = {"extension": "txt", "min_words": 4, "max_words": 4}
    corrected = "Plant  asters\nin\tgroups."
    case = Scenario(
        tmp_path,
        {**SINGLE, "output": output},
        draft=[{"text": "Plant asters."}],
        review=[PLANTS_SELECTED],
        synthesis=[
            FINAL,
            "@@FILE guide.txt\nPlant asters.\n@@END",
            f"@@FILE guide.txt\n{corrected}\n@@END",
        ],
    )
    case.start(quality_review=True)
    final = case.wait()
    assert case.counts() == {"planning": 1, "draft": 1, "review": 1, "synthesis": 3}
    calls = case.calls["synthesis"]
    assert previous(calls[0]) == previous(calls[1]) == previous(calls[2])
    assert "Expected a .txt deliverable, not .md" in calls[1]["messages"][0]["content"]
    assert "2 whitespace-separated words" in calls[2]["messages"][0]["content"]
    synthesis = next(s for s in final["stages"] if s["kind"] == "synthesis")
    assert [d["code"] for d in synthesis["diagnostics"]] == [
        "invalid_artifact",
        "invalid_artifact",
    ]
    assert final["quality"]["artifact"]["checks"]["words"] == 4
    assert case.runs.download(case.run_id) == ("guide.txt", corrected.encode())


@pytest.mark.parametrize("output", [{"extension": "csv"}, {"max_words": 3}])
def test_output_requirements_exhaust_repairs_without_publishing(tmp_path, output):
    case = Scenario(tmp_path, {**SINGLE, "output": output}, review=[PLANTS_SELECTED])
    case.start(quality_review=True)
    failed = case.wait("failed")
    assert case.counts() == {"planning": 1, "draft": 1, "review": 1, "synthesis": 3}
    assert failed["issue"]["code"] == "invalid_artifact"
    assert failed["quality"]["review"] == PLANTS_SELECTED
    assert failed["artifact"] is None and failed["answer"] is None
    assert case.runs.download(case.run_id) is None


def _legacy_checkpoint(case, monkeypatch):
    # Simulate a host which accepted unsupported write claims, then upgrade.
    with monkeypatch.context() as legacy:
        legacy.setattr("macp.workspace.live_execution.check_claims", lambda *_: None)
        case.start()
        saved = case.wait("blocked")
    case.restart()
    return saved


def test_checkpoint_reopens_only_unsupported_work_before_resume(tmp_path, monkeypatch):
    stale = {
        "text": "Created file: planting.md",
        "private_note": "Obsolete note.",
        "messages": [
            {"target_step": "plants", "kind": "feedback", "text": "Obsolete request."}
        ],
    }
    case = Scenario(
        tmp_path,
        PARALLEL,
        draft=[stale, {"text": "Plant asters along the south fence."}],
        merge=[httpx.ConnectError("not sent"), {"text": "South border."}],
    )
    paused = _legacy_checkpoint(case, monkeypatch)
    old = _by_id(paused, "draft")
    assert old["status"] == "succeeded" and old["private_note"] == stale["private_note"]
    obsolete = [m for m in paused["messages"] if m["reply_id"] == old["reply"]["id"]]
    assert {m["kind"] for m in obsolete} == {"feedback", "handoff"}
    assert case.control("resume")[0]
    final = case.wait()
    assert case.counts() == {
        "planning": 1,
        "draft": 2,
        "plants": 1,
        "merge": 2,
        "synthesis": 1,
    }
    assert _by_id(final, "plants") == _by_id(paused, "plants")
    assert final["stages"][0] == paused["stages"][0]
    draft = _by_id(final, "draft")
    assert draft["prior_replies"] == [old["reply"]]
    assert draft["diagnostics"][-1]["code"] == "unsupported_claim"
    assert draft["attempts"][-1]["purpose"] == "repair"
    assert not draft["private_note"]
    assert final["prior_messages"] == obsolete
    for step in ("draft", "merge"):
        for key in ("attempts", "receipts"):
            assert _by_id(final, step)[key][:-1] == _by_id(paused, step).get(key, [])
    repair = case.calls["draft"][-1]["messages"][0]["content"]
    assert stale["text"] in repair and "file.write" in repair
    for step in ("draft", "merge", "synthesis"):
        prompt = case.calls[step][-1]["messages"][0]["content"]
        assert "Obsolete" not in prompt
    for step in ("merge", "synthesis"):
        assert previous(case.calls[step][-1])[0]["text"] == draft["reply"]["text"]
    current = [draft["reply"]["id"], _by_id(final, "plants")["reply"]["id"]]
    assert _by_id(final, "merge")["read_reply_ids"] == current
    assert [m["reply_id"] for m in previous(case.calls["merge"][-1])] == current
    assert sorted(m["reply_id"] for m in final["messages"]) == sorted(current)
    assert all(m["kind"] == "handoff" for m in final["messages"])
    assert "planting.md" not in json.dumps(case.calls["synthesis"])


@pytest.mark.parametrize("consumer", ["succeeded", "send_unknown"])
def test_checkpoint_never_replays_an_unsafe_legacy_dependency(
    tmp_path, monkeypatch, consumer
):
    signoff = {
        "id": "signoff",
        "role": "author",
        "task": "Approve the guide.",
        "depends_on": ["merge"],
    }
    uncertain = consumer == "send_unknown"
    case = Scenario(
        tmp_path,
        {**PARALLEL, "steps": [*PARALLEL["steps"], signoff]},
        draft=[{"text": "Created file: planting.md"}],
        merge=[httpx.ReadTimeout("lost") if uncertain else {"text": "Merged."}],
        signoff=[httpx.ConnectError("not sent")],
    )
    saved = _legacy_checkpoint(case, monkeypatch)
    calls = case.counts()
    merge = _by_id(saved, "merge")
    if uncertain:
        assert merge["receipt"]["outcome"] == "send_unknown"
        with pytest.raises(RunProblem, match="invalid_checkpoint"):
            case.control("retry", step_id="merge", acknowledge_unknown=True)
    else:
        assert merge["status"] == "succeeded"
        with pytest.raises(RunProblem, match="invalid_checkpoint"):
            case.control("resume")
    assert case.counts() == calls and case.runs.status(case.run_id) == saved


@pytest.mark.parametrize("damage", [None, "reply_hash", "file_content", "missing_file"])
def test_checkpoint_checks_saved_writes_before_resume(tmp_path, damage):
    write = {
        "name": "file.write",
        "arguments": {"filename": "plants.txt", "content": "Asters"},
    }
    case = Scenario(
        tmp_path,
        PARALLEL,
        draft=[{"tool_calls": [write]}, {"text": "Created file: plants.txt"}],
        merge=[httpx.ConnectError("not sent"), {"text": "No side selected."}],
    )
    case.start(preview=True)
    case.wait("awaiting_confirmation")
    assert case.runs.confirm(case.run_id, tool_grants={"author": ["file.write"]})[0]
    saved = case.wait("blocked")
    assert saved["files"] == {"plants.txt": "Asters"}
    assert len(saved["evidence"]) == 1 and saved["evidence"][0]["ok"]
    if damage is None:
        case.restart()
        assert case.control("resume")[0]
        final = case.wait()
        assert _by_id(final, "draft") == _by_id(saved, "draft")
        assert final["evidence"] == saved["evidence"]
        assert final["files"] == saved["files"]
        return
    if damage == "reply_hash":
        _by_id(saved, "draft")["reply"]["sha256"] = "0" * 64
    elif damage == "file_content":
        saved["files"]["plants.txt"] = "Lilies"  # Same byte count, different digest.
    else:
        saved["files"].clear()
    (tmp_path / case.run_id / "run.json").write_text(
        json.dumps(saved), encoding="utf-8"
    )
    calls = case.counts()
    case.restart()
    with pytest.raises(RunProblem, match="invalid_checkpoint"):
        case.control("resume")
    assert case.counts() == calls and case.runs.status(case.run_id) == saved


@pytest.mark.parametrize("budget", [3, 4])
def test_review_cannot_consume_synthesis_or_erase_partial_on_retry(tmp_path, budget):
    case = Scenario(tmp_path, review=["malformed", PLANTS_SELECTED])
    case.start(quality_review=True, max_calls=budget)
    partial = case.wait("partial_success")
    review = next(s for s in partial["stages"] if s["kind"] == "review")
    assert review["status"] == "failed" and review["error"] == "synthesis_reserved"
    assert len(review.get("receipts", [])) == budget - 3
    assert "review" not in partial["quality"]
    assert partial["quality"]["omissions"] == [
        {"step_id": review["id"], "error": "synthesis_reserved", "fallback": None}
    ]
    assert "synthesis_reserved" in case.calls["synthesis"][0]["messages"][0]["content"]
    assert partial["calls"] == sum(case.counts().values()) == budget
    assert len(case.calls["synthesis"]) == 1
    delivery = case.runs.download(case.run_id)
    assert delivery == ("guide.md", partial["answer"].encode())
    case.restart()
    for action, kwargs in (("resume", {}), ("retry", {"step_id": review["id"]})):
        with pytest.raises(RunProblem, match="request_budget_exhausted") as exc:
            case.control(action, **kwargs)
        assert exc.value.status == 409
        assert case.runs.status(case.run_id) == partial
        assert case.runs.download(case.run_id) == delivery
    assert sum(case.counts().values()) == budget


@pytest.mark.parametrize("budget", [5, 6])
def test_review_bounds_corrections_by_follow_up_and_synthesis_cost(tmp_path, budget):
    addition = {
        "id": "selection",
        "role": "author",
        "task": "Choose a perennial.",
        "depends_on": ["draft"],
    }
    # Try a correction even when the prompt disallows it. The host must enforce
    # the limit, preserve the gap and leave the last call for synthesis.
    proposal = {**MISSING_PLANTS, "additional_steps": [addition]}
    final_review = PLANTS_SELECTED if budget == 6 else MISSING_PLANTS
    case = Scenario(
        tmp_path,
        review=[proposal, final_review],
        selection=[{"text": "Plant asters."}],
    )
    case.start(quality_review=True, max_calls=budget)
    final = case.wait("succeeded" if budget == 6 else "partial_success")
    first, second = case.calls["review"]
    assert f"at most {budget - 5}" in first["messages"][0]["content"]
    assert "at most 0" in second["messages"][0]["content"]
    assert final["quality"]["review"] == final_review
    assert len(case.calls["selection"]) == budget - 5
    assert len(case.calls["synthesis"]) == 1
    assert final["calls"] == sum(case.counts().values()) == budget
    assert ("initial_plan" in final) == (budget == 6)


def test_unknown_review_delivery_never_falls_back_to_reserved_synthesis(tmp_path):
    case = Scenario(tmp_path, review=[httpx.ReadTimeout("lost")])
    case.start(quality_review=True, max_calls=4)
    blocked = case.wait("blocked")
    assert blocked["calls"] == 3
    assert blocked["issue"]["code"] == "provider_outcome_unknown"
    assert case.runs.download(case.run_id) is None
    case.restart()
    with pytest.raises(RunProblem, match="unknown_delivery"):
        case.control("resume")
    assert case.counts() == {"planning": 1, "draft": 1, "review": 1}


@pytest.mark.parametrize("dependencies", [[], ["draft"]], ids=["first", "dependent"])
def test_optional_leaf_never_displaces_required_work_or_synthesis(
    tmp_path, dependencies
):
    bonus = {
        "id": "bonus",
        "role": "author",
        "task": "Suggest further reading.",
        "optional": True,
        "depends_on": dependencies,
    }
    case = Scenario(tmp_path, {**SINGLE, "steps": [bonus, *SINGLE["steps"]]})
    case.start(max_calls=3)
    partial = case.wait("partial_success")
    assert case.counts() == {"planning": 1, "draft": 1, "synthesis": 1}
    assert _by_id(partial, "bonus")["error"] == "synthesis_reserved"
    assert partial["quality"]["omissions"] == [
        {"step_id": "bonus", "error": "synthesis_reserved", "fallback": None}
    ]
    assert [s["step_id"] for s in previous(case.calls["synthesis"][0])] == ["draft"]


def test_revision_preserves_original_for_reserved_synthesis(tmp_path):
    plan = {**PARALLEL, "steps": PARALLEL["steps"][:2]}
    feedback = {"target_step": "plants", "kind": "feedback", "text": "Add varieties."}
    case = Scenario(
        tmp_path,
        plan,
        draft=[{"text": "Draft", "messages": [feedback]}],
        plants=[{"text": "Asters."}],
    )
    case.start(max_calls=4)
    partial = case.wait("partial_success")
    assert case.counts() == {"planning": 1, "draft": 1, "plants": 1, "synthesis": 1}
    revision = next(s for s in partial["stages"] if s["kind"] == "revision")
    assert partial["quality"]["omissions"] == [
        {"step_id": revision["id"], "error": "synthesis_reserved", "fallback": "plants"}
    ]
    assert previous(case.calls["synthesis"][0])[1]["text"] == "Asters."


@pytest.mark.parametrize(
    "ledger,code",
    [
        ("1\n2\n3\n", "request_budget_exhausted"),
        ("1\n3\n", "invalid_checkpoint"),
        ("1\n2\n1\n", "invalid_checkpoint"),
    ],
)
def test_restart_checks_reservations_before_mutating_a_stale_snapshot(
    tmp_path, ledger, code
):
    case = Scenario(tmp_path, draft=[httpx.ConnectError("not sent")])
    case.start(max_calls=3)
    blocked = case.wait("blocked")
    assert blocked["calls"] == 2
    (tmp_path / case.run_id / "reservations.jsonl").write_bytes(ledger.encode())
    case.restart()
    with pytest.raises(RunProblem, match=code) as exc:
        case.control("resume")
    assert exc.value.status == 409
    assert case.runs.status(case.run_id) == blocked
    assert case.counts() == {"planning": 1, "draft": 1}


@pytest.mark.parametrize("request_again", [False, True])
def test_tool_round_countdown_requires_product_after_last_receipt(
    tmp_path, request_again
):
    call = {"tool_calls": [{"name": "text.analyze", "arguments": {"text": "Asters"}}]}
    last = call if request_again else {"text": "Plant asters."}
    case = Scenario(tmp_path, draft=[call, call, call, last])
    case.start(preview=True)
    case.wait("awaiting_confirmation")
    assert case.runs.confirm(case.run_id, tool_grants={"author": ["text.analyze"]})[0]
    final = case.wait("failed" if request_again else "succeeded")
    prompts = [p["messages"][0]["content"] for p in case.calls["draft"]]
    assert len(prompts) == 4
    for remaining, prompt in zip((3, 2, 1), prompts[:3], strict=True):
        assert f"Tool rounds left for this step: {remaining}." in prompt
        assert "Authorized schemas:" in prompt
    assert "Authorized schemas:" not in prompts[-1]
    assert "No tool rounds remain." in prompts[-1]
    assert "Return the work product now" in prompts[-1]
    assert len(final["evidence"]) == 3
    assert all(e["ok"] and e["operation_id"] in prompts[-1] for e in final["evidence"])
    if request_again:
        assert final["issue"]["code"] == "tool_limit"
        assert "synthesis" not in case.calls
    else:
        assert previous(case.calls["synthesis"][0])[0]["text"] == "Plant asters."


@pytest.mark.parametrize(
    "reason,code", [("length", "output_limit_no_text"), ("stop", "empty_reply")]
)
def test_empty_reply_keeps_original_receipt_without_replay(tmp_path, reason, code):
    empty = httpx.Response(
        200, json={"choices": [{"finish_reason": reason, "message": {"content": ""}}]}
    )
    case = Scenario(tmp_path, draft=[empty, {"text": "Must not be requested."}])
    case.start()
    failed = case.wait("failed")
    draft = _by_id(failed, "draft")
    assert failed["issue"]["code"] == draft["error"] == code
    assert case.counts() == {"planning": 1, "draft": 1}
    assert draft["receipts"] == [draft["receipt"]]
    assert draft["receipt"]["error_type"] == "empty_reply"
    assert draft["receipt"]["finish_reason"] == reason
    assert not draft.get("checkpoint") and not draft["reply"]


_DEEPSEEK = {
    "base_url": "https://api.deepseek.com/v1",
    "api_key": "synthetic-recovery-credential",
    "model": "mock-model",
    "max_output_tokens": 32000,
}


def _completion_with_limit(text="", reason="length"):
    return httpx.Response(
        200, json={"choices": [{"finish_reason": reason, "message": {"content": text}}]}
    )


@pytest.mark.parametrize(
    "gateway,reason,action,factor",
    [
        ("https://api.deepseek.com", "length", "retry", 2),
        (_DEEPSEEK["base_url"], "length", "resume", 1),
        (_DEEPSEEK["base_url"], "stop", "retry", 1),
        (HKCHAT_BASE_URL, "length", "retry", 1),
    ],
)
def test_only_explicit_deepseek_retry_after_empty_length_increases_budget(
    tmp_path, gateway, reason, action, factor
):
    config = {**_DEEPSEEK, "base_url": gateway, "model": HKCHAT_MODEL}
    case = Scenario(
        tmp_path, draft=[_completion_with_limit(reason=reason), {"text": "Asters."}]
    )
    case.runs.configure(config)
    case.start()
    failed = case.wait("failed")
    assert case.counts() == {"planning": 1, "draft": 1}
    original = _by_id(failed, "draft")["receipt"]
    assert original["error_type"] == "empty_reply"
    assert original["finish_reason"] == reason
    case.restart()
    case.runs.configure(config)
    kwargs = {"step_id": "draft"} if action == "retry" else {}
    assert case.control(action, **kwargs)[0]
    final = case.wait()
    assert case.counts() == {"planning": 1, "draft": 2, "synthesis": 1}
    first, retried = case.calls["draft"]
    assert retried["max_tokens"] == factor * first["max_tokens"]
    if gateway == HKCHAT_BASE_URL:
        assert first == retried
        assert retried["thinking"] == {"type": "disabled"}
        assert "reasoning_effort" not in retried
    old, new = _by_id(final, "draft")["receipts"]
    assert old == original and new["max_output_tokens"] == retried["max_tokens"]


@pytest.mark.parametrize("code", ["empty_reply", "output_limit_no_text"])
def test_retry_uses_current_deepseek_capability_on_a_legacy_checkpoint(tmp_path, code):
    case = Scenario(tmp_path, draft=[_completion_with_limit(), {"text": "Asters."}])
    case.runs.configure(_DEEPSEEK)
    case.start()
    failed = case.wait("failed")
    failed["provider"].pop("thinking")
    failed["provider"].pop("reasoning_effort")
    _by_id(failed, "draft")["error"] = failed["issue"]["code"] = code
    (tmp_path / case.run_id / "run.json").write_text(
        json.dumps(failed), encoding="utf-8"
    )
    case.restart()
    case.runs.configure({**_DEEPSEEK, "thinking": {"type": "disabled"}})
    assert case.control("retry", step_id="draft")[0]
    case.wait()
    initial, retry = case.calls["draft"]
    assert retry["max_tokens"] == 2 * initial["max_tokens"]
    assert retry["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in retry


@pytest.mark.parametrize("bound", ["max_output_tokens", "max_context_tokens"])
def test_deepseek_explicit_retry_cannot_override_configured_limits(tmp_path, bound):
    cap = 16000 if bound == "max_output_tokens" else 20000
    case = Scenario(tmp_path, draft=[_completion_with_limit(), {"text": "Asters."}])
    case.runs.configure({**_DEEPSEEK, bound: cap})
    case.start()
    case.wait("failed")
    assert case.control("retry", step_id="draft")[0]
    final = case.wait()
    initial, retry = [p["max_tokens"] for p in case.calls["draft"]]
    assert initial < retry < 2 * initial
    assert retry == _by_id(final, "draft")["receipt"]["max_output_tokens"]
    if bound == "max_output_tokens":
        assert retry == cap
    else:
        assert retry < cap


def test_deepseek_explicit_retry_does_not_multiply_a_continuation_twice(tmp_path):
    prefix = '{"text":"Plant '
    suffix = f'@@CONTINUE {len(prefix.encode())}\nasters."}}'
    case = Scenario(
        tmp_path,
        draft=[_completion_with_limit(prefix), _completion_with_limit(), suffix],
    )
    case.runs.configure(_DEEPSEEK)
    case.start()
    failed = case.wait("failed")
    assert failed["issue"]["code"] == "output_limit_no_text"
    assert len(case.calls["draft"]) == 2
    assert case.control("retry", step_id="draft")[0]
    final = case.wait()
    first, continuation, retry = case.calls["draft"]
    assert retry["max_tokens"] == continuation["max_tokens"] == 2 * first["max_tokens"]
    assert retry["messages"][-2] == {"role": "assistant", "content": prefix}
    assert _by_id(final, "draft")["reply"]["text"] == "Plant asters."


@pytest.mark.parametrize("after_manual_retry", [False, True])
def test_deepseek_schema_repairs_and_regeneration_keep_ordinary_budget(
    tmp_path, after_manual_retry
):
    script = ["malformed", "malformed", {"text": "Asters."}]
    if after_manual_retry:
        script.insert(0, _completion_with_limit())
    case = Scenario(tmp_path, draft=script)
    case.runs.configure(_DEEPSEEK)
    case.start()
    if after_manual_retry:
        case.wait("failed")
        assert case.control("retry", step_id="draft")[0]
    case.wait()
    sizes = [p["max_tokens"] for p in case.calls["draft"]]
    base = sizes[0]
    assert sizes == ([base, 2 * base, base, base] if after_manual_retry else [base] * 3)
