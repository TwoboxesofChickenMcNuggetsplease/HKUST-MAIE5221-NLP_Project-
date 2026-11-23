"""A stale, already-finished Coder can never be resumed or become current.

The only positive path is a new depth-one pair, explicitly requested by the
claimant at a proven idle boundary. The original pair stays historical.
"""

from dataclasses import dataclass

from macp.runtime import review_stages as stages
from macp.runtime.coder_proposals import read_handoff, read_patch
from macp.workspace.resume_control import ResumePoint

FRESH = "input_superseded_resume_fresh_pair"
_HUMAN_PAIR = 2  # 0: release Reviewer; 1: consume committed advisory; 2: *new* pair


@dataclass(frozen=True)
class Supersession:
    reason: str
    point: ResumePoint | None = None
    candidate: stages.SupersededCandidate | None = None


def _blocked(cause):
    return Supersession("input_superseded_" + cause + "_cancel_then_linked_item")


def _point(graph, child, revision):
    return ResumePoint(
        kind="review",
        run_id=graph.run.run_id,
        task_id=child[0].task_id,
        attempt_id=child[3].attempt_id,
        generation=child[3].generation,
        turn=_HUMAN_PAIR,
        input_revision=revision,
    )


def _history(bridge, member, item, previous, through):
    rows = bridge.workspace.revision_inputs(member, item.work_item_id, previous)
    selected = [(rev, msg) for rev, msg in rows if rev <= through]
    return (
        previous < through <= item.input_revision
        and tuple(rev for rev, _ in selected) == tuple(range(previous + 1, through + 1))
        and all(
            msg.sender_kind == "human"
            and msg.thread_id == item.thread_id
            and msg.workspace_id == item.workspace_id
            for _, msg in selected
        )
    )


def inspect(bridge, execution, receipt, member, *, dispatched=None):
    """Read-only. An unsafe stale stage has an actionable status, never a resume point."""
    controller, work_id = bridge.controller, execution.work_item_id
    item = bridge.workspace.get_item(member, work_id)
    if (
        item.cancel_requested
        or item.delivery_state not in {"in_progress", "in_review"}
        or item.input_revision <= 1
        or not controller.fixed_review
        or item.owner_id != member.user_id
        or not bridge._workspace_authorized(
            execution, receipt, input_revision=item.input_revision
        )
    ):
        return None
    graph = controller.load(receipt)
    if graph.run.state != "active" or graph.task.state != "succeeded":
        return None
    records = controller.committed_stage_records(receipt)
    if (
        len(records) != 1
        or records[0].source_claim_revision != item.claim_revision
        or records[0].source_input_revision >= item.input_revision
    ):
        return None
    if graph.round_index:
        return _blocked("revision_limit")
    stage = records[0]
    child = stages.reviewer(controller, receipt, 0)
    if child is None:
        return _blocked("outcome_unresolved")
    try:
        if not _history(
            bridge, member, item, stage.source_input_revision, item.input_revision
        ):
            return _blocked("outcome_unresolved")
        handoffs = controller.committed_handoffs(receipt)
        patch = read_patch(bridge.runtime, graph)
        proposal = read_handoff(bridge.runtime, graph)
        if (
            len(handoffs) != 1
            or len(stage.artifact_refs) != 1
            or patch is None
            or (patch[0].artifact_id, patch[0].content_hash)
            != (stage.artifact_refs[0].artifact_id, stage.artifact_refs[0].content_hash)
            or proposal is None
            or proposal.args.target_task_id != child[0].task_id
            or not all(
                c.ok and c.exit_code == 0 and c.timed_out is False
                for c in handoffs[0].checks
            )
        ):
            return _blocked("outcome_unresolved")
        reviewed = stages.review_record(controller, receipt, 0)
        raw = bridge.workspace.review_turn_for(child[3].attempt_id)
        if raw != (reviewed.turn if reviewed else None):
            return _blocked("outcome_unresolved")
        point = _point(graph, child, item.input_revision)
        if any(
            cmd.state == "uncertain"
            or cmd.state == "dispatched"
            and (cmd != dispatched or cmd.point != point)
            for cmd in bridge.workspace.resume_commands_for(work_id)
        ):
            return _blocked("outcome_unresolved")
        prior = stages.SupersededCandidate(
            stage, handoffs[0], reviewed, item.input_revision
        )
        cause = stages.human_revision_boundary(controller, graph, prior)
        return _blocked(cause) if cause else Supersession(FRESH, point, prior)
    except (ValueError, RuntimeError):
        return _blocked("outcome_unresolved")


def admitted_by_human(bridge, execution, receipt, revision):
    """Private durable provenance for the fresh Coder (no invented peer feedback)."""
    controller = bridge.controller
    graph = controller.load(receipt)
    if graph.round_index != 1:
        return False
    issued = tuple(
        cmd
        for cmd in bridge.workspace.resume_commands_for(execution.work_item_id)
        if cmd.point.kind == "review" and cmd.point.turn == _HUMAN_PAIR
    )
    if not issued:
        return False
    original = controller.load(receipt, initial=True)
    recorded = controller.committed_stage_records(receipt, initial=True)
    child = stages.reviewer(controller, receipt, 0)
    if child is None or len(recorded) != 1:
        return False
    stage = recorded[0]
    item = bridge.workspace.work_item(execution.work_item_id)
    member = bridge.workspace.member(execution.workspace_id, item.owner_id)
    if (
        stage.verdict != "accepted"
        or stage.source_claim_revision != execution.claim_revision
        or child[3].state != "ended"
        or item.input_revision != revision
        or not bridge._workspace_authorized(execution, receipt, input_revision=revision)
    ):
        return False
    reviewed = stages.review_record(controller, receipt, 0)
    if child[3].exit_reason == "cancelled":
        if (
            child[3].error_code != "input_superseded_before_review"
            or child[2].revocation_state != "revoked"
            or bridge.workspace.review_turn_for(child[3].attempt_id) is not None
        ):
            return False
    elif (
        reviewed is None
        or reviewed.report.evidence.snapshot != stage.candidate_snapshot
        or bridge.workspace.review_turn_for(child[3].attempt_id) != reviewed.turn
    ):
        return False
    for cmd in issued:
        target = cmd.point.input_revision
        if (
            stage.source_input_revision < target <= revision
            and cmd.point == _point(original, child, target)
            and _history(bridge, member, item, stage.source_input_revision, target)
        ):
            return True
    return False
