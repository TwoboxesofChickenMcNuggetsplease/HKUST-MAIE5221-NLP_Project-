"""Independent, fixed root verification of an already committed fixture candidate.

This owner-thread adapter calls only public v1 storage APIs. It records a new
root command/job before sandbox I/O, uses the root grant and execution fence,
and never reuses a Coder check or D's score as a root result. A crash, unknown
cleanup, lost claim, or unavailable authority cannot authorize a retry.

Only the trusted local-Docker wrapper is accepted by the production constructor.
The private test constructor labels every synthetic observation and cannot make
a Run succeed. Neither mode accepts a human delivery or establishes the broader
sandbox isolation suite. No model calls, budget resets, or host checks occur.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

from pydantic import model_validator

from macp.contracts.decisions import (
    CallToolDecision,
    DecisionContext,
    OperationPolicy,
    PublishArtifactDecision,
    ReportResultArgs,
    ReportResultDecision,
    SubmitHandoffDecision,
    load_operation_policy,
)
from macp.contracts.domain import (
    Artifact,
    ArtifactRef,
    AttemptId,
    ContractModel,
    EvidenceRef,
    HandoffId,
    JobId,
    NonNegativeInt,
    OperationId,
    RunId,
    SnapshotRef,
    TaskId,
    derive_operation_id,
)
from macp.contracts.handoff import OperationObservation
from macp.contracts.messages import Message
from macp.contracts.ports import (
    DomainEvent,
    ExecutionRequest,
    OperationIdentity,
    OperationReceipt,
    OutboxItem,
)
from macp.runtime.coder_proposals import read_handoff, read_patch
from macp.runtime.engine import stable_id
from macp.runtime.evidence import CheckOrigin, CodingStageRecord, EvidenceBlocked
from macp.runtime.fixture_catalog import fixture_spec, scripted_fixture
from macp.runtime.fixture_port import (
    FIXTURE_MAX_CODE_BYTES,
    FIXTURE_MAX_WORKSPACE_BYTES,
)
from macp.runtime.fixture_vault import FixtureVault, VaultScope
from macp.runtime.host_wait import external_call
from macp.runtime.pilot_fixture_patch import patch_bytes
from macp.runtime.pilot_fixture_port import (
    fixture_argument_models,
    fixture_request_allowed,
)
from macp.runtime.pilot_fixture_vault import FixtureVault as PilotVault
from macp.runtime.publication import ExportEvidence
from macp.sandbox.docker import SandboxRequest, SandboxRunResult
from macp.sandbox.policy import SandboxLimits
from macp.storage.sqlite_store import canonical_arguments_hash

if TYPE_CHECKING:
    from macp.contracts.ports import IntakeReceipt
    from macp.runtime.engine import RuntimeAdmission, RuntimeController


class FixtureFinalBlocked(RuntimeError):
    """A missing or changed prerequisite denies execution or final publication."""


@dataclass(frozen=True)
class _Publication:
    """Private lineage rechecked at each transaction; never exposed in shared messages."""

    source: Artifact
    patch: Artifact
    proposal: PublishArtifactDecision
    submission: SubmitHandoffDecision


@dataclass(frozen=True)
class _RootStop:
    """A live, fail-closed signal over the candidate scope, not the owner DB."""

    vault: FixtureVault
    candidate_scope: VaultScope
    deadline: datetime

    def is_cancelled(self) -> bool:
        if datetime.now(UTC) >= self.deadline:
            return True
        try:
            return self.vault.scope_revoked(self.candidate_scope)
        except Exception:  # noqa: BLE001 - unobservable authority cannot keep a job running.
            return True


def _report_summary(fixture_id: str) -> str:
    # v1 exposes the terminal operation's canonical argument hash, not a turn
    # reader. Reconstruct this fixed report from B's pinned fixture and the
    # independently resolved references. Never read the candidate's code here.
    return scripted_fixture(fixture_id).turns[5]["args"]["summary"]


class RootFinalRecord(ContractModel):
    """Host-private, immutable evidence; human readers require current ACL checks."""

    schema_version: Literal["root-final/1"] = "root-final/1"
    operation_id: OperationId
    job_id: JobId
    run_id: RunId
    task_id: TaskId
    attempt_id: AttemptId
    generation: NonNegativeInt
    source_report_operation_id: OperationId
    handoff_id: HandoffId
    candidate_snapshot: SnapshotRef
    artifact_refs: tuple[ArtifactRef, ...]
    source_claim_revision: NonNegativeInt
    source_input_revision: NonNegativeInt
    verdict: Literal["passed", "failed", "inconclusive"]
    reason_code: Literal[
        "root_check_passed", "root_check_failed", "root_check_incomplete",
        "synthetic_root_observation",
    ]
    check_origin: CheckOrigin
    observation: OperationObservation
    termination_confirmed: Literal[True] = True
    root_final_validation: Literal["accepted", "rejected", "inconclusive", "not_accepted"]
    delivery_accepted: Literal[False] = False
    isolation_acceptance: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def consistent_result(self) -> RootFinalRecord:
        observed = self.observation
        if observed.operation_id != self.operation_id or len(self.artifact_refs) != 1:
            raise ValueError("Root evidence requires its own operation and one candidate.")
        checked = (
            observed.exit_code in {0, 1} and observed.timed_out is False
            and observed.error_code is None and not observed.artifact_ids
            and observed.ok is (observed.exit_code == 0)
        )
        verdict = (
            "passed" if observed.exit_code == 0 else "failed"
        ) if checked else "inconclusive"
        if self.verdict != verdict:
            raise ValueError("The root verdict must derive from its own captured check.")
        if self.check_origin.backend == "test_double":
            expected = ("not_accepted", "synthetic_root_observation")
        else:
            expected = {
                "passed": ("accepted", "root_check_passed"),
                "failed": ("rejected", "root_check_failed"),
                "inconclusive": ("inconclusive", "root_check_incomplete"),
            }[verdict]
        if (self.root_final_validation, self.reason_code) != expected:
            raise ValueError("Synthetic or incomplete observations cannot accept a Run.")
        return self


class FixtureFinalVerifier:
    """One explicit owner invocation; read/reconcile paths must only use records.

    authorize(graph, stage) is a cheap, read-only host callback for the current
    workspace claim/input revision and workspace ACL. The adapter independently
    checks the root's live grant, fence, lease, artifact ACL and committed bytes.
    Unknown submissions remain durable and are never automatically resubmitted.
    """

    def __init__(self, controller: RuntimeController, vault: FixtureVault, sandbox, *, check_origin: CheckOrigin):
        from macp.runtime.local_fixture_docker import LocalFixtureDocker
        from macp.runtime.pilot_fixture_docker import LocalFixtureDocker as PilotDocker

        check_origin = CheckOrigin.model_validate(check_origin)
        if (
            type(sandbox) not in {LocalFixtureDocker, PilotDocker}
            or check_origin.backend != "docker"
            or sandbox.image != check_origin.image_id
        ):
            raise ValueError("Root verification requires the pinned local-Docker adapter.")
        self.controller, self.vault, self.sandbox = controller, vault, sandbox
        self.check_origin = check_origin
        self.spec = getattr(vault, "spec", fixture_spec())
        self._report_summary = _report_summary(self.spec.fixture_id)
        self._tool_fingerprint = None if controller.tools is None else controller.tools.fingerprint()

    @classmethod
    def _for_test(cls, controller, vault, sandbox, *, check_origin: CheckOrigin):
        """Trusted dependency injection only; never exposed as a user mode."""
        origin = CheckOrigin.model_validate(check_origin)
        if origin.backend != "test_double":
            raise ValueError("The private test constructor must label synthetic evidence.")
        value = object.__new__(cls)
        value.controller, value.vault, value.sandbox = controller, vault, sandbox
        value.check_origin = origin
        value.spec = getattr(vault, "spec", fixture_spec())
        value._report_summary = _report_summary(value.spec.fixture_id)
        value._tool_fingerprint = None if controller.tools is None else controller.tools.fingerprint()
        return value

    @staticmethod
    def _allowed(callback: Callable, *args) -> bool:
        try:
            return callback(*args) is True
        except Exception:  # noqa: BLE001 - missing host authority fails closed.
            return False

    def _stage(self, receipt):
        graph = self.controller.load(receipt)
        stages = self.controller.committed_stage_records(receipt)
        if (
            len(stages) != 1 or stages[0].fixture_id != self.spec.fixture_id
            or stages[0].verdict != "accepted" or len(stages[0].artifact_refs) != 1
            or stages[0].check_origin != self.check_origin
            or graph.task.state != "succeeded" or graph.attempt.state != "ended"
            or graph.attempt.exit_reason != "completed" or graph.attempt.active_job_ids
        ):
            raise FixtureFinalBlocked("root_candidate_not_committed")
        return graph, stages[0]

    @staticmethod
    def _check_artifact_acl(graph, artifact, *, patch=False):
        rights = {entry.principal_id: frozenset(entry.rights) for entry in artifact.acl}
        if (
            graph.root_grant.subject_id != graph.root_session.agent_id
            or rights != {
                graph.grant.subject_id: frozenset(("read", "share")),
                graph.root_session.agent_id: frozenset(("read",)),
                graph.run.owner_id: frozenset(("read",)),
                **({graph.reviewer_agent_id: frozenset(("read",))}
                   if patch and graph.reviewer_agent_id is not None else {}),
            }
        ):
            raise FixtureFinalBlocked("root_candidate_artifact_acl_denied")

    def _artifact(self, tx, graph, stage):
        """Join the publish, submit and report receipts with both artifact identities."""
        handoff = tx.get_handoff(stage.handoff_id)
        reference = stage.artifact_refs[0]
        patch = tx.get_artifact(reference.artifact_id)
        attempt_id = graph.attempt.attempt_id
        publish_id = derive_operation_id(attempt_id, 3, 0)
        if (
            handoff is None or handoff.changed_files != (self.spec.source_path,)
            or handoff.artifact_refs != stage.artifact_refs or handoff.unresolved_issues
            or patch is None or patch.artifact_id != stable_id("artifact", publish_id + ":patch")
            or patch.content_hash != reference.content_hash
            or EvidenceRef(kind="operation", ref_id=publish_id) not in patch.provenance
        ):
            raise FixtureFinalBlocked("root_candidate_artifact_mismatch")
        self._check_artifact_acl(graph, patch, patch=True)
        source_ids = [link.ref_id for link in patch.evidence_links if link.kind == "artifact"]
        if len(source_ids) != 1 or source_ids[0] == patch.artifact_id:
            raise FixtureFinalBlocked("root_candidate_source_link_mismatch")
        source = tx.get_artifact(source_ids[0])
        if source is None or source.artifact_id != source_ids[0]:
            raise FixtureFinalBlocked("root_candidate_source_link_mismatch")
        self._check_artifact_acl(graph, source)
        for artifact in (source, patch):
            if (
                artifact.run_id, artifact.project_id, artifact.creation_attempt_id,
                artifact.generation, artifact.base_revision, artifact.owner_id, artifact.media_type,
            ) != (
                graph.run.run_id, graph.run.project_id, attempt_id,
                graph.attempt.generation, handoff.base_snapshot, graph.run.owner_id, "text/plain",
            ):
                raise FixtureFinalBlocked("root_candidate_artifact_mismatch")
        store = self.controller.store
        published = read_patch(store, graph, tx=tx)
        if published is None or published[0] != patch:
            raise FixtureFinalBlocked("root_candidate_patch_proposal_unavailable")
        proposal = published[1]
        if (
            proposal.args.artifact_kind != "patch" or proposal.args.text is None
            or proposal.args.relative_path is not None or proposal.args.requested_acl
            or proposal.args.base_revision != handoff.base_snapshot.snapshot_id
            or hashlib.sha256(proposal.args.text.encode("utf-8")).hexdigest() != patch.content_hash
        ):
            raise FixtureFinalBlocked("root_candidate_patch_proposal_mismatch")
        submission = read_handoff(store, graph, tx=tx)
        ids = (patch.artifact_id,)
        checks = (derive_operation_id(attempt_id, 2, 0),)
        if (
            submission is None or (submission.args.target_task_id, submission.args.target_agent_id) != graph.handoff_target
            or submission.args.artifact_ids != ids or submission.args.check_operation_ids != checks
            or submission.args.summary != handoff.summary
            or submission.args.proposed_next_action != handoff.proposed_next_action
            or submission.args.unresolved_issues != handoff.unresolved_issues
            or stage.required_check_ids != checks
            or tuple(check.operation_id for check in handoff.checks) != checks
        ):
            raise FixtureFinalBlocked("root_candidate_handoff_mismatch")
        submitted = tx.get_operation(derive_operation_id(attempt_id, 4, 0))
        if (
            submitted is None or submitted.state != "completed" or submitted.job_id is not None
            or submitted.fence != self.controller.fence(graph.attempt)
            or submitted.identity.arguments_hash != canonical_arguments_hash(submission)
            or submitted.result is None or not submitted.result.ok
        ):
            raise FixtureFinalBlocked("root_candidate_handoff_mismatch")
        report_id = derive_operation_id(attempt_id, 5, 0)
        report = tx.get_operation(report_id)
        expected = ReportResultDecision(kind="report_result", args=ReportResultArgs(
            artifact_ids=ids, check_operation_ids=checks, summary=self._report_summary,
            remaining_issues=(), claimed_outcome="completed",
        ))
        if (
            stage.report_operation_id != report_id or graph.attempt.last_durable_turn != 5
            or report is None or report.state != "completed" or report.job_id is not None
            or report.fence != self.controller.fence(graph.attempt)
            or report.identity.arguments_hash != canonical_arguments_hash(expected)
            or report.result is None or not report.result.ok
        ):
            raise FixtureFinalBlocked("root_candidate_report_mismatch")
        return _Publication(source, patch, proposal, submission)

    def _candidate(self, graph, stage, publication):
        exports = [
            value for value in self.controller.committed_exports(graph.intake)
            if value.output_snapshot == stage.candidate_snapshot
            and value.input_snapshot == publication.source.base_revision
            and len(value.artifacts) == 1 and value.artifacts[0].artifact == publication.source
            and value.identity.operation_id == derive_operation_id(graph.attempt.attempt_id, 1, 0)
            and value.source_claim_revision == stage.source_claim_revision
            and value.source_input_revision == stage.source_input_revision
        ]
        if len(exports) != 1:
            raise FixtureFinalBlocked("root_candidate_export_unavailable")
        export = exports[0]
        executions = [
            item for item in self.controller.store.list_outbox(graph.run.run_id)
            if item.kind == "execute" and item.operation_id == export.identity.operation_id
        ]
        if (
            len(executions) != 1 or executions[0].state != "delivered"
            or executions[0].payload.tool_name != "fs.write"
            or type(executions[0].payload.arguments) is not fixture_argument_models(self.spec.fixture_id)["fs.write"]
        ):
            raise FixtureFinalBlocked("root_candidate_write_origin_unavailable")
        resource = executions[0].payload.arguments.resource_id
        scope = self._active_scope(graph)
        sealed = self.vault.get_export(scope, export.job_id)
        if sealed is None or any(
            getattr(sealed, name) != getattr(export, name)
            for name in ExportEvidence.model_fields if name != "schema_version"
        ):
            raise FixtureFinalBlocked("root_candidate_vault_export_mismatch")
        base = self.vault.read_snapshot(scope, export.input_snapshot)
        files = self.vault.read_snapshot(scope, stage.candidate_snapshot)
        spec = self.spec
        source, test = spec.source_path, spec.public_test
        reviewed = None
        if graph.round_index == 1 and isinstance(self.vault, PilotVault):
            reviewed = self.vault.reviewed_base_sha256(scope, export.input_snapshot)
        if (
            set(files) != {source, test} or set(base) != set(files)
            or any(type(value) is not bytes for mapping in (files, base) for value in mapping.values())
            or len(files[source]) != export.artifacts[0].size_bytes
            or len(files[source]) > FIXTURE_MAX_CODE_BYTES
            or sum(map(len, files.values())) != export.workspace_bytes
            or export.workspace_bytes > FIXTURE_MAX_WORKSPACE_BYTES
            or files[source] != executions[0].payload.arguments.text.encode("utf-8")
            or hashlib.sha256(files[source]).hexdigest() != publication.source.content_hash
            or hashlib.sha256(base[source]).hexdigest() != (reviewed or spec.initial_sha256)
            or files[source] == base[source]
            or hashlib.sha256(files[test]).hexdigest() != spec.test_sha256
            or base[test] != files[test]
        ):
            raise FixtureFinalBlocked("root_candidate_bytes_denied")
        diff = (
            patch_bytes(base, files)
            if spec.fixture_id == "inclusive-sum" and reviewed is None
            else patch_bytes(base, files, fixture_id=spec.fixture_id, reviewed_base_sha256=reviewed)
        )
        if (
            diff != publication.proposal.args.text.encode("utf-8")
            or hashlib.sha256(diff).hexdigest() != publication.patch.content_hash
        ):
            raise FixtureFinalBlocked("root_candidate_patch_bytes_denied")
        return resource, MappingProxyType(dict(files))

    def _active_scope(self, graph):
        scope = VaultScope(
            run_id=graph.run.run_id, task_id=graph.task.task_id,
            attempt_id=graph.attempt.attempt_id, generation=graph.attempt.generation,
        )
        if self.vault.scope_revoked(scope):
            raise FixtureFinalBlocked("root_candidate_vault_scope_revoked")
        return scope

    def _current(self, tx, graph, stage, request, authorize, publication, *, job_id=None):
        now = datetime.now(UTC)
        expected_jobs = () if job_id is None else (job_id,)
        if (
            tx.get_run(graph.run.run_id) != graph.run
            or tx.get_task(graph.root_task.task_id) != graph.root_task
            or tx.get_task(graph.task.task_id) != graph.task
            or tx.get_attempt(graph.root_attempt.attempt_id) != graph.root_attempt
            or tx.get_attempt(graph.attempt.attempt_id) != graph.attempt
            or tx.get_session(graph.root_session.session_id) != graph.root_session
            or tx.get_grant(graph.root_grant.grant_id) != graph.root_grant
            or graph.run.state != "active" or graph.run.wall_deadline_at <= now
            or graph.task.state != "succeeded" or graph.attempt.state != "ended"
            or graph.attempt.active_job_ids
            or graph.root_task.state != ("queued" if job_id is None else "running")
            or graph.root_session.state != ("idle" if job_id is None else "active")
            or graph.root_attempt.state != "running"
            or graph.root_attempt.lease_owner != self.controller.execution_host(graph.run.run_id)
            or graph.root_attempt.lease_expires_at <= now
            or graph.root_attempt.active_job_ids != expected_jobs
            or graph.root_task.current_generation != graph.root_attempt.generation
            or graph.root_grant.policy_version != graph.run.policy_version
            or request.fence != self.controller.fence(graph.root_attempt)
            or request.run_id != graph.run.run_id
            or request.session_id != graph.root_session.session_id
            or request.grant_id != graph.root_grant.grant_id
            or request.snapshot != stage.candidate_snapshot
            or request.identity.operation_id in stage.required_check_ids
            or request.deadline_at > graph.run.wall_deadline_at
            or request.deadline_at > graph.root_attempt.lease_expires_at
            or not fixture_request_allowed(request, graph.root_grant, fixture_id=self.spec.fixture_id)
            or self.controller.tools is None
            or self.controller.tools.fingerprint() != self._tool_fingerprint
            or not self.controller.tools.permits(request, graph.root_grant)
            or not self._allowed(authorize, graph, stage)
            or (self.check_origin.backend == "docker"
                and self.sandbox.image != self.check_origin.image_id)
        ):
            raise FixtureFinalBlocked("root_final_authority_denied")
        if self._artifact(tx, graph, stage) != publication:
            raise FixtureFinalBlocked("root_candidate_publication_changed")
        for item in self.controller.store.list_outbox(graph.run.run_id):
            if item.kind != "execute" or item.operation_id == request.identity.operation_id:
                continue
            operation = tx.get_operation(item.operation_id)
            if operation is None or operation.state not in {"completed", "failed", "cancelled"}:
                raise FixtureFinalBlocked("root_final_prior_execution_unresolved")

    def _request(self, graph, stage, resource):
        config = self.controller.tools
        spec = self.spec
        check_args = fixture_argument_models(spec.fixture_id)["python.exec"]
        if config is None or config.argument_models.get("python.exec") is not check_args:
            raise FixtureFinalBlocked("root_final_registered_tool_unavailable")
        arguments = check_args(resource_id=resource, argv=spec.check_argv, timeout_seconds=30)
        identity = OperationIdentity(
            operation_id=derive_operation_id(graph.root_attempt.attempt_id, 0, 0),
            attempt_id=graph.root_attempt.attempt_id, turn_index=0, command_index=0,
            arguments_hash=canonical_arguments_hash({
                "tool_name": "python.exec", "arguments": arguments.model_dump(mode="json"),
            }),
        )
        return ExecutionRequest(
            identity=identity, fence=self.controller.fence(graph.root_attempt),
            run_id=graph.run.run_id, session_id=graph.root_session.session_id,
            grant_id=graph.root_grant.grant_id, tool_name="python.exec", arguments=arguments,
            snapshot=stage.candidate_snapshot,
            deadline_at=min(graph.run.wall_deadline_at, graph.root_grant.expires_at,
                            graph.root_attempt.lease_expires_at),
            timeout_seconds=min(30, config.timeout_seconds), max_output_bytes=min(4000, config.max_output_bytes),
            max_workspace_bytes=min(FIXTURE_MAX_WORKSPACE_BYTES, config.max_workspace_bytes),
        )

    @staticmethod
    def _policy(graph):
        policy = load_operation_policy(
            Path(__file__).resolve().parents[3] / "configs/macp/mvp_policy_v1.json"
        )
        if (
            policy.version != "mvp_policy_v1" or policy.version != graph.run.policy_version
            or "call_tool" not in policy.enabled_operations
        ):
            raise FixtureFinalBlocked("root_final_run_policy_denied")
        return policy

    def _begin(self, graph, stage, request, authorize, policy, publication):
        root = graph.root_task.model_copy(update={"state": "running", "revision": graph.root_task.revision + 1})
        identity, fence = request.identity, request.fence
        job_id = stable_id("job", identity.operation_id + ":root-final")
        context = DecisionContext(
            policy=OperationPolicy(version=policy.version, enabled_operations=("call_tool",)),
            run_policy_version=graph.run.policy_version, known_profile_ids=frozenset(),
            known_reference_ids=frozenset(graph.root_grant.readable_resources),
            known_capabilities=frozenset({"python.exec"}),
            tool_argument_models={"python.exec": fixture_argument_models(self.spec.fixture_id)["python.exec"]},
            tool_reference_validators={"python.exec": lambda args, known: args.resource_id in known},
            authorize=None,
        )
        decision = CallToolDecision.model_validate(
            {"kind": "call_tool", "args": {"tool_name": "python.exec", "arguments": request.arguments}},
            context=context,
        )
        operation = OperationReceipt(identity=identity, fence=fence, state="uncertain", job_id=job_id, result=None)
        event = DomainEvent(
            event_id=stable_id("event", identity.operation_id + ":root-final-start"),
            run_id=graph.run.run_id, task_id=root.task_id, attempt_id=fence.attempt_id,
            generation=fence.generation, aggregate_revision=root.revision, sequence=2_000_000_000,
            event_type="root_final_started", created_at=datetime.now(UTC),
            safe_summary="Independent root check claimed; its outcome is not yet known.",
        )
        item = OutboxItem(
            dispatch_id=stable_id("dispatch", identity.operation_id + ":root-final-start"),
            event_id=event.event_id, operation_id=identity.operation_id,
            originating_attempt_id=fence.attempt_id, generation=fence.generation,
            destination_id=self.controller.execution_host(graph.run.run_id), kind="execute", payload=request,
        )
        with self.controller.store.transaction() as tx:
            self._current(tx, graph, stage, request, authorize, publication)
            if graph.root_attempt.last_durable_turn is not None or tx.get_operation(identity.operation_id) is not None:
                raise FixtureFinalBlocked("root_final_command_already_exists")
            tx.put_task(root, graph.root_task.revision, fence)
            tx.put_session(graph.root_session.model_copy(update={"state": "active"}))
            tx.record_turn(fence, 0, decision, ())
            tx.put_operation(operation)
            attempt = tx.get_attempt(fence.attempt_id)
            tx.put_attempt(attempt.model_copy(update={"active_job_ids": (job_id,)}), fence)
            tx.append_event(event)
            tx.enqueue(item)
            now = datetime.now(UTC)
            claim = tx.claim_delivery(item.dispatch_id, self.controller.execution_host(graph.run.run_id), now, now + timedelta(seconds=120))
            if claim is None:
                raise FixtureFinalBlocked("root_final_claim_unavailable")
        return operation, claim

    @staticmethod
    def _observation(operation_id, result, output_limit=4000):
        if (
            not isinstance(result, SandboxRunResult)
            or type(result.ok) is not bool or type(result.cleanup_ok) is not bool
            or type(result.cancelled) is not bool or (result.cancelled and result.ok)
            or result.cleanup_ok is not True or type(result.timed_out) is not bool
            or type(result.duration_ms) is not int or result.duration_ms < 0
            or not isinstance(result.stdout, str) or not isinstance(result.stderr, str)
            or (result.exit_code is not None and type(result.exit_code) is not int)
            or (result.error_code is not None and not isinstance(result.error_code, str))
            or result.artifacts or result.missing_artifacts
            or (result.ok and (result.exit_code != 0 or result.timed_out or result.error_code is not None))
            or (result.exit_code == 0 and result.error_code is None and not result.timed_out and not result.ok)
        ):
            return None

        def clip(text):
            raw = text.encode("utf-8", errors="replace")
            limit = max(0, (output_limit - 128) // 2)
            if len(raw) > limit:
                if limit <= 11:
                    return raw[:limit].decode("utf-8", errors="ignore")
                return raw[:limit - 11].decode("utf-8", errors="ignore") + "[truncated]"
            return raw.decode("utf-8")

        return OperationObservation(
            operation_id=operation_id, ok=result.ok, error_code=result.error_code,
            stdout=clip(result.stdout), stderr=clip(result.stderr), exit_code=result.exit_code,
            timed_out=result.timed_out, duration_ms=result.duration_ms,
            safe_summary="Independent fixed root check observation; human delivery remains unaccepted.",
        )

    def _finish(self, graph, stage, request, operation, claim, observed, authorize, publication):
        checked = observed.exit_code in {0, 1} and observed.error_code is None and observed.timed_out is False
        verdict = ("passed" if observed.exit_code == 0 else "failed") if checked else "inconclusive"
        validation, reason = (
            ("not_accepted", "synthetic_root_observation")
            if self.check_origin.backend == "test_double" else {
                "passed": ("accepted", "root_check_passed"),
                "failed": ("rejected", "root_check_failed"),
                "inconclusive": ("inconclusive", "root_check_incomplete"),
            }[verdict]
        )
        record = RootFinalRecord(
            operation_id=operation.identity.operation_id, job_id=operation.job_id,
            run_id=graph.run.run_id, task_id=graph.root_task.task_id,
            attempt_id=graph.root_attempt.attempt_id, generation=graph.root_attempt.generation,
            source_report_operation_id=stage.report_operation_id, handoff_id=stage.handoff_id,
            candidate_snapshot=stage.candidate_snapshot, artifact_refs=stage.artifact_refs,
            source_claim_revision=stage.source_claim_revision, source_input_revision=stage.source_input_revision,
            verdict=verdict, reason_code=reason, check_origin=self.check_origin,
            observation=observed, root_final_validation=validation,
        )
        terminal = validation in {"accepted", "rejected"}
        root = graph.root_task
        validating = root.model_copy(update={"state": "validating", "revision": root.revision + 1}) if terminal else None
        finished = root.model_copy(update={
            "state": ("succeeded" if validation == "accepted" else "failed") if terminal else "queued",
            "revision": root.revision + (2 if terminal else 1),
        })
        event = DomainEvent(
            event_id=stable_id("event", record.operation_id + ":root-final"),
            run_id=graph.run.run_id, task_id=root.task_id, attempt_id=record.attempt_id,
            generation=record.generation, aggregate_revision=finished.revision, sequence=2_000_000_001,
            event_type="root_final_recorded", created_at=datetime.now(UTC), safe_summary=reason,
        )
        message = Message(
            message_id=stable_id("message", record.operation_id + ":root-final"),
            run_id=graph.run.run_id, task_id=root.task_id,
            channel_id=graph.root_grant.permitted_channels[0], sender_id=self.controller.execution_host(graph.run.run_id),
            recipient_ids=(graph.root_session.agent_id,), sender_kind="system", type="system_event",
            correlation_id=None, reply_to=None, created_at=event.created_at,
            channel_sequence=2_000_000_001, body=record.model_dump_json(),
        )
        fence = request.fence
        with self.controller.store.transaction() as tx:
            self._current(tx, graph, stage, request, authorize, publication, job_id=operation.job_id)
            if tx.get_operation(record.operation_id) != operation:
                raise FixtureFinalBlocked("root_final_operation_changed")
            tx.put_operation(operation.model_copy(update={
                "state": "completed" if observed.ok else "failed", "result": observed,
            }))
            if validating is not None:
                tx.put_task(validating, root.revision, fence)
            attempt = graph.root_attempt.model_copy(update={"active_job_ids": ()})
            if terminal:
                attempt = attempt.model_copy(update={
                    "state": "ended", "exit_reason": "completed" if validation == "accepted" else "failed",
                })
            tx.put_attempt(attempt, fence)
            tx.put_task(finished, validating.revision if terminal else root.revision, fence)
            tx.put_session(graph.root_session.model_copy(update={"state": "ended" if terminal else "idle"}))
            tx.append_event(event)
            tx.put_message(message)
            tx.enqueue(OutboxItem(
                dispatch_id=stable_id("dispatch", message.message_id + graph.root_session.agent_id),
                event_id=event.event_id, operation_id=record.operation_id,
                originating_attempt_id=fence.attempt_id, generation=fence.generation,
                destination_id=graph.root_session.agent_id, kind="deliver_message", payload=message,
            ))
            if terminal:
                tx.put_run(graph.run.model_copy(update={"state": "succeeded" if validation == "accepted" else "failed"}))
            # Validate the fresh claim last, including time spent in this transaction.
            # A stale or stolen outbox claim rolls the entire conclusion back.
            tx.mark_delivered(claim, datetime.now(UTC))
        return record

    def _retire_stopped(self, graph, operation, claim) -> bool:
        """Record only cleanup of this exact root job; never publish a late check."""
        cancelled = graph.run.state == "cancelling" and graph.root_task.state == "cancelling"
        expired = graph.run.state == "active" and graph.run.wall_deadline_at <= datetime.now(UTC)
        if not (cancelled or expired):
            return False
        with self.controller.store.transaction() as tx:
            attempt = tx.get_attempt(operation.fence.attempt_id)
            if (
                tx.get_operation(operation.identity.operation_id) != operation
                or tx.get_run(graph.run.run_id) != graph.run
                or tx.get_task(graph.root_task.task_id) != graph.root_task
                or attempt != graph.root_attempt or attempt.state != "running"
                or self.controller.fence(attempt) != operation.fence
                or attempt.active_job_ids != (operation.job_id,)
                or (cancelled and graph.root_grant.revocation_state != "revoked")
            ):
                raise FixtureFinalBlocked("root_cleanup_attribution_denied")
            # v1 does not permit updating a running lease after revocation. End
            # the matching attempt and its final known job in one transaction.
            tx.put_operation(operation.model_copy(update={"state": "cancelled", "result": None}))
            tx.put_attempt(attempt.model_copy(update={
                "state": "ended", "active_job_ids": (),
                "exit_reason": "cancelled" if cancelled else "failed",
                "error_code": None if cancelled else "run_deadline_expired",
            }), operation.fence)
            tx.mark_delivered(claim, datetime.now(UTC))
        return True

    def verify(self, receipt: IntakeReceipt, *, authorize: Callable[[RuntimeAdmission, CodingStageRecord], bool]) -> RootFinalRecord | None:
        """Execute at most once on an explicit start; None means durable uncertainty.

        FixtureFinalBlocked denies a prerequisite or final commit. A terminal
        record is replayed read-only; an existing uncertain operation is never
        resubmitted, including after restart or an interrupted final commit.
        """
        try:
            return self._verify(receipt, authorize=authorize)
        except FixtureFinalBlocked:
            raise
        except Exception as exc:
            raise FixtureFinalBlocked("root_final_publication_unavailable") from exc

    def _verify(self, receipt, *, authorize):
        graph, stage = self._stage(receipt)
        if not self._allowed(authorize, graph, stage):
            raise FixtureFinalBlocked("root_final_workspace_authority_denied")
        with self.controller.store.transaction() as tx:
            publication = self._artifact(tx, graph, stage)
        previous = self.records(receipt)
        if previous:
            return previous[0]
        operation_id = derive_operation_id(graph.root_attempt.attempt_id, 0, 0)
        if self.controller.store.get_operation(operation_id) is not None:
            return None
        try:
            resource, files = self._candidate(graph, stage, publication)
        except FixtureFinalBlocked:
            raise
        except Exception as exc:
            raise FixtureFinalBlocked("root_candidate_unavailable") from exc
        request = self._request(graph, stage, resource)
        if request.max_output_bytes < 128:
            raise FixtureFinalBlocked("root_final_output_budget_too_small")
        policy = self._policy(graph)
        operation, claim = self._begin(graph, stage, request, authorize, policy, publication)
        graph = self.controller.load(receipt)
        with self.controller.store.transaction() as tx:
            self._current(tx, graph, stage, request, authorize, publication, job_id=operation.job_id)
            if tx.get_operation(operation_id) != operation:
                raise FixtureFinalBlocked("root_final_operation_changed")
        scope = self._active_scope(graph)
        remaining = (request.deadline_at - datetime.now(UTC)).total_seconds()
        if remaining <= 0:
            raise FixtureFinalBlocked("root_final_deadline_expired")
        try:
            sandbox_request = SandboxRequest(
                command=self.spec.check_argv, files=files,
                limits=SandboxLimits(
                    timeout_seconds=min(request.timeout_seconds, remaining),
                    workspace_mb=request.max_workspace_bytes // (1024 * 1024),
                    max_output_chars=min(4000, max(1, request.max_output_bytes // 8)),
                ),
                artifact_paths=(),
            )
            stop = _RootStop(self.vault, scope, request.deadline_at)
            result = external_call(lambda: self.sandbox.run(sandbox_request, cancellation=stop))
        except Exception:  # noqa: BLE001 - no observed cleanup, no retry or conclusion.
            return None
        try:
            observed = self._observation(operation_id, result, request.max_output_bytes)
        except (TypeError, ValueError):
            return None
        if observed is None:
            return None
        graph = self.controller.load(receipt)
        if self._retire_stopped(graph, operation, claim) or result.cancelled:
            return None
        if self._policy(graph) != policy:
            raise FixtureFinalBlocked("root_final_run_policy_changed")
        self._active_scope(graph)
        return self._finish(graph, stage, request, operation, claim, observed, authorize, publication)

    def records(self, receipt: IntakeReceipt) -> tuple[RootFinalRecord, ...]:
        """Read only exact-scope terminal receipts; never inspect or launch a job.

        This is a host-private API. Human-facing projections must separately
        enforce current workspace membership and each referenced artifact ACL.
        """
        graph = self.controller.load(receipt)
        stages = {value.report_operation_id: value for value in self.controller.committed_stage_records(receipt)}
        items = self.controller.store.list_outbox(receipt.run_id)
        records = {}
        for item in items:
            if item.kind != "deliver_message" or item.destination_id != graph.root_session.agent_id:
                continue
            message = item.payload
            if (
                message.message_id != stable_id("message", item.operation_id + ":root-final")
                or item.event_id != stable_id("event", item.operation_id + ":root-final")
                or item.dispatch_id != stable_id("dispatch", message.message_id + item.destination_id)
                or message.run_id != graph.run.run_id or message.task_id != graph.root_task.task_id
                or message.sender_kind != "system" or message.type != "system_event"
                or message.sender_id != graph.root_attempt.lease_owner
                or message.recipient_ids != (graph.root_session.agent_id,)
                or message.channel_id not in graph.root_grant.permitted_channels
                or message.channel_sequence != 2_000_000_001 or message.artifact_ids
                or item.originating_attempt_id != graph.root_attempt.attempt_id
                or item.generation != graph.root_attempt.generation
            ):
                continue
            try:
                record = RootFinalRecord.model_validate_json(message.body)
            except ValueError:
                continue
            stage = stages.get(record.source_report_operation_id)
            operation = self.controller.store.get_operation(item.operation_id)
            executions = [value for value in items if value.kind == "execute" and value.operation_id == item.operation_id]
            if (
                operation is None or operation.state not in {"completed", "failed"}
                or operation.result != record.observation or operation.job_id != record.job_id
                or operation.fence != self.controller.fence(graph.root_attempt)
                or record.operation_id != item.operation_id
                or (record.run_id, record.task_id, record.attempt_id, record.generation)
                != (graph.run.run_id, graph.root_task.task_id, graph.root_attempt.attempt_id, graph.root_attempt.generation)
                or stage is None or stage.handoff_id != record.handoff_id
                or len(stage.artifact_refs) != 1 or stage.verdict != "accepted"
                or stage.fixture_id != self.spec.fixture_id or stage.check_origin != record.check_origin
                or stage.candidate_snapshot != record.candidate_snapshot
                or stage.artifact_refs != record.artifact_refs
                or stage.source_claim_revision != record.source_claim_revision
                or stage.source_input_revision != record.source_input_revision
                or len(executions) != 1 or executions[0].state != "delivered"
                or executions[0].payload.identity != operation.identity
                or executions[0].payload.fence != operation.fence
                or executions[0].payload.snapshot != record.candidate_snapshot
                or executions[0].payload.session_id != graph.root_session.session_id
                or executions[0].payload.grant_id != graph.root_grant.grant_id
                or executions[0].payload.tool_name != "python.exec"
                or type(executions[0].payload.arguments) is not fixture_argument_models(self.spec.fixture_id)["python.exec"]
                or operation.identity.operation_id in stage.required_check_ids
            ):
                continue
            try:
                with self.controller.store.transaction() as tx:
                    self._artifact(tx, graph, stage)
            except (FixtureFinalBlocked, EvidenceBlocked, ValueError):
                continue
            records[record.operation_id] = record
        return tuple(records.values())
