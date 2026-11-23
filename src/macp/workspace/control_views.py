"""Read-only Week 3 views; no provider calls, publication, or permission grants."""

from __future__ import annotations

import re

from macp.workspace.store import WorkspaceAuthorizationError, WorkspaceConflictError


def bound_run(service, member, work_item_id):
    """Resolve the execution via the visible work item, not a client-supplied run ID."""
    item = service.workspace.get_item(member, work_item_id)
    bindings = service.workspace.bindings(item.work_item_id)
    if not bindings:
        return None
    if len(bindings) != 1:
        raise WorkspaceConflictError("Expected one durable root binding.")
    binding = bindings[0]
    command = service.workspace.command(binding.command_id)
    project = service.workspace.workspace(member.workspace_id)
    with service.runtime.transaction() as tx:
        run = tx.get_run(binding.run_id)
    if (
        run is None
        or command is None
        or project is None
        or (binding.workspace_id, binding.work_item_id, binding.claim_revision)
        != (item.workspace_id, item.work_item_id, item.claim_revision)
        or (run.project_id, run.root_task_id, run.owner_id)
        != (project.project_id, binding.root_task_id, item.owner_id)
        or (command.work_item_id, command.actor_id) != (item.work_item_id, run.owner_id)
    ):
        raise WorkspaceConflictError("Cannot establish the current root binding.")
    return run


def _observations(bridge, member, work_item_id):
    """Drop private report text, paths, captured output and model-provided strings."""
    try:
        evidence = bridge.evidence_view(member, work_item_id)
    except WorkspaceAuthorizationError:
        return {"coding": [], "root": []}, None
    review = evidence.get("review")
    return {
        "coding": [
            {
                "snapshot_sha256": stage.candidate_snapshot.content_hash,
                "candidate_sha256": [ref.content_hash for ref in stage.artifact_refs],
                "check_operation_ids": stage.required_check_ids,
                "verdict": stage.verdict,
                "backend": stage.check_origin.backend if stage.check_origin else None,
            }
            for entry in evidence["coding_stages"]
            for stage in (entry["stage"],)
        ],
        "root": [
            {
                "snapshot_sha256": check.candidate_snapshot.content_hash,
                "operation_id": check.operation_id,
                "verdict": check.root_final_validation,
                "backend": check.check_origin.backend,
            }
            for check in evidence.get("root_checks", ())
        ],
    }, (
        {
            key: review[key]
            for key in (
                "stage",
                "reviewer_task_id",
                "reviewer_attempt_id",
                "review_request_id",
                "candidate_sha256",
                "snapshot_sha256",
                "input_revision",
                "claimed_outcome",
            )
        }
        if review
        else None
    )


def work_status(service, member, work_item_id):
    status = service.workspace.control_status(member, work_item_id)
    run = bound_run(service, member, work_item_id)
    try:
        target = service.bridge.delivery_target(member, work_item_id)
    except WorkspaceAuthorizationError:
        # Board visibility does not confer the artifact ACL. Suppress *all*
        # target references instead of returning a partly authorized candidate.
        target = None
    checks, review = _observations(service.bridge, member, work_item_id)
    return {
        **status,
        "run_id": run.run_id if run else None,
        "root_state": run.state if run else None,
        "checks": checks,
        "review": review,
        "delivery_target": target,
        "last_delivery_review": service.workspace.latest_delivery_review(member, target)
        if target
        else None,
    }


_SAFE_LABEL = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


def _label(value):
    """Conservative literal for Markdown. Never render free-form worker/human prose."""
    if value is None:
        return "unknown"
    value = str(value)
    return value if _SAFE_LABEL.fullmatch(value) else "not_displayed"


def export_work(service, member, work_item_id):
    status = work_status(service, member, work_item_id)
    item = status["item"]
    # Build the export from an allowlist, not the entire JSON of an item or
    # evidence bundle. Even the objective can contain pasted credentials/HTML.
    run = (
        bound_run(service, member, work_item_id)
        if item.owner_id == member.user_id
        else None
    )
    summary = {
        "work_item_id": item.work_item_id,
        "run_id": status["run_id"],
        "predecessor_id": item.predecessor_id,
        "owner_id": item.owner_id,
        "revision": item.revision,
        "claim_revision": item.claim_revision,
        "input_revision": item.input_revision,
        "acknowledged_input_revision": item.acknowledged_input_revision,
        "input_sha256": status["input_sha256"],
        "stage": item.stage,
        "root_state": status["root_state"],
        "execution_outcome": _label(item.execution_outcome),
        "waiting_reason": _label(item.waiting_reason),
        "cleanup_status": item.cleanup_status,
        "delivery_state": item.delivery_state,
        "delivery_accepted": item.delivery_accepted,
    }
    target, receipt = status["delivery_target"], status["last_delivery_review"]
    checks = status["checks"]
    metrics = None
    if item.owner_id == member.user_id:
        claim = service.workspace.command_for_item(work_item_id)
        if claim is None:
            raise WorkspaceConflictError("The accounting claim is unavailable.")
        metrics = {
            **service.workspace.observed_request_metrics(
                member, work_item_id, bound_run_id=run.run_id if run else None
            ),
            "budget_model_calls": claim.budget.max_model_calls,
            "budget_tokens": claim.budget.max_tokens,
            "wall_deadline_at": claim.deadline_at.isoformat().replace("+00:00", "Z"),
            "provider": run.provider if run else None,
            "tool_requests_recorded": sum(
                op.kind == "execute" for op in service.runtime.list_outbox(run.run_id)
            )
            if run
            else None,
        }
    lines = [
        "# Workspace delivery report",
        "",
        *(f"- {key}: `{_label(value)}`" for key, value in summary.items()),
        "",
        "## Authorized evidence",
        "",
    ]
    for stage in checks["coding"]:
        lines.append(
            f"- Coder ({_label(stage['backend'])}): `{_label(stage['verdict'])}`; "
            f"snapshot `{_label(stage['snapshot_sha256'])}`."
        )
        lines.extend(
            f"  - Candidate SHA-256: `{_label(value)}`."
            for value in stage["candidate_sha256"]
        )
        lines.extend(
            f"  - Check: `{_label(value)}`." for value in stage["check_operation_ids"]
        )
    for check in checks["root"]:
        lines.append(
            f"- Independent root check ({_label(check['backend'])}): "
            f"`{_label(check['operation_id'])}`, `{_label(check['verdict'])}`."
        )
    if not checks["coding"] and not checks["root"]:
        lines.append("- No authorized check evidence is available.")
    review = status["review"]
    if review:
        lines.append(
            f"- Reviewer report (advisory): `{_label(review['claimed_outcome'])}`; "
            f"task `{_label(review['reviewer_task_id'])}`, request `{_label(review['review_request_id'])}`."
        )
    if target:
        lines.append(
            "- The current reviewed candidate passed the independent root check."
        )
    if receipt:
        lines.append(
            f"- Human decision: `{receipt.decision}` by `{_label(receipt.actor_id)}`, "
            f"receipt `{_label(receipt.review_id)}`."
        )
    lines.extend(("", "## Root metrics", ""))
    if metrics is None:
        lines.append("- Run accounting is not available to this reader.")
    else:
        lines.extend(f"- {key}: `{_label(value)}`" for key, value in metrics.items())
    return {
        "schema_version": "workspace-report/1",
        "summary": summary,
        "checks": checks,
        "review": review,
        "delivery_target": target,
        "last_delivery_review": receipt,
        "metrics": metrics,
        "markdown": "\n".join(lines) + "\n",
    }
