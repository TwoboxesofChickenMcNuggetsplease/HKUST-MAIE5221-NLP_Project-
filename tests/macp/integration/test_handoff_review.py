"""Offline Coder/Reviewer handoff evidence and same-root bounded rework."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from macp.adapters.fake import FakeProvider
from macp.adapters.provider_usage import TurnFailure
from macp.agents.handoff import PublicationEvidence, assemble_handoff
from macp.contracts.decisions import (
    ReportResultArgs,
    ReportResultDecision,
    SubmitHandoffDecision,
)
from macp.contracts.domain import BudgetRequest
from macp.messaging.context import ArtifactPreview
from macp.workspace.coder_demo import (
    DemoCase,
    ScriptedDemoHost,
    demo_id,
    request_identity,
)
from macp.workspace.review import (
    ReviewEvidence,
    ReviewPair,
    ReviewPlan,
    ReviewReport,
    RevisionPair,
    synthesize_report,
)
from macp.workspace.teammates import TeammateBinding
from macp.workspace.turns import WorkspaceTurnRunner
from tests.macp.integration.week03_host import (
    FakeTurnHost,
    RootLedger,
    child_binding,
    reviewer_host,
    validator_with_refs,
)


class PublicationHost(ScriptedDemoHost):
    def publication_evidence(
        self, binding: TeammateBinding
    ) -> PublicationEvidence | None:
        value = super().publication_evidence(binding)
        return (
            value.model_copy(update={"handoff_id": demo_id("handoff", self.number)})
            if value
            else None
        )


@dataclass(frozen=True)
class CodingStage:
    evidence: ReviewEvidence
    preview: ArtifactPreview
    reservations: RootLedger
    coder_host: PublicationHost
    worker: WorkspaceTurnRunner


async def coding_stage(
    fixture: DemoCase,
    *,
    coder: TeammateBinding,
    ledger: RootLedger,
    index: int,
    failing_check: bool = False,
    rework: RevisionPair | None = None,
) -> CodingStage:
    source = PublicationHost(coder, index)
    source.number = index
    source.message = source.message.model_copy(update={"body": "PRIVATE-CODER-THREAD"})
    host = FakeTurnHost(source, ledger)
    reviewer = child_binding(
        coder, 400 + index, review_artifact=source.candidate_artifact_id
    )
    pair = ReviewPair(coder=coder, reviewer=reviewer)
    substitutions = {
        fixture.host.base.snapshot_id: source.base.snapshot_id,
        fixture.binding.run.root_task_id: reviewer.task.task_id,
        fixture.binding.session.parent_agent_id: reviewer.session.agent_id,
        fixture.host.candidate_artifact_id: source.candidate_artifact_id,
        fixture.host.check_id: source.check_id,
    }
    responses = fixture.responses
    for old, new in substitutions.items():
        responses = tuple(response.replace(old, new) for response in responses)
    val = validator_with_refs(
        source, frozenset((reviewer.task.task_id, reviewer.session.agent_id))
    )
    worker = WorkspaceTurnRunner(
        coder, val, FakeProvider(responses), host=host, rework=rework
    )
    handoff_proposal, patch = None, None
    for i in range(len(responses)):
        host.observation_ids = tuple(source.observations)
        turn = await worker.run_turn(ledger.reserve(coder, i), turn_index=i)
        proposal = turn.decision
        assert proposal is not None, turn.receipt
        if isinstance(proposal, SubmitHandoffDecision):
            handoff_proposal = proposal
        if proposal.kind == "publish_artifact":
            patch = proposal.args.text
        source.consume_fake(proposal, i, failing_check=failing_check)
    assert (
        handoff_proposal is not None and patch is not None and source.check is not None
    )
    source.ended_attempt = coder.attempt.model_copy(
        update={"state": "ended", "exit_reason": "completed"}
    )
    handoff = assemble_handoff(coder, handoff_proposal, host=source)
    evidence = ReviewEvidence(
        pair=pair,
        input_revision=coder.source.input_revision,
        handoff_proposal=handoff_proposal,
        handoff=handoff,
        snapshot=source.candidate,
        required_check_ids=(source.check_id,),
    )
    preview = ArtifactPreview(
        artifact_id=evidence.candidate.artifact_id,
        sha256=evidence.candidate.content_hash,
        preview=patch,
    )
    return CodingStage(evidence, preview, ledger, source, worker)


def initial(fixture: DemoCase, calls: int = 14) -> TeammateBinding:
    run = fixture.binding.run.model_copy(
        update={"budget": BudgetRequest(max_model_calls=calls, max_tokens=16384)}
    )
    return fixture.binding.model_copy(update={"run": run})


def report_for(
    evidence: ReviewEvidence, *, request_changes: bool = False
) -> ReportResultDecision:
    return ReportResultDecision(
        kind="report_result",
        args=ReportResultArgs(
            artifact_ids=(evidence.candidate.artifact_id,),
            check_operation_ids=evidence.required_check_ids,
            summary="Review of the bound patch and captured check evidence.",
            claimed_outcome="partial" if request_changes else "completed",
            remaining_issues=("Resolve the failing check before resubmitting.",)
            if request_changes
            else (),
        ),
    )


def review_runner(
    stage: CodingStage, response: str
) -> tuple[FakeTurnHost, WorkspaceTurnRunner]:
    evidence = stage.evidence
    binding = evidence.pair.reviewer
    host = reviewer_host(
        binding, stage.reservations, stage.preview, evidence.handoff.checks[0]
    )
    # The mock can see Coder data, but the adapter must not pass it to the Reviewer.
    host.messages = {stage.coder_host.source: stage.coder_host.message}
    host.refs = (stage.coder_host.source,)
    host.observation_ids = ("operation_" + "a" * 64,)
    validator = validator_with_refs(
        stage.coder_host,
        frozenset((evidence.candidate.artifact_id, *evidence.required_check_ids)),
        review=True,
    )
    return host, WorkspaceTurnRunner(
        binding, validator, FakeProvider((response,)), host=host, review=evidence
    )


@pytest.fixture
async def first_stage(workspace_demo: DemoCase) -> CodingStage:
    binding = initial(workspace_demo)
    return await coding_stage(
        workspace_demo, coder=binding, ledger=RootLedger(binding.run), index=1
    )


@pytest.mark.asyncio
async def test_coder_reviewer_and_one_rework_pair_share_original_budget(
    workspace_demo: DemoCase,
):
    binding = initial(workspace_demo)
    ledger = RootLedger(binding.run)
    first = await coding_stage(
        workspace_demo, coder=binding, ledger=ledger, index=1, failing_check=True
    )
    evidence = first.evidence
    host, worker = review_runner(
        first, report_for(evidence, request_changes=True).model_dump_json()
    )
    request = ledger.reserve(worker.binding, 0)
    host.release = False
    with pytest.raises(TurnFailure, match="turn_unauthorized"):
        await worker.run_turn(request, turn_index=0)
    assert worker.provider.request_count == 0
    host.release = True
    result = await worker.run_turn(request, turn_index=0)
    review = result.review_report()
    assert review.evidence == evidence
    current = {
        "current_input_revision": evidence.input_revision,
        "current_candidate": evidence.candidate,
    }
    assert (
        synthesize_report(evidence, review, **current).args.claimed_outcome == "failed"
    )
    prompt = json.loads(worker.provider.requests[0][-1]["content"])
    assert prompt["allowed_kinds"] == ["report_result"]
    assert not prompt["tool_definitions"] and not prompt["capabilities"]
    assert set(prompt["reference_ids"]) == {
        evidence.candidate.artifact_id,
        *evidence.required_check_ids,
    }
    assert "PRIVATE-CODER-THREAD" not in str(prompt)
    assert str(first.coder_host.artifact.artifact_id) not in str(prompt)
    assert str(first.coder_host.base.snapshot_id) not in str(prompt)
    assert (
        prompt["context"]["artifacts"][0]["sha256"] == evidence.candidate.content_hash
    )
    assert len(prompt["context"]["recent_observations"]) == 1
    assert set(prompt["context"]["recent_observations"][0]) == {
        "operation_id",
        "safe_summary",
    }
    assert first.worker.provider is not worker.provider

    revised = child_binding(binding, 333)
    revised_source = PublicationHost(revised, 33)
    expected_pair = ReviewPair(
        coder=revised,
        reviewer=child_binding(
            revised, 433, review_artifact=revised_source.candidate_artifact_id
        ),
    )
    before_rework = ReviewPlan(initial=evidence.pair)
    plan = before_rework.with_revision(review, expected_pair, **current)
    plan = ReviewPlan.model_validate_json(plan.model_dump_json())
    assert plan.revision is not None and plan.revision.pair == expected_pair
    second = await coding_stage(
        workspace_demo, coder=revised, ledger=ledger, index=33, rework=plan.revision
    )
    assert second.evidence.pair == plan.revision.pair
    rework_prompt = json.loads(second.worker.provider.requests[0][-1]["content"])
    rework_inputs = json.loads(rework_prompt["context"]["assignment"]["objective"])
    assert rework_inputs["review_feedback_for_revision"] == {
        "candidate_sha256": evidence.candidate.content_hash,
        "reviewed_input_revision": evidence.input_revision,
        "findings": ["Resolve the failing check before resubmitting."],
    }
    second_host, second_worker = review_runner(
        second, report_for(second.evidence).model_dump_json()
    )
    result = await second_worker.run_turn(
        second_host.ledger.reserve(second_worker.binding, 0), turn_index=0
    )
    revised_review = result.review_report()
    revision_current = {
        "current_input_revision": second.evidence.input_revision,
        "current_candidate": second.evidence.candidate,
    }
    summary = synthesize_report(second.evidence, revised_review, **revision_current)
    assert summary.args.claimed_outcome == "completed"  # Still only a proposal.
    assert summary.args.artifact_ids == (second.evidence.candidate.artifact_id,)
    assert summary.args.check_operation_ids == second.evidence.required_check_ids
    assert "Advisory synthesis" in summary.args.summary
    assert second.evidence.candidate.content_hash in summary.args.summary
    assert len(ledger.reservations) == 14
    assert {claim.run_id for claim in ledger.reservations} == {binding.run.run_id}
    assert len({claim.session_id for claim in ledger.reservations}) == 4
    assert len({claim.budget_reservation_id for claim in ledger.reservations}) == 14
    assert all(
        t.model_request.total_tokens is None
        for t in (*first.worker.receipts, *second.worker.receipts)
        if t.model_request
    )
    with pytest.raises(RuntimeError, match="exhausted"):
        ledger.reserve(second_worker.binding, 1)
    with pytest.raises(TurnFailure, match="review_revision_limit"):
        plan.with_revision(revised_review, expected_pair, **revision_current)
    with pytest.raises(TurnFailure, match="stale_review_candidate"):
        synthesize_report(evidence, review, **revision_current)


@pytest.mark.parametrize(
    "bad_input",
    [
        "candidate",
        "wrong_bytes",
        "oversized_patch",
        "missing_check",
        "changed_check",
        "revision",
    ],
)
@pytest.mark.asyncio
async def test_reviewer_fails_closed_before_calling_the_model(
    first_stage: CodingStage, bad_input: str
):
    evidence = first_stage.evidence
    host, worker = review_runner(first_stage, report_for(evidence).model_dump_json())
    if bad_input in {"candidate", "wrong_bytes"}:
        edit = (
            {"sha256": "f" * 64}
            if bad_input == "candidate"
            else {"preview": "Unbound contents"}
        )
        host.artifacts[evidence.candidate.artifact_id] = first_stage.preview.model_copy(
            update=edit
        )
        code = "review_candidate_hash_mismatch"
    elif bad_input == "oversized_patch":
        host.artifacts[evidence.candidate.artifact_id] = first_stage.preview.model_copy(
            update={"preview": "x" * 1025},
        )
        code = "review_candidate_limit_exceeded"
    elif bad_input == "missing_check":
        host.observations.clear()
        code = "review_check_evidence_mismatch"
    elif bad_input == "changed_check":
        check = evidence.handoff.checks[0]
        host.observations[check.operation_id] = check.model_copy(
            update={"ok": False, "exit_code": 1}
        )
        code = "review_check_evidence_mismatch"
    else:
        host.revision += 1
        code = "stale_review_input_revision"
    with pytest.raises(TurnFailure, match=code):
        await worker.run_turn(host.ledger.reserve(worker.binding, 0), turn_index=0)
    assert worker.provider.request_count == 0


@pytest.mark.parametrize(
    "illegal",
    ["missing_evidence", "wrong_candidate", "tool_request", "oversize_findings"],
)
@pytest.mark.asyncio
async def test_review_output_must_be_a_bounded_evidence_citing_report(
    first_stage: CodingStage, illegal: str
):
    evidence = first_stage.evidence
    decision = report_for(evidence).model_dump(mode="json")
    if illegal == "missing_evidence":
        decision["args"]["check_operation_ids"] = []
    elif illegal == "wrong_candidate":
        decision["args"]["artifact_ids"] = [first_stage.coder_host.artifact.artifact_id]
    elif illegal == "oversize_findings":
        decision["args"].update(claimed_outcome="partial", remaining_issues=["x" * 513])
    else:
        decision = {
            "kind": "call_tool",
            "args": {
                "tool_name": "fs.read",
                "arguments": {"path": "calculator.py"},
            },
        }
    host, worker = review_runner(first_stage, json.dumps(decision))
    turn = await worker.run_turn(host.ledger.reserve(worker.binding, 0), turn_index=0)
    assert turn.decision is None and turn.receipt.error_code
    assert worker.provider.request_count == 1


def test_rework_does_not_change_claim_root_or_private_execution(
    first_stage: CodingStage,
):
    evidence = first_stage.evidence
    coder = evidence.pair.coder
    reviewer = evidence.pair.reviewer
    report = ReviewReport(
        evidence=evidence,
        decision=report_for(evidence, request_changes=True),
        request=request_identity(reviewer, 0),
    )
    plan = ReviewPlan(initial=evidence.pair)
    current = {
        "current_input_revision": evidence.input_revision,
        "current_candidate": evidence.candidate,
    }
    with pytest.raises(TurnFailure, match="review_revision_not_admissible"):
        plan.with_revision(report, evidence.pair, **current)
    with pytest.raises(TurnFailure, match="stale_review_input_revision"):
        plan.with_revision(
            report,
            evidence.pair,
            **(current | {"current_input_revision": evidence.input_revision + 1}),
        )
    new_coder = child_binding(coder, 222)
    new_reviewer = child_binding(coder, 223, review_artifact=demo_id("artifact", 99))
    for change in (
        {"wall_deadline_at": coder.run.wall_deadline_at + timedelta(seconds=60)},
        {"root_ledger_id": demo_id("ledger", 38)},
    ):
        changed_run = coder.run.model_copy(update=change)
        pair = ReviewPair(
            coder=new_coder.model_copy(update={"run": changed_run}),
            reviewer=new_reviewer.model_copy(update={"run": changed_run}),
        )
        with pytest.raises(TurnFailure, match="review_revision_not_admissible"):
            plan.with_revision(report, pair, **current)
    expired = coder.run.model_copy(
        update={"wall_deadline_at": datetime.now(UTC) - timedelta(seconds=1)}
    )
    expired_pair = ReviewPair(
        coder=new_coder.model_copy(update={"run": expired}),
        reviewer=new_reviewer.model_copy(update={"run": expired}),
    )
    with pytest.raises(TurnFailure, match="review_root_not_active"):
        plan.with_revision(report, expired_pair, **current)
    with pytest.raises(ValidationError):
        evidence.model_copy(
            update={"handoff": evidence.handoff.model_copy(update={"checks": ()})}
        )
    with pytest.raises(ValidationError):
        evidence.model_copy(
            update={
                "snapshot": evidence.snapshot.model_copy(
                    update={"content_hash": "a" * 64}
                )
            }
        )
    assert (
        synthesize_report(evidence, None, **current).args.claimed_outcome == "partial"
    )
