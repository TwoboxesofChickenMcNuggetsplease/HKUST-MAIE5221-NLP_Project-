"""Public-port execution dispatch; this module provides no tool implementation.

An injected ExecutorPort must provide isolation, bounded termination and durable
operation-ID deduplication. A test broker is not a Docker executor. No uncertain
submission is retried automatically, and no model claim becomes an observation.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import TYPE_CHECKING

from macp.contracts.decisions import CallToolDecision
from macp.contracts.domain import AgentId, Grant, ModelProposal, RunId, SnapshotRef
from macp.contracts.handoff import OperationObservation
from macp.contracts.ports import (
    DeliveryClaim,
    ExecutionFence,
    ExecutionRequest,
    ExecutorPort,
    IntakeReceipt,
    JobObservation,
    OperationIdentity,
    OperationReceipt,
    OutboxItem,
)
from macp.runtime.evidence import EvidenceVerifier
from macp.runtime.host_wait import wait_external
from macp.runtime.publication import ExportVerifier
from macp.workspace.teammates import TeammateBinding

if TYPE_CHECKING:
    from macp.runtime.engine import RuntimeAdmission, RuntimeController


class ToolDispatchBlocked(RuntimeError):
    """An execution prerequisite was unavailable; no host fallback is allowed."""


@dataclass(frozen=True)
class ToolRuntimeConfig:
    """Host-owned registered schemas, explicit ACL checks and execution port.

    config_version identifies the complete trusted callback/executor policy,
    including snapshot selection and resource/reference ACL semantics. Change
    it whenever those semantics change. Schema, capabilities and bounds are
    separately fingerprinted into intake; callbacks never come from model text.
    """

    argument_models: Mapping[str, type[ModelProposal]]
    reference_validators: Mapping[str, Callable[[ModelProposal, frozenset[str]], bool]]
    executor: ExecutorPort | None
    snapshot_for: Callable[[TeammateBinding], SnapshotRef | None]
    authorize_request: Callable[[ExecutionRequest, Grant], bool]
    config_version: str
    timeout_seconds: int = 30
    max_output_bytes: int = 4000
    max_workspace_bytes: int = 16 * 1024 * 1024
    prepare_execution: Callable[[TeammateBinding, ExecutionRequest, AgentId], None] | None = None
    revoke_execution_scope: Callable[[RunId, ExecutionFence], None] | None = None

    def __post_init__(self) -> None:
        models = dict(self.argument_models)
        validators = dict(self.reference_validators)
        if set(models) != set(validators) or not all(
            callable(validator) for validator in validators.values()
        ):
            raise ValueError(
                "Each registered tool needs an explicit reference validator."
            )
        for schema in models.values():
            if (
                not isinstance(schema, type)
                or not issubclass(schema, ModelProposal)
                or schema is ModelProposal
                or schema.model_config.get("strict") is not True
                or schema.model_config.get("extra") != "forbid"
                or schema.model_config.get("frozen") is not True
                or schema.model_config.get("revalidate_instances") != "always"
            ):
                raise ValueError(
                    "Tool argument models must be strict, frozen and closed."
                )
        if not set(models).issubset({"fs.read", "fs.write", "python.exec"}):
            raise ValueError("The Coder profile does not admit this capability.")
        if (
            not self.config_version
            or not callable(self.snapshot_for)
            or not callable(self.authorize_request)
            or (self.prepare_execution is not None and not callable(self.prepare_execution))
            or (self.revoke_execution_scope is not None and not callable(self.revoke_execution_scope))
        ):
            raise ValueError(
                "Tool policy needs a version and explicit snapshot/ACL checks."
            )
        for value, maximum in (
            (self.timeout_seconds, 300),
            (self.max_output_bytes, 64 * 1024),
            (self.max_workspace_bytes, 1024 * 1024 * 1024),
        ):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError("Tool execution bounds are invalid.")
        object.__setattr__(self, "argument_models", MappingProxyType(models))
        object.__setattr__(self, "reference_validators", MappingProxyType(validators))

    @property
    def capabilities(self) -> tuple[str, ...]:
        return tuple(sorted(self.argument_models))

    def fingerprint(self) -> dict[str, object]:
        return {
            "version": self.config_version,
            **({"prepare_execution": "owner-before-submit/1"} if self.prepare_execution is not None else {}),
            **({"revoke_execution_scope": "owner-durable-stop/1"} if self.revoke_execution_scope is not None else {}),
            "executor_configured": self.executor is not None,
            "schemas": {
                name: schema.model_json_schema()
                for name, schema in sorted(self.argument_models.items())
            },
            "capabilities": self.capabilities,
            "timeout_seconds": self.timeout_seconds,
            "max_output_bytes": self.max_output_bytes,
            "max_workspace_bytes": self.max_workspace_bytes,
        }

    def request(
        self,
        binding: TeammateBinding,
        decision: CallToolDecision,
        identity: OperationIdentity,
    ) -> ExecutionRequest:
        from macp.runtime.engine import RuntimeController

        if self.executor is None:
            raise ToolDispatchBlocked("isolated_executor_unavailable")
        snapshot = self.snapshot_for(binding)
        if snapshot is None:
            raise ToolDispatchBlocked("authorized_snapshot_unavailable")
        request = ExecutionRequest(
            identity=identity,
            fence=RuntimeController.fence(binding.attempt),
            run_id=binding.run.run_id,
            session_id=binding.session.session_id,
            grant_id=binding.grant.grant_id,
            tool_name=decision.args.tool_name,
            arguments=decision.args.arguments,
            snapshot=SnapshotRef.model_validate(snapshot),
            deadline_at=min(binding.run.wall_deadline_at, binding.grant.expires_at),
            timeout_seconds=self.timeout_seconds,
            max_output_bytes=self.max_output_bytes,
            max_workspace_bytes=self.max_workspace_bytes,
        )
        if not self.permits(request, binding.grant):
            raise ToolDispatchBlocked("tool_scope_or_snapshot_denied")
        return request

    def permits(self, request: ExecutionRequest, grant: Grant) -> bool:
        """Repeat closed-schema/reference/ACL admission against the current grant."""
        try:
            schema = self.argument_models.get(request.tool_name)
            if (
                schema is None
                or type(request.arguments) is not schema
                or request.tool_name not in grant.tool_capabilities
                or request.grant_id != grant.grant_id
                or request.run_id != grant.run_id
                or request.timeout_seconds > self.timeout_seconds
                or request.max_output_bytes > self.max_output_bytes
                or request.max_workspace_bytes > self.max_workspace_bytes
                or request.deadline_at > grant.expires_at
            ):
                return False
            schema.model_validate(request.arguments, strict=True)
            references = frozenset(
                (
                    *grant.readable_resources,
                    *grant.writable_resources,
                    *grant.permitted_channels,
                    grant.subject_id,
                )
            )
            return (
                self.reference_validators[request.tool_name](
                    request.arguments, references
                )
                is True
                and self.authorize_request(request, grant) is True
            )
        except Exception:  # noqa: BLE001 - host reference and ACL checks fail closed.
            return False


class ToolDispatcher:
    """Dispatch committed execute intents using only public durable APIs."""

    def __init__(
        self, controller: RuntimeController, config: ToolRuntimeConfig
    ) -> None:
        self.controller, self.config = controller, config

    def _authorized(
        self,
        graph: RuntimeAdmission,
        request: ExecutionRequest,
        authorize: Callable[[], bool],
    ) -> bool:
        now = datetime.now(UTC)
        root_jobs = graph.root_attempt.active_job_ids
        if root_jobs:
            # A single worker may inspect its own already issued job, never a
            # different job or a second submit while the root owns a live slot.
            operation = self.controller.store.get_operation(request.identity.operation_id)
            if not (graph.single_root and operation and operation.fence == request.fence
                    and operation.job_id and root_jobs == (operation.job_id,)):
                return False
        return (
            authorize() is True
            and self.controller.authorized(graph.intake)
            and graph.task.state == "waiting_for_tool"
            and request.fence == self.controller.fence(graph.attempt)
            and request.run_id == graph.run.run_id
            and request.session_id == graph.session.session_id
            and graph.attempt.state == "running"
            and graph.attempt.lease_owner == self.controller.execution_host(graph.run.run_id)
            and graph.attempt.lease_expires_at > now
            and graph.root_attempt.state == "running"
            and graph.root_attempt.lease_owner == self.controller.execution_host(graph.run.run_id)
            and graph.root_attempt.lease_expires_at > now
            and request.deadline_at <= graph.run.wall_deadline_at
            and request.deadline_at > now
            and self.config.permits(request, graph.grant)
        )

    def _observe(
        self,
        request: ExecutionRequest,
        operation: OperationReceipt,
        *,
        cleanup: bool = False,
    ) -> JobObservation:
        executor = self.config.executor
        if executor is None:
            raise ToolDispatchBlocked("isolated_executor_unavailable")

        async def invoke() -> JobObservation:
            action = (
                executor.submit(request)
                if operation.job_id is None
                else executor.cancel(operation.job_id, "authority_or_deadline_lost")
                if cleanup
                else executor.inspect(operation.job_id)
            )
            return await asyncio.wait_for(action, timeout=request.timeout_seconds)

        # An executor may await; the SQLite writer always stays on its owner thread.
        with ThreadPoolExecutor(max_workers=1) as pool:
            observed = wait_external(pool.submit(lambda: asyncio.run(invoke())))
        observed = JobObservation.model_validate(observed)
        if (
            observed.operation_id != request.identity.operation_id
            or observed.fence != request.fence
            or (operation.job_id is not None and observed.job_id != operation.job_id)
            or observed.observed_at > datetime.now(UTC) + timedelta(seconds=1)
        ):
            raise ToolDispatchBlocked("executor_observation_attribution_mismatch")
        if observed.result is not None:
            result = OperationObservation.model_validate(observed.result)
            if (
                result.artifact_ids
                and self.controller.evidence is None
                and self.controller.exports is None
            ):
                # Artifact publication/ACL verification is a separate host path.
                raise ToolDispatchBlocked("unresolved_executor_artifact_reference")
            byte_count = sum(
                len(stream.encode("utf-8"))
                for stream in (result.stdout, result.stderr, result.safe_summary)
                if stream is not None
            )
            if byte_count > request.max_output_bytes:
                raise ToolDispatchBlocked("executor_output_limit_exceeded")
        return observed

    def dispatch(
        self,
        graph: RuntimeAdmission,
        *,
        authorize: Callable[[], bool],
        binding: TeammateBinding | None = None,
    ) -> tuple[JobObservation, ...]:
        if self.config.executor is None:
            raise ToolDispatchBlocked("isolated_executor_unavailable")
        observations = []
        for item in self.controller.store.list_outbox(graph.run.run_id):
            if item.kind != "execute" or item.payload.fence != self.controller.fence(
                graph.attempt
            ):
                continue
            operation = self.controller.store.get_operation(item.operation_id)
            if operation is None or operation.state in {
                "completed",
                "failed",
                "cancelled",
            }:
                continue
            if operation.state in {"running", "uncertain"} and operation.job_id is None:
                # submit has no query-by-operation port. Only explicit executor
                # reconciliation can recover an acknowledged-unknown submission.
                continue
            graph = self.controller.load(graph.intake)
            request = item.payload
            allowed = self._authorized(graph, request, authorize)
            if not allowed and operation.job_id is None:
                continue
            if operation.job_id is None and graph.attempt.active_job_ids:
                raise ToolDispatchBlocked("another_job_outcome_is_unresolved")
            claim = None
            if operation.job_id is None:
                if item.state == "claimed" and item.claim_expires_at > datetime.now(
                    UTC
                ):
                    continue
                now = datetime.now(UTC)
                with self.controller.store.transaction() as tx:
                    claim = tx.claim_delivery(
                        item.dispatch_id,
                        self.controller.execution_host(graph.run.run_id),
                        now,
                        now + timedelta(seconds=request.timeout_seconds + 5),
                    )
                if claim is None:
                    continue
                graph = self.controller.load(graph.intake)
                if not self._authorized(graph, request, authorize):
                    continue
                if self.config.prepare_execution is not None:
                    if binding is None:
                        raise ToolDispatchBlocked("execution_binding_unavailable")
                    try:
                        # Worker threads never open the owner control database.
                        # Prepare an idempotent data-plane grant outside its transaction.
                        self.config.prepare_execution(
                            self.controller._live_binding(graph, binding),
                            request,
                            graph.root_session.agent_id,
                        )
                    except Exception as exc:
                        raise ToolDispatchBlocked("execution_preparation_denied") from exc
                    graph = self.controller.load(graph.intake)
                    if not self._authorized(graph, request, authorize):
                        if self.config.revoke_execution_scope is not None:
                            self.config.revoke_execution_scope(request.run_id, request.fence)
                        continue
                # A crash after this marker is an unknown submission, including
                # a crash before I/O. The safe tradeoff is no automatic replay.
                operation = operation.model_copy(update={"state": "running"})
                with self.controller.store.transaction() as tx:
                    tx.put_operation(operation)
            elif allowed and item.state != "delivered":
                # Recover a failed result/export transaction without submitting
                # again. Reuse our exact live public claim or renew an expired
                # claim; inspection of a known job needs no new model operation.
                now = datetime.now(UTC)
                if item.state == "claimed" and item.claim_expires_at > now:
                    if item.claim_owner != self.controller.execution_host(graph.run.run_id):
                        continue
                    claim = DeliveryClaim(
                        dispatch_id=item.dispatch_id,
                        owner_id=item.claim_owner,
                        claim_revision=item.claim_revision,
                        expires_at=item.claim_expires_at,
                    )
                else:
                    with self.controller.store.transaction() as tx:
                        claim = tx.claim_delivery(
                            item.dispatch_id,
                            self.controller.execution_host(graph.run.run_id),
                            now,
                            now + timedelta(seconds=request.timeout_seconds + 5),
                        )
                    if claim is None:
                        continue
            observation = None
            try:
                observation = self._observe(request, operation, cleanup=not allowed)
                self._record(
                    graph.intake,
                    item,
                    operation,
                    observation,
                    claim,
                    authorize,
                    binding,
                )
            except Exception as exc:
                current_operation = self.controller.store.get_operation(
                    item.operation_id
                )
                if current_operation.state not in {
                    "uncertain",
                    "completed",
                    "failed",
                    "cancelled",
                }:
                    with self.controller.store.transaction() as tx:
                        tx.put_operation(
                            current_operation.model_copy(
                                update={
                                    "state": "uncertain",
                                    "job_id": current_operation.job_id
                                    if observation is None
                                    else observation.job_id,
                                }
                            )
                        )
                raise ToolDispatchBlocked("executor_outcome_uncertain") from exc
            observations.append(observation)
        return tuple(observations)

    def _record(
        self,
        receipt: IntakeReceipt,
        item: OutboxItem,
        operation: OperationReceipt,
        observation: JobObservation,
        claim: DeliveryClaim | None,
        authorize: Callable[[], bool],
        binding: TeammateBinding | None = None,
    ) -> None:
        graph = self.controller.load(receipt)
        allowed = self._authorized(graph, item.payload, authorize)
        ended = observation.state == "ended" and observation.termination_confirmed
        result_missing = allowed and ended and observation.result is None
        verifier = None
        candidate = None
        exporter = None
        export = None
        if (
            allowed
            and observation.result is not None
            and observation.result.artifact_ids
        ):
            if binding is None:
                raise ToolDispatchBlocked("unresolved_executor_artifact_reference")
            binding = self.controller._live_binding(graph, binding)
            if self.controller.exports is not None:
                exporter = ExportVerifier(self.controller, self.controller.exports)
                export = exporter.prepare(
                    binding, item.payload, observation, authorize=authorize
                )
            elif self.controller.evidence is not None:
                verifier = EvidenceVerifier(self.controller, self.controller.evidence)
                candidate = verifier.capture(binding, authorize=authorize)
                if candidate.candidate_snapshot != item.payload.snapshot or not set(
                    observation.result.artifact_ids
                ).issubset(
                    {reference.artifact_id for reference in candidate.artifact_refs}
                ):
                    raise ToolDispatchBlocked("unresolved_executor_artifact_reference")
            else:
                raise ToolDispatchBlocked("unresolved_executor_artifact_reference")
            allowed = self._authorized(graph, item.payload, authorize)
        if graph.attempt.generation != observation.fence.generation:
            raise ToolDispatchBlocked("stale_executor_observation")
        if not allowed and not ended:
            # v1 forbids a running attempt update after authority loss. Keep the
            # operation uncertain with its job ID instead; cancellation discovers
            # it through the public execute outbox and cannot claim clean shutdown.
            with self.controller.store.transaction() as tx:
                tx.put_operation(
                    operation.model_copy(
                        update={"state": "uncertain", "job_id": observation.job_id}
                    )
                )
            return
        with self.controller.store.transaction() as tx:
            if exporter is not None and allowed:
                exporter.recheck(
                    tx,
                    graph,
                    binding,
                    item,
                    operation,
                    observation,
                    export,
                    authorize=authorize,
                )
                for value in export.artifacts:
                    tx.put_artifact(value.artifact, item.payload.fence)
            if verifier is not None and allowed:
                if (
                    self.controller.evidence is not verifier.config
                    or not self.controller._policy_unchanged(receipt)
                ):
                    raise ToolDispatchBlocked("publication_policy_changed")
                verifier.recheck_artifacts(
                    tx, graph, binding, candidate, authorize=authorize
                )
            current = tx.get_attempt(graph.attempt.attempt_id)
            jobs = set(current.active_job_ids)
            jobs.discard(observation.job_id)
            if not ended:
                jobs.add(observation.job_id)
            state = (
                "cancelled"
                if not allowed
                else "completed"
                if ended and observation.result is not None and observation.result.ok
                else "failed"
                if ended
                else "uncertain"
            )
            updated = operation.model_copy(
                update={
                    "state": state,
                    "job_id": observation.job_id,
                    "result": observation.result if allowed and ended else None,
                }
            )
            # An uncertain receipt can retain an identical observation, but
            # cannot transition back to running or be rewritten as uncertainty.
            if updated != operation:
                tx.put_operation(updated)
            attempt_updates: dict[str, object] = {"active_job_ids": tuple(sorted(jobs))}
            if not allowed or result_missing:
                if jobs:
                    raise ToolDispatchBlocked("other_jobs_require_cleanup")
                attempt_updates.update(
                    state="ended",
                    exit_reason="failed" if result_missing else "cancelled",
                )
                if result_missing:
                    attempt_updates["error_code"] = "executor_result_unavailable"
            tx.put_attempt(
                current.model_copy(update=attempt_updates), item.payload.fence
            )
            if ended:
                next_state = (
                    "queued"
                    if allowed and not result_missing
                    else "cancelled"
                    if graph.task.state == "cancelling"
                    else "failed"
                )
                tx.put_task(
                    graph.task.model_copy(
                        update={
                            "state": next_state,
                            "revision": graph.task.revision + 1,
                        }
                    ),
                    graph.task.revision,
                    item.payload.fence,
                )
                tx.put_session(
                    graph.session.model_copy(
                        update={
                            "state": "idle"
                            if allowed and not result_missing
                            else "ended"
                        }
                    )
                )
            if exporter is not None and allowed and ended and not result_missing:
                exporter.record(
                    tx, graph, export, task_revision=graph.task.revision + 1
                )
            if claim is not None:
                tx.mark_delivered(claim, datetime.now(UTC))
