"""Replay Member B's Coder transcript with in-memory, explicitly fake host data.

No tool, subprocess, container, database, scheduler or live provider is used.
The small schemas below are demo fixtures to replace with C's registered models
at integration. They are not a production tool broker or isolation boundary.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from macp.contracts.domain import (
    AgentSession,
    Attempt,
    BudgetRequest,
    Grant,
    Run,
    ScopeRequest,
    Task,
)
from macp.workspace.teammates import (
    TeammateBinding,
    TeammateRegistry,
    WorkspaceAssignment,
)


def demo_id(prefix: str, number: int) -> str:
    return f"{prefix}_{UUID(int=number, version=4).hex}"


def make_demo_binding(registry: TeammateRegistry, index: int = 1) -> TeammateBinding:
    """Construct example host admission records, never production authorities."""
    number = index * 10
    now = datetime.now(UTC)
    expires = now + timedelta(minutes=10)
    run = Run(
        run_id=demo_id("run", number),
        owner_id=demo_id("user", 1),
        project_id=demo_id("project", 1),
        root_task_id=demo_id("task", number + 1),
        policy_version="mvp_policy_v1",
        provider="fake",
        provider_config_version="fake_v1",
        active_deadline_seconds=600,
        wall_deadline_at=expires,
        root_ledger_id=demo_id("ledger", number),
        budget=BudgetRequest(max_model_calls=6, max_tokens=8192),
    )
    session = AgentSession(
        session_id=demo_id("session", number + 2),
        agent_id=demo_id("agent", number + 2),
        profile_id="coder_v1",
        profile_version="coder_v1",
        run_id=run.run_id,
        parent_agent_id=demo_id("agent", number + 1),
        depth=1,
        grant_id=demo_id("grant", number + 2),
        state="active",
    )
    task = Task(
        task_id=demo_id("task", number + 2),
        run_id=run.run_id,
        parent_task_id=run.root_task_id,
        objective="Repair inclusive_sum so that it includes every input number.",
        acceptance_criteria=(
            "Preserve empty-input behavior and include the final number.",
        ),
        assignee=session.session_id,
        grant_id=session.grant_id,
        state="running",
    )
    attempt = Attempt(
        attempt_id=demo_id("attempt", number + 2),
        task_id=task.task_id,
        session_id=session.session_id,
        generation=task.current_generation,
        state="running",
        lease_owner=demo_id("host", 1),
        lease_expires_at=expires,
    )
    grant = Grant(
        grant_id=session.grant_id,
        parent_grant_id=demo_id("grant", number + 1),
        issuer_id=session.parent_agent_id,
        subject_id=session.agent_id,
        project_id=run.project_id,
        run_id=run.run_id,
        tool_capabilities=("fs.read", "fs.write", "python.exec"),
        readable_resources=(demo_id("resource", number + 2),),
        writable_resources=(demo_id("resource", number + 2),),
        permitted_channels=(demo_id("channel", number + 2),),
        delegable_subset=ScopeRequest(),
        expires_at=expires,
        policy_version=run.policy_version,
    )
    return registry.bind(
        WorkspaceAssignment(
            workspace_id="workspace_demo",
            work_item_id=f"workitem_{index}",
            thread_id=f"thread_{index}",
            teammate_id="teammate_coder",
            claim_revision=1,
            input_revision=1,
            input_artifact_ids=(demo_id("artifact", number + 3),),
        ),
        run=run,
        task=task,
        attempt=attempt,
        session=session,
        grant=grant,
    )
