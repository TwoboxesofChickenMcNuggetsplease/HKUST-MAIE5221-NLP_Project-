"""Replay Member B's Coder transcript with in-memory, explicitly fake host data.

No tool, subprocess, container, database, scheduler or live provider is used.
The small schemas below are demo fixtures to replace with C's registered models
at integration. They are not a production tool broker or isolation boundary.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated
from uuid import UUID

from pydantic import Field

from macp.adapters.provider_usage import RequestIdentity
from macp.agents.decisions import DecisionValidator
from macp.agents.runner import SingleTurnRunner
from macp.contracts.decisions import (
    DecisionContext,
    TurnDecision,
    load_operation_policy,
)
from macp.contracts.domain import (
    AgentSession,
    ArtifactRef,
    Attempt,
    BudgetRequest,
    Grant,
    ModelProposal,
    NonEmptyText,
    RelativePath,
    Run,
    ScopeRequest,
    SnapshotRef,
    Task,
    derive_operation_id,
)
from macp.contracts.handoff import CheckEvidence, OperationObservation
from macp.contracts.messages import Message
from macp.evaluation.fixtures import load_fixture_registry
from macp.messaging.context import ArtifactPreview
from macp.workspace.context_adapter import ThreadMessageRef, project_workspace_context
from macp.workspace.teammates import (
    TeammateBinding,
    TeammateRegistry,
    WorkspaceAssignment,
)

ROOT = Path(__file__).resolve().parents[3]


def demo_id(prefix: str, number: int) -> str:
    return f"{prefix}_{UUID(int=number, version=4).hex}"


class DemoReadArgs(ModelProposal):
    path: RelativePath


class DemoWriteArgs(DemoReadArgs):
    text: NonEmptyText


class DemoPythonArgs(ModelProposal):
    argv: tuple[NonEmptyText, ...] = Field(min_length=1)
    timeout_seconds: Annotated[int, Field(strict=True, ge=1, le=60)]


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


class ScriptedDemoHost:
    """Read-only context resolvers plus a fake in-memory transcript consumer.

    Authorization callbacks are deliberately test doubles. A supplies real
    durable authority, reservations, identity resolution and effect dispatch.
    """

    def __init__(self, binding: TeammateBinding, index: int = 1) -> None:
        self.binding = binding
        number = index * 10
        fixture = next(
            item
            for item in load_fixture_registry()
            if item.fixture_id == "inclusive-sum"
        )
        self.fixture_hash = hashlib.sha256(
            (fixture.root.parent / "manifest.json").read_bytes()
        ).hexdigest()
        self.initial = (fixture.root / "initial/calculator.py").read_text(
            encoding="utf-8"
        )
        self.expected_candidate_hash = hashlib.sha256(
            (fixture.root / "solutions/correct/calculator.py").read_bytes(),
        ).hexdigest()
        self.source = ThreadMessageRef(
            workspace_message_id=f"workspace_message_{index}",
            input_revision=1,
            message_id=demo_id("message", number + 3),
        )
        self.message = Message(
            message_id=self.source.message_id,
            run_id=binding.run.run_id,
            channel_id=binding.grant.permitted_channels[0],
            sender_id=binding.run.owner_id,
            recipient_ids=(binding.session.agent_id,),
            sender_kind="human",
            type="human_request",
            correlation_id=None,
            reply_to=None,
            task_id=binding.task.task_id,
            created_at=datetime.now(UTC),
            channel_sequence=1,
            body="Please include the final number and retain the empty-input case.",
        )
        self.artifact = ArtifactPreview(
            artifact_id=binding.source.input_artifact_ids[0],
            sha256=hashlib.sha256(self.initial.encode()).hexdigest(),
            preview=self.initial,
        )
        self.base = SnapshotRef(
            snapshot_id=demo_id("snapshot", number + 3),
            content_hash=self.artifact.sha256,
            revision="fixture_inclusive_sum_v1",
        )
        self.candidate = SnapshotRef(
            snapshot_id=demo_id("snapshot", number + 4),
            content_hash=self.expected_candidate_hash,
            revision="candidate_v1",
        )
        self.candidate_artifact_id = demo_id("artifact", number + 4)
        self.check_id = derive_operation_id(binding.attempt.attempt_id, 2, 0)
        self.files = {"calculator.py": self.initial}
        self.observations: dict[str, OperationObservation] = {}
        self.candidate_artifact: ArtifactRef | None = None
        self.check: CheckEvidence | None = None
        self.ended_attempt: Attempt | None = None
        self.allow_context = True
        self.allow_result = True
        self.fake_tool_dispatch_count = 0

    def authorize_context(self, binding: TeammateBinding) -> bool:
        return binding == self.binding and self.allow_context

    def resolve_message(
        self, binding: TeammateBinding, source: ThreadMessageRef
    ) -> Message | None:
        return (
            self.message if binding == self.binding and source == self.source else None
        )

    def resolve_artifact(
        self, binding: TeammateBinding, artifact_id: str
    ) -> ArtifactPreview | None:
        return (
            self.artifact
            if binding == self.binding and artifact_id == self.artifact.artifact_id
            else None
        )

    def resolve_observation(
        self, binding: TeammateBinding, operation_id: str
    ) -> OperationObservation | None:
        return self.observations.get(operation_id) if binding == self.binding else None

    def authorize_turn(
        self,
        binding: TeammateBinding,
        identity: RequestIdentity,
        turn_index: int,
        phase: str,
    ) -> bool:
        return (
            binding == self.binding
            and identity.run_id == self.binding.run.run_id
            and turn_index < binding.run.budget.max_model_calls
            and (phase != "result" or self.allow_result)
        )


    def validator(self) -> DecisionValidator:
        policy = load_operation_policy(ROOT / "configs/macp/mvp_policy_v1.json")
        refs = frozenset(
            {
                self.artifact.artifact_id,
                self.candidate_artifact_id,
                self.check_id,
                self.binding.run.root_task_id,
                self.binding.session.parent_agent_id,
                self.base.snapshot_id,
                self.source.message_id,
            }
        )
        schemas = {
            "fs.read": DemoReadArgs,
            "fs.write": DemoWriteArgs,
            "python.exec": DemoPythonArgs,
        }

        def authorize(decision: TurnDecision) -> bool:
            if decision.kind == "call_tool":
                args = decision.args.arguments
                if decision.args.tool_name == "python.exec":
                    return args.argv == (
                        "python",
                        "-m",
                        "pytest",
                        "-q",
                        "public_tests/test_calculator.py",
                    )
                return args.path == "calculator.py"
            if decision.kind in {"report_result", "submit_handoff"}:
                return self.candidate_artifact is not None and self.check is not None
            return decision.kind == "publish_artifact"

        return DecisionValidator(
            context=DecisionContext(
                policy=policy,
                run_policy_version=policy.version,
                known_profile_ids=frozenset(),
                known_reference_ids=refs,
                known_capabilities=frozenset(self.binding.grant.tool_capabilities),
                tool_argument_models=schemas,
                tool_reference_validators={name: lambda *_: True for name in schemas},
                authorize=authorize,
            ),
            visible_reference_ids=refs,
            visible_tool_names=frozenset(schemas),
            visible_capabilities=frozenset(self.binding.grant.tool_capabilities),
        )


@dataclass
class DemoCase:
    registry: TeammateRegistry
    binding: TeammateBinding
    host: ScriptedDemoHost
    worker: SingleTurnRunner
    responses: tuple[str, ...]


def make_demo_case(
    index: int = 1,
    registry: TeammateRegistry | None = None,
    *,
    thread_body: str | None = None,
) -> DemoCase:
    registry = registry or TeammateRegistry()
    binding = make_demo_binding(registry, index)
    host = ScriptedDemoHost(binding, index)
    if thread_body is not None:
        host.message = host.message.model_copy(update={"body": thread_body})
    template = ROOT / "tests/data/workspace/coder_inclusive_sum.json"
    text = template.read_text(encoding="utf-8")
    replacements = {
        "$base_snapshot_id": host.base.snapshot_id,
        "$root_task_id": binding.run.root_task_id,
        "$root_agent_id": binding.session.parent_agent_id,
        "$candidate_artifact_id": host.candidate_artifact_id,
        "$check_operation_id": host.check_id,
    }
    for key, value in replacements.items():
        text = text.replace(key, value)
    payload = json.loads(text)
    responses = tuple(json.dumps(item) for item in payload["turns"])
    projection = project_workspace_context(binding, host=host, messages=(host.source,))
    worker = registry.create_runner(binding, projection, host.validator(), responses)
    return DemoCase(registry, binding, host, worker, responses)


def request_identity(binding: TeammateBinding, turn_index: int) -> RequestIdentity:
    number = int(binding.session.session_id[-8:], 16) * 100 + turn_index + 1
    return RequestIdentity(
        run_id=binding.run.run_id,
        task_id=binding.task.task_id,
        attempt_id=binding.attempt.attempt_id,
        session_id=binding.session.session_id,
        agent_id=binding.session.agent_id,
        request_id=demo_id("request", number),
        generation=binding.task.current_generation,
        budget_reservation_id=demo_id("reservation", number),
    )
