"""Coder adapter integration with scripted effects; no sandbox pass is claimed."""

import json

import pytest

from macp.workspace.coder_demo import make_demo_case, replay_demo

pytestmark = pytest.mark.usefixtures("week02_no_network")


@pytest.mark.asyncio
async def test_coder_transcript_has_one_request_per_action_and_check_linked_handoff(
    workspace_demo,
):
    report = await replay_demo(workspace_demo)
    assert report["status"] == "assembled"
    assert report["provider_request_count"] == 6
    assert report["fake_tool_dispatch_count"] == 3
    assert report["real_tool_dispatch_count"] == 0
    assert report["sandbox_verification"] == "not_run"
    assert report["task_acceptance"] == "not_evaluated"
    assert report["transcript_version"] == "coder-transcript/1"
    assert len(report["transcript_sha256"]) == 64
    assert [turn["decision"]["kind"] for turn in report["turns"]] == [
        "call_tool",
        "call_tool",
        "call_tool",
        "publish_artifact",
        "submit_handoff",
        "report_result",
    ]
    binding, host = workspace_demo.binding, workspace_demo.host
    handoff = report["handoff"]
    assert handoff["run_id"] == binding.run.run_id
    assert handoff["attempt_id"] == binding.attempt.attempt_id
    assert (
        handoff["artifact_refs"][0]["content_hash"]
        == host.candidate_artifact.content_hash
    )
    assert handoff["base_snapshot"] == host.base.model_dump(mode="json")
    assert handoff["checks"][0]["operation_id"] == host.check_id
    assert (
        handoff["checks"][0]["checked_snapshot"]["content_hash"]
        == host.expected_candidate_hash
    )
    assert handoff["changed_files"] == ["calculator.py"]
    assert handoff["worker_exit_reason"] == "completed"
    for record in report["request_records"]:
        assert record["request_attempts"] == 1 and record["elapsed_ms"] >= 0
        assert record["identity"]["run_id"] == binding.run.run_id
        assert record["prompt_version"] == "durable-turn/1"
        assert record["profile_version"] == "coder_v1"
        assert record["total_tokens"] is None and record["cost"] is None
    assert (
        len({record["identity"]["request_id"] for record in report["request_records"]})
        == 6
    )
    assert len(report["raw_evidence"]["provider_requests"]) == 6
    assert report["raw_evidence"]["full_tool_observations"][2][
        "safe_summary"
    ].startswith("Scripted fake")


@pytest.mark.parametrize(
    ("scenario", "expected", "requests", "tools"),
    [
        ("invalid_decision", "invalid_decision", 1, 0),
        ("provider_error", "provider_error", 1, 0),
        ("denied_context", "context_unauthorized", 0, 0),
        ("stale_result", "turn_unauthorized", 1, 0),
        ("missing_evidence", "handoff_check_unavailable", 6, 3),
    ],
)
@pytest.mark.asyncio
async def test_failure_cases_are_typed_and_never_accept(
    scenario, expected, requests, tools
):
    report = await replay_demo(make_demo_case(), scenario)
    assert report["error_code"] == expected
    assert report["provider_request_count"] == requests
    assert report["fake_tool_dispatch_count"] == tools
    assert report["task_acceptance"] == "not_evaluated"
    assert report["handoff"] is None
    assert "private-provider-detail" not in json.dumps(report)
    if scenario == "stale_result":
        assert report["turns"][0]["decision"] is None
        assert report["request_records"][0]["status"] == "validated"
    if scenario == "invalid_decision":
        assert (
            json.loads(report["raw_evidence"]["scripted_responses"][0])["grant_id"]
            == "forged"
        )


@pytest.mark.asyncio
async def test_failing_checks_survive_assembly_and_are_rejected_by_frozen_scoring(
    workspace_demo,
):
    from macp.contracts.handoff import HandoffResult
    from macp.evaluation.scoring import score_handoff

    report = await replay_demo(workspace_demo, "failing_check")
    assert report["handoff"]["checks"][0]["exit_code"] == 1
    handoff = HandoffResult.model_validate_json(json.dumps(report["handoff"]))
    host = workspace_demo.host
    verdict = score_handoff(
        "inclusive-sum", handoff, host.candidate, lambda _: host.check, lambda *_: True
    )
    assert verdict.outcome == "rejected"
    assert report["task_acceptance"] == "not_evaluated"


@pytest.mark.asyncio
async def test_same_teammate_two_transcripts_never_share_private_context(
    week02_no_network,
):
    first = make_demo_case(thread_body="FIRST_PRIVATE_SENTINEL")
    second = make_demo_case(2, first.registry, thread_body="SECOND_PRIVATE_SENTINEL")
    left = await replay_demo(first)
    right = await replay_demo(second)
    left_prompts = json.dumps(left["raw_evidence"]["provider_requests"])
    right_prompts = json.dumps(right["raw_evidence"]["provider_requests"])
    assert (
        "FIRST_PRIVATE_SENTINEL" in left_prompts
        and "FIRST_PRIVATE_SENTINEL" not in right_prompts
    )
    assert (
        "SECOND_PRIVATE_SENTINEL" in right_prompts
        and "SECOND_PRIVATE_SENTINEL" not in left_prompts
    )
    assert (
        left["workspace_assignment"]["teammate_id"]
        == right["workspace_assignment"]["teammate_id"]
    )
    assert (
        left["runtime_session"]["session_id"] != right["runtime_session"]["session_id"]
    )
    left_requests = {item["identity"]["request_id"] for item in left["request_records"]}
    right_requests = {
        item["identity"]["request_id"] for item in right["request_records"]
    }
    assert not left_requests.intersection(right_requests)
