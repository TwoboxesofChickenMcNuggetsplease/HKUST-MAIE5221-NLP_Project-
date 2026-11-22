"""Model narrative cannot manufacture a snapshot, observed check or success."""

import pytest

from macp.adapters.provider_usage import TurnFailure
from macp.agents.handoff import assemble_handoff
from macp.workspace.coder_demo import demo_id, replay_demo


@pytest.fixture
async def completed_demo(workspace_demo):
    await replay_demo(workspace_demo)
    return workspace_demo


@pytest.mark.asyncio
async def test_submit_handoff_and_report_result_use_the_same_host_facts(completed_demo):
    demo = completed_demo
    submit = assemble_handoff(
        demo.binding, demo.worker.turns[-2].decision, host=demo.host
    )
    report = assemble_handoff(
        demo.binding, demo.worker.turns[-1].decision, host=demo.host
    )
    assert (
        submit.artifact_refs == report.artifact_refs == (demo.host.candidate_artifact,)
    )
    assert submit.checks == report.checks == (demo.host.check,)
    assert submit.base_snapshot == demo.host.base
    assert submit.changed_files == ("calculator.py",)
    assert submit.worker_exit_reason == "completed"


@pytest.mark.parametrize(
    "case",
    [
        "missing_artifact",
        "wrong_artifact",
        "missing_check",
        "wrong_check",
        "wrong_snapshot",
        "stale_attempt",
        "live_attempt",
        "denied",
        "missing_required_check",
    ],
)
@pytest.mark.asyncio
async def test_unverified_handoff_is_rejected(completed_demo, monkeypatch, case):
    demo, expected = completed_demo, ""
    proposal = demo.worker.turns[-1].decision
    if case == "missing_artifact":
        demo.host.candidate_artifact = None
        expected = "handoff_artifact_unavailable"
    elif case == "wrong_artifact":
        demo.host.candidate_artifact = demo.host.candidate_artifact.model_copy(
            update={"artifact_id": demo_id("artifact", 99)}
        )
        expected = "handoff_artifact_unavailable"
    elif case == "missing_check":
        demo.host.check = None
        expected = "handoff_check_unavailable"
    elif case == "wrong_check":
        demo.host.check = demo.host.check.model_copy(
            update={"operation_id": "operation_" + "e" * 64}
        )
        expected = "handoff_check_unavailable"
    elif case == "wrong_snapshot":
        demo.host.check = demo.host.check.model_copy(
            update={"checked_snapshot": demo.host.base}
        )
        expected = "handoff_snapshot_mismatch"
    elif case == "stale_attempt":
        demo.host.ended_attempt = demo.host.ended_attempt.model_copy(
            update={"generation": 1}
        )
        expected = "handoff_attempt_mismatch"
    elif case == "live_attempt":
        demo.host.ended_attempt = demo.binding.attempt
        expected = "handoff_attempt_mismatch"
    elif case == "denied":
        demo.host.allow_result = False
        expected = "handoff_unauthorized"
    elif case == "missing_required_check":
        proposal = proposal.model_copy(
            update={
                "args": proposal.args.model_copy(update={"check_operation_ids": ()})
            }
        )
        expected = "handoff_check_set_mismatch"
    with pytest.raises(TurnFailure, match=expected):
        assemble_handoff(demo.binding, proposal, host=demo.host)


@pytest.mark.asyncio
async def test_evidence_outage_does_not_leak_details_or_accept(
    completed_demo, monkeypatch
):
    demo = completed_demo

    def unavailable(*_):
        raise RuntimeError("private-storage-detail")

    monkeypatch.setattr(demo.host, "resolve_check", unavailable)
    with pytest.raises(TurnFailure, match="handoff_evidence_unavailable") as error:
        assemble_handoff(demo.binding, demo.worker.turns[-1].decision, host=demo.host)
    assert "private-storage-detail" not in str(error.value)
