"""Opt-in actual B worker to D trace checks; scripted tools are not a sandbox."""

import asyncio
import json
from pathlib import Path
from uuid import uuid4

import pytest

from macp.contracts.handoff import HandoffResult
from macp.evaluation.scoring import score_handoff
from macp.telemetry.workspace import WorkspaceTrace, capture_worker_turn

# B is an opt-in dependency until its reviewed branch is integrated into D.
# isort: split
from macp.adapters.fake import FakeProvider
from macp.agents.runner import SingleTurnRunner
from macp.workspace.coder_demo import make_demo_case, replay_demo, request_identity
from macp.workspace.context_adapter import project_workspace_context

ROOT = Path(__file__).resolve().parents[2]


def archive(scenario, trace, raw):
    directory = ROOT / ".macp/team-evidence" / f"b-workspace-{scenario}-{uuid4().hex}"
    directory.mkdir(parents=True, exist_ok=False)
    payload = {
        "scope": "B worker / D telemetry with fake provider and scripted tools",
        "scenario": scenario,
        "trace": trace.model_dump(mode="json") if trace else None,
        "metrics": trace.metrics() if trace else None,
        "raw_b_evidence": raw,
        "runtime_gate": "not_run",
        "sandbox_gate": "not_run",
    }
    (directory / "evidence.json").write_text(
        json.dumps(payload, indent=2), encoding="utf-8"
    )
    (directory / "report.md").write_text(
        "# B Worker to D Trace\n\n"
        f"Scenario: {scenario}\n\n"
        "Partial worker evidence; root acceptance and real isolation were not executed.\n\n"
        "```json\n" + json.dumps(payload["metrics"], indent=2) + "\n```\n",
        encoding="utf-8",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scenario", "requests", "failed"),
    [
        ("valid", 6, 0),
        ("failing_check", 6, 0),
        ("missing_evidence", 6, 0),
        ("stale_result", 1, 1),
    ],
)
async def test_actual_workspace_turns_preserve_partial_coverage(
    scenario, requests, failed
):
    case = make_demo_case()
    raw = await replay_demo(case, scenario)
    trace = WorkspaceTrace(
        turns=tuple(capture_worker_turn(turn) for turn in case.worker.turns)
    )
    assert trace.metrics()["observed_model_attempts"] == requests
    assert trace.metrics()["failed_turns"] == failed
    assert trace.metrics()["total_tokens"] is None
    assert trace.task_acceptance == "not_evaluated"
    assert trace.turns[0].parent_task_id == case.binding.run.root_task_id
    assert trace.turns[0].assignment == trace.turns[-1].assignment
    assert (
        trace.turns[0].messages[0].workspace_message_id
        == case.host.source.workspace_message_id
    )
    assert trace.turns[0].request_record.identity == trace.turns[0].identity
    assert WorkspaceTrace.model_validate_json(trace.model_dump_json()) == trace
    if scenario == "stale_result":
        assert trace.turns[0].error_code == "turn_unauthorized"
        assert trace.turns[0].request_record.status == "validated"
    if scenario == "failing_check":
        handoff = HandoffResult.model_validate_json(json.dumps(raw["handoff"]))
        verdict = score_handoff(
            "inclusive-sum",
            handoff,
            case.host.candidate,
            lambda _: case.host.check,
            lambda *_: True,
        )
        assert verdict.outcome == "rejected"
    if scenario == "missing_evidence":
        assert raw["error_code"] == "handoff_check_unavailable"
    archive(scenario, trace, raw)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "error"),
    [("{}", "invalid_decision"), (RuntimeError("private-detail"), "provider_error")],
)
async def test_actual_failed_model_calls_reach_d(response, error):
    case = make_demo_case()
    projection = project_workspace_context(
        case.binding, host=case.host, messages=(case.host.source,)
    )
    worker = SingleTurnRunner(
        case.binding, projection, FakeProvider([response]), case.host.validator()
    )
    turn = await worker.run_turn(
        projection,
        request_identity(case.binding, 0),
        turn_index=0,
        authorize=case.host.authorize_turn,
    )
    trace = WorkspaceTrace(turns=(capture_worker_turn(turn),))
    assert trace.turns[0].error_code == error
    assert trace.turns[0].request_record.status == error
    assert trace.metrics()["observed_model_attempts"] == 1
    assert "private-detail" not in trace.model_dump_json()
    archive(error, trace, {"provider_requests": worker.provider.requests})


@pytest.mark.asyncio
async def test_actual_model_timeout_retains_charge_and_cancellation():
    case = make_demo_case()
    projection = project_workspace_context(
        case.binding, host=case.host, messages=(case.host.source,)
    )

    class WaitingFake(FakeProvider):
        async def single_generate_async(self, messages, **kwargs):
            self.single_generate(messages)
            await asyncio.Future()

    worker = SingleTurnRunner(
        case.binding, projection, WaitingFake(case.responses), case.host.validator()
    )
    turn = await worker.run_turn(
        projection,
        request_identity(case.binding, 0),
        turn_index=0,
        authorize=case.host.authorize_turn,
        timeout_seconds=0.02,
    )
    trace = WorkspaceTrace(turns=(capture_worker_turn(turn),))
    assert trace.turns[0].error_code == "model_timeout"
    assert trace.turns[0].request_record.status == "cancelled"
    assert trace.metrics()["observed_model_attempts"] == 1
    archive("timeout", trace, {"provider_requests": worker.provider.requests})


@pytest.mark.asyncio
async def test_denied_context_has_no_invented_worker_or_request():
    case = make_demo_case()
    raw = await replay_demo(case, "denied_context")
    assert raw["error_code"] == "context_unauthorized"
    assert raw["provider_request_count"] == 0
    assert not case.worker.turns
    archive("denied-context", None, raw)
