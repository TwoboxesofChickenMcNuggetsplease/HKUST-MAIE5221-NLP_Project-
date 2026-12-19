"""Replay Member B's Coder transcript with in-memory, explicitly fake host data.

No tool, subprocess, container, database, scheduler or live provider is used.
The small schemas below are demo fixtures to replace with C's registered models
at integration. They are not a production tool broker or isolation boundary.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated
from uuid import UUID

from pydantic import Field

from macp.adapters.provider_usage import RequestIdentity, TurnFailure
from macp.agents.decisions import DecisionValidator
from macp.agents.handoff import PublicationEvidence, ResultProposal, assemble_handoff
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

DEMO_CASES = (
    "valid",
    "invalid_decision",
    "provider_error",
    "denied_context",
    "stale_result",
    "missing_evidence",
    "failing_check",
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

    def publication_evidence(
        self, binding: TeammateBinding
    ) -> PublicationEvidence | None:
        if binding != self.binding or self.ended_attempt is None:
            return None
        return PublicationEvidence(
            handoff_id=demo_id("handoff", 1),
            base_snapshot=self.base,
            candidate_snapshot=self.candidate,
            changed_files=("calculator.py",),
            required_check_ids=(self.check_id,),
            ended_attempt=self.ended_attempt,
        )

    def authorize_handoff(
        self,
        binding: TeammateBinding,
        proposal: ResultProposal,
        evidence: PublicationEvidence,
    ) -> bool:
        return (
            binding == self.binding
            and self.allow_result
            and evidence.candidate_snapshot == self.candidate
            and hashlib.sha256(self.files["calculator.py"].encode()).hexdigest()
            == self.candidate.content_hash
        )

    def resolve_candidate(
        self, binding: TeammateBinding, artifact_id: str
    ) -> ArtifactRef | None:
        return (
            self.candidate_artifact
            if binding == self.binding and artifact_id == self.candidate_artifact_id
            else None
        )

    def resolve_check(
        self, binding: TeammateBinding, operation_id: str
    ) -> CheckEvidence | None:
        return (
            self.check
            if binding == self.binding and operation_id == self.check_id
            else None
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

    def consume_fake(
        self, decision: TurnDecision, turn_index: int, *, failing_check: bool = False
    ) -> None:
        """Simulate observations only; never execute requested argv or paths."""
        if decision.kind == "call_tool":
            self.fake_tool_dispatch_count += 1
            name, args = decision.args.tool_name, decision.args.arguments
            if name == "fs.write":
                self.files[args.path] = args.text
            operation_id = derive_operation_id(
                self.binding.attempt.attempt_id, turn_index, 0
            )
            observed = OperationObservation(
                operation_id=operation_id,
                ok=True,
                error_code=None,
                stdout=self.files["calculator.py"] if name == "fs.read" else "",
                stderr="",
                exit_code=0,
                timed_out=False,
                duration_ms=0,
                safe_summary=f"Scripted fake observation for {name}; no execution occurred.",
            )
            if name == "python.exec":
                self.check = CheckEvidence(
                    **observed.model_dump(),
                    checked_snapshot=self.candidate,
                )
                if failing_check:
                    self.check = self.check.model_copy(
                        update={"ok": False, "exit_code": 1}
                    )
                observed = self.check
            self.observations[operation_id] = observed
        elif decision.kind == "publish_artifact":
            self.candidate_artifact = ArtifactRef(
                artifact_id=self.candidate_artifact_id,
                content_hash=hashlib.sha256(decision.args.text.encode()).hexdigest(),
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


async def replay_demo(case: DemoCase, scenario: str = "valid") -> dict:
    if scenario not in DEMO_CASES:
        raise ValueError("Unknown scripted demo case.")
    host, binding, worker = case.host, case.binding, case.worker
    scripted_responses = case.responses
    if scenario in {"invalid_decision", "provider_error"}:
        from macp.adapters.fake import FakeProvider

        projection = project_workspace_context(
            binding, host=host, messages=(host.source,)
        )
        response = '{"kind":"report_result","args":{},"grant_id":"forged"}'
        scripted_responses = (
            response
            if scenario == "invalid_decision"
            else "[Scripted provider error; details withheld.]",
        )
        worker = SingleTurnRunner(
            binding,
            projection,
            FakeProvider(
                [
                    response
                    if scenario == "invalid_decision"
                    else RuntimeError("private-provider-detail")
                ]
            ),
            host.validator(),
        )
    host.allow_context = scenario != "denied_context"
    host.allow_result = scenario != "stale_result"
    failure, handoff = None, None
    for index in range(len(case.responses)):
        try:
            projection = project_workspace_context(
                binding,
                host=host,
                messages=(host.source,),
                observation_ids=tuple(host.observations),
            )
            outcome = await worker.run_turn(
                projection,
                request_identity(binding, index),
                turn_index=index,
                authorize=host.authorize_turn,
            )
            if outcome.error_code:
                failure = outcome.error_code
                break
            if outcome.decision is None:
                failure = "worker_no_decision"
                break
            host.consume_fake(
                outcome.decision, index, failing_check=scenario == "failing_check"
            )
        except TurnFailure as exc:
            failure = exc.code
            break
    if failure is None:
        host.ended_attempt = binding.attempt.model_copy(
            update={"state": "ended", "exit_reason": "completed"}
        )
        if scenario == "missing_evidence":
            host.check = None
        try:
            handoff = assemble_handoff(binding, worker.turns[-1].decision, host=host)
        except TurnFailure as exc:
            failure = exc.code
    return {
        "scenario": scenario,
        "status": "rejected" if failure else "assembled",
        "error_code": failure,
        "evidence_source": "scripted_fake_tools",
        "transcript_version": "coder-transcript/1",
        "transcript_sha256": hashlib.sha256(
            (ROOT / "tests/data/workspace/coder_inclusive_sum.json").read_bytes(),
        ).hexdigest(),
        "workspace_assignment": binding.source.model_dump(mode="json"),
        "runtime_session": binding.session.model_dump(mode="json"),
        "fixture_manifest_sha256": host.fixture_hash,
        "provider_request_count": worker.provider.request_count,
        "fake_tool_dispatch_count": host.fake_tool_dispatch_count,
        "real_tool_dispatch_count": 0,
        "sandbox_verification": "not_run",
        "task_acceptance": "not_evaluated",
        "live_provider_verification": "not_run",
        "request_records": [
            record.model_dump(mode="json") for record in worker.request_records
        ],
        "turns": [
            {
                "turn_index": turn.turn_index,
                "error_code": turn.error_code,
                "decision": turn.decision.model_dump(mode="json")
                if turn.decision
                else None,
                "input_revision": turn.projection.binding.source.input_revision,
                "context_version": turn.projection.context_version,
                "message_provenance": [
                    ref.model_dump(mode="json") for ref in turn.projection.messages
                ],
            }
            for turn in worker.turns
        ],
        "handoff": handoff.model_dump(mode="json") if handoff else None,
        "raw_evidence": {
            "provider_requests": worker.provider.requests,
            "scripted_responses": scripted_responses,
            "full_thread_messages": [host.message.model_dump(mode="json")],
            "full_tool_observations": [
                item.model_dump(mode="json") for item in host.observations.values()
            ],
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=DEMO_CASES, default="valid")
    parser.add_argument(
        "--output",
        type=Path,
        help="Write full synthetic evidence outside version control.",
    )
    args = parser.parse_args()
    report = asyncio.run(replay_demo(make_demo_case(), args.case))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    summary = {
        key: value
        for key, value in report.items()
        if key not in {"raw_evidence", "turns"}
    }
    print(json.dumps(summary, indent=2))
    return 2 if report["error_code"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
