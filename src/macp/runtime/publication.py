"""Owner-thread registration of independently verified executor exports.

This module is not an exporter. It accepts no paths, opens no files and never
calls an executor. An explicitly injected trusted adapter resolves C's completed
job export manifest and verifies immutable bytes/snapshots outside transactions.
Only then can the caller atomically register artifacts with that job's result.
An export is not a test check, coding acceptance, root validation or delivery.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field, model_validator

from macp.contracts.domain import (
    Artifact,
    ContractModel,
    GrantId,
    HostId,
    JobId,
    NonNegativeInt,
    RunId,
    SessionId,
    SnapshotRef,
    UtcDateTime,
)
from macp.contracts.messages import Message
from macp.contracts.ports import (
    DomainEvent,
    ExecutionFence,
    ExecutionRequest,
    IntakeReceipt,
    JobObservation,
    OperationIdentity,
    OperationReceipt,
    OutboxItem,
)
from macp.workspace.teammates import TeammateBinding

if TYPE_CHECKING:
    from macp.runtime.engine import RuntimeAdmission, RuntimeController
    from macp.storage.sqlite_store import SQLiteTransaction


class ExportBlocked(RuntimeError):
    """A missing or inconsistent host export cannot register an artifact."""


class ExportedArtifact(ContractModel):
    artifact: Artifact
    size_bytes: NonNegativeInt


class ExportEvidence(ContractModel):
    """Host metadata for a real returned job; never deserialize model output.

    input_snapshot is exactly the persisted execution input. output_snapshot may
    differ after a write. The verifier must establish all exported bytes/hashes,
    sizes, immutable output membership and linkage to this operation and job.
    A subsequent check must explicitly run on output_snapshot before acceptance.
    workspace_bytes is the verified total content size of that output workspace;
    artifact entries describe non-overlapping content within it, so their sum
    cannot exceed workspace_bytes. The external verifier establishes this actual
    byte membership, not merely consistency of the declared integer totals.
    """

    identity: OperationIdentity
    fence: ExecutionFence
    job_id: JobId
    run_id: RunId
    session_id: SessionId
    grant_id: GrantId
    input_snapshot: SnapshotRef
    output_snapshot: SnapshotRef
    artifacts: Annotated[
        tuple[ExportedArtifact, ...], Field(min_length=1, max_length=16)
    ]
    workspace_bytes: NonNegativeInt
    source_claim_revision: NonNegativeInt
    source_input_revision: NonNegativeInt

    @model_validator(mode="after")
    def bounded_manifest(self) -> ExportEvidence:
        ids = tuple(value.artifact.artifact_id for value in self.artifacts)
        if len(ids) != len(set(ids)):
            raise ValueError("An export cannot repeat an artifact identifier.")
        if sum(value.size_bytes for value in self.artifacts) > self.workspace_bytes:
            raise ValueError(
                "Exported artifact bytes exceed the verified output workspace."
            )
        if self.identity.turn_index >= 100_000_000 or self.identity.command_index != 0:
            raise ValueError(
                "Export receipt sequences require a bounded single-command turn."
            )
        if len(self.model_dump_json().encode("utf-8")) > 48 * 1024:
            raise ValueError("Export metadata must fit a bounded private receipt.")
        return self


class ExportRecord(ExportEvidence):
    """Immutable private receipt sealing the input/output snapshot association."""

    schema_version: Literal["executor-export/1"] = "executor-export/1"
    config_version: Annotated[str, Field(min_length=1, max_length=128)]
    registered_by: HostId
    registered_at: UtcDateTime


@dataclass(frozen=True)
class ExportRuntimeConfig:
    """Opt-in trusted exporter adapter, not a file handler or model capability.

    resolve and verify_export run on the owner thread outside SQLite work and
    must do bounded, read-only work on C's immutable export store. They must not
    publish artifacts, execute commands, mutate authority or read arbitrary
    model-provided paths. authorize_current is cheap/read-only and repeated in
    the commit transaction. Changing policy semantics requires a new version.
    """

    config_version: str
    resolve: Callable[
        [TeammateBinding, ExecutionRequest, JobObservation], ExportEvidence | None
    ]
    verify_export: Callable[
        [TeammateBinding, ExecutionRequest, JobObservation, ExportEvidence], bool
    ]
    authorize_current: Callable[
        [TeammateBinding, ExecutionRequest, JobObservation, ExportEvidence], bool
    ]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.config_version, str)
            or not 1 <= len(self.config_version) <= 128
            or not all(
                callable(value)
                for value in (self.resolve, self.verify_export, self.authorize_current)
            )
        ):
            raise ValueError("Exports require explicit versioned trusted verifiers.")

    def fingerprint(self) -> dict[str, str]:
        return {"version": self.config_version, "adapter": "owner_thread_export_v1"}


class ExportVerifier:
    def __init__(
        self, controller: RuntimeController, config: ExportRuntimeConfig
    ) -> None:
        self.controller, self.config = controller, config

    @staticmethod
    def _true(callback: Callable, *args: object) -> bool:
        try:
            return callback(*args) is True
        except Exception:  # noqa: BLE001 - a failed trusted check cannot authorize writes.
            return False

    def prepare(
        self,
        binding: TeammateBinding,
        request: ExecutionRequest,
        observed: JobObservation,
        *,
        authorize: Callable[[], bool],
    ) -> ExportEvidence:
        if (
            not self._true(authorize)
            or observed.state != "ended"
            or not observed.termination_confirmed
            or observed.result is None
            or not observed.result.ok
            or not observed.result.artifact_ids
        ):
            raise ExportBlocked("export_requires_authorized_successful_job")
        try:
            evidence = self.config.resolve(binding, request, observed)
            if not isinstance(evidence, ExportEvidence) or isinstance(
                evidence, ExportRecord
            ):
                raise ExportBlocked("export_metadata_unavailable")
            evidence = ExportEvidence.model_validate(evidence)
        except Exception as exc:
            raise ExportBlocked("export_metadata_unavailable") from exc
        self._scope(binding, request, observed, evidence)
        if (
            not self._true(
                self.config.verify_export, binding, request, observed, evidence
            )
            or not self._true(
                self.config.authorize_current, binding, request, observed, evidence
            )
            or not self._true(authorize)
        ):
            raise ExportBlocked("export_bytes_snapshot_or_authority_denied")
        return evidence

    @staticmethod
    def _scope(
        binding: TeammateBinding,
        request: ExecutionRequest,
        observed: JobObservation,
        evidence: ExportEvidence,
    ) -> None:
        if (
            evidence.identity != request.identity
            or evidence.fence != request.fence
            or evidence.job_id != observed.job_id
            or observed.operation_id != request.identity.operation_id
            or observed.fence != request.fence
            or observed.result is None
            or observed.result.operation_id != request.identity.operation_id
            or evidence.run_id != request.run_id
            or evidence.run_id != binding.run.run_id
            or evidence.session_id != request.session_id
            or evidence.session_id != binding.session.session_id
            or evidence.grant_id != request.grant_id
            or evidence.grant_id != binding.grant.grant_id
            or evidence.input_snapshot != request.snapshot
            or evidence.source_claim_revision != binding.source.claim_revision
            or evidence.source_input_revision != binding.source.input_revision
            or evidence.workspace_bytes > request.max_workspace_bytes
            or sum(value.size_bytes for value in evidence.artifacts)
            > request.max_workspace_bytes
            or set(observed.result.artifact_ids)
            != {value.artifact.artifact_id for value in evidence.artifacts}
        ):
            raise ExportBlocked("export_scope_or_manifest_mismatch")

    def recheck(
        self,
        tx: SQLiteTransaction,
        graph: RuntimeAdmission,
        binding: TeammateBinding,
        item: OutboxItem,
        operation: OperationReceipt,
        observed: JobObservation,
        evidence: ExportEvidence,
        *,
        authorize: Callable[[], bool],
    ) -> None:
        """No byte/snapshot I/O here: repeat all durable identities and authority."""
        request = item.payload
        self._scope(binding, request, observed, evidence)
        now = datetime.now(UTC)
        if (
            self.controller.exports is not self.config
            or not self.controller._policy_unchanged(graph.intake)
            or self.controller.tools is None
            or not self.controller.tools.permits(request, graph.grant)
            or tx.get_run(graph.run.run_id) != graph.run
            or tx.get_task(graph.root_task.task_id) != graph.root_task
            or tx.get_task(graph.task.task_id) != graph.task
            or tx.get_attempt(graph.root_attempt.attempt_id) != graph.root_attempt
            or tx.get_attempt(graph.attempt.attempt_id) != graph.attempt
            or tx.get_session(graph.root_session.session_id) != graph.root_session
            or tx.get_session(graph.session.session_id) != graph.session
            or tx.get_grant(graph.root_grant.grant_id) != graph.root_grant
            or tx.get_grant(graph.grant.grant_id) != graph.grant
            or graph.run.state != "active"
            or graph.run.wall_deadline_at <= now
            or graph.task.state != "waiting_for_tool"
            or not graph.single_root and graph.root_task.state != "waiting_for_children"
            or graph.session.state != "active"
            or not graph.single_root and graph.root_session.state != "waiting"
            or graph.attempt.state != "running"
            or graph.root_attempt.state != "running"
            or graph.attempt.lease_owner != self.controller.execution_host(graph.run.run_id)
            or graph.root_attempt.lease_owner != self.controller.execution_host(graph.run.run_id)
            or graph.attempt.lease_expires_at <= now
            or graph.root_attempt.lease_expires_at <= now
            or graph.task.current_generation != graph.attempt.generation
            or graph.root_task.current_generation != graph.root_attempt.generation
            or graph.grant.revocation_state != "active"
            or graph.root_grant.revocation_state != "active"
            or graph.grant.expires_at <= now
            or graph.root_grant.expires_at <= now
            or request.deadline_at <= now
            or request.deadline_at > graph.run.wall_deadline_at
            or request.fence != self.controller.fence(graph.attempt)
            or not graph.single_root and graph.root_attempt.active_job_ids
            or set(graph.attempt.active_job_ids) - {observed.job_id}
            or not graph.grant.permitted_channels
            or graph.grant.permitted_channels[0]
            not in graph.root_grant.permitted_channels
            or tx.get_operation(operation.identity.operation_id) != operation
            or operation.identity != request.identity
            or operation.fence != request.fence
            or operation.state not in {"running", "uncertain"}
            or operation.result is not None
            or (operation.job_id is not None and operation.job_id != observed.job_id)
            or not self._true(authorize)
            or not self._true(
                self.config.authorize_current, binding, request, observed, evidence
            )
        ):
            raise ExportBlocked("export_current_authority_denied")
        matches = [
            value
            for value in self.controller.store.list_outbox(graph.run.run_id)
            if value.kind == "execute"
            and value.operation_id == request.identity.operation_id
        ]
        if len(matches) != 1:
            raise ExportBlocked("export_execute_intent_unavailable")
        current = matches[0]
        if (
            current.payload != request
            or current.dispatch_id != item.dispatch_id
            or current.event_id != item.event_id
            or current.destination_id != self.controller.execution_host(graph.run.run_id)
            or current.originating_attempt_id != graph.attempt.attempt_id
            or current.generation != graph.attempt.generation
            or current.state not in {"claimed", "delivered"}
            or (
                current.state == "claimed"
                and (
                    current.claim_owner != self.controller.execution_host(graph.run.run_id)
                    or current.claim_expires_at <= now
                )
            )
        ):
            raise ExportBlocked("export_execute_intent_mismatch")
        required_acl = {
            binding.run.owner_id: frozenset({"read"}),
            graph.root_session.agent_id: frozenset({"read"}),
            binding.grant.subject_id: frozenset({"read", "share"}),
        }
        for value in evidence.artifacts:
            artifact = value.artifact
            if (
                artifact.run_id != graph.run.run_id
                or artifact.project_id != graph.run.project_id
                or artifact.creation_attempt_id != graph.attempt.attempt_id
                or artifact.generation != graph.attempt.generation
                or artifact.owner_id != graph.run.owner_id
                or artifact.base_revision != request.snapshot
                or {
                    entry.principal_id: frozenset(entry.rights)
                    for entry in artifact.acl
                }
                != required_acl
                or (existing := tx.get_artifact(artifact.artifact_id)) is not None
                and existing != artifact
            ):
                raise ExportBlocked("export_artifact_scope_acl_or_conflict")

    def record(
        self,
        tx: SQLiteTransaction,
        graph: RuntimeAdmission,
        evidence: ExportEvidence,
        *,
        task_revision: int,
    ) -> ExportRecord:
        """Append the private receipt in the same transaction as artifacts/result."""
        from macp.runtime.engine import stable_id

        operation_id = evidence.identity.operation_id
        record = ExportRecord(
            **evidence.model_dump(mode="python"),
            config_version=self.config.config_version,
            registered_by=self.controller.execution_host(graph.run.run_id),
            registered_at=datetime.now(UTC),
        )
        event = DomainEvent(
            event_id=stable_id("event", operation_id + ":export"),
            run_id=evidence.run_id,
            task_id=evidence.fence.task_id,
            attempt_id=evidence.fence.attempt_id,
            generation=evidence.fence.generation,
            aggregate_revision=task_revision,
            sequence=500_000_000 + graph.sequence_offset + evidence.identity.turn_index,
            event_type="executor_export_registered",
            created_at=record.registered_at,
            safe_summary="Verified export metadata registered; no acceptance inferred.",
        )
        message = Message(
            message_id=stable_id("message", operation_id + ":export"),
            run_id=evidence.run_id,
            channel_id=graph.grant.permitted_channels[0],
            sender_id=record.registered_by,
            recipient_ids=(graph.root_session.agent_id,),
            sender_kind="system",
            type="system_event",
            correlation_id=None,
            reply_to=None,
            task_id=graph.task.task_id,
            created_at=record.registered_at,
            channel_sequence=event.sequence,
            body=record.model_dump_json(),
        )
        tx.append_event(event)
        tx.put_message(message)
        tx.enqueue(
            OutboxItem(
                dispatch_id=stable_id(
                    "dispatch", message.message_id + graph.root_session.agent_id
                ),
                event_id=event.event_id,
                operation_id=operation_id,
                originating_attempt_id=graph.attempt.attempt_id,
                generation=graph.attempt.generation,
                destination_id=graph.root_session.agent_id,
                kind="deliver_message",
                payload=message,
            )
        )
        return record


def committed_exports(
    controller: RuntimeController, receipt: IntakeReceipt
) -> tuple[ExportRecord, ...]:
    """Read exact durable private receipts; callers still enforce reader ACLs."""
    from macp.runtime.engine import stable_id

    graph = controller.load(receipt)
    items = controller.store.list_outbox(receipt.run_id)
    records = {}
    for item in items:
        if (
            item.kind != "deliver_message"
            or item.destination_id != graph.root_session.agent_id
        ):
            continue
        message = item.payload
        if (
            message.sender_kind != "system"
            or message.type != "system_event"
            or message.message_id != stable_id("message", item.operation_id + ":export")
            or item.event_id != stable_id("event", item.operation_id + ":export")
            or item.dispatch_id
            != stable_id("dispatch", message.message_id + item.destination_id)
            or message.recipient_ids != (graph.root_session.agent_id,)
            or message.run_id != graph.run.run_id
            or message.task_id != graph.task.task_id
            or message.channel_id not in graph.grant.permitted_channels
            or message.sender_id != graph.attempt.lease_owner
            or message.artifact_ids
            or item.originating_attempt_id != graph.attempt.attempt_id
            or item.generation != graph.attempt.generation
        ):
            continue
        try:
            record = ExportRecord.model_validate_json(message.body)
        except ValueError:
            continue
        executions = [
            value
            for value in items
            if value.kind == "execute" and value.operation_id == item.operation_id
        ]
        with controller.store.transaction() as tx:
            operation = tx.get_operation(item.operation_id)
            if (
                len(executions) != 1
                or executions[0].state != "delivered"
                or operation is None
                or operation.state != "completed"
                or operation.result is None
                or not operation.result.ok
                or record.identity != operation.identity
                or record.fence != operation.fence
                or record.job_id != operation.job_id
                or record.registered_by != message.sender_id
                or record.registered_at != message.created_at
                or message.channel_sequence != 500_000_000 + graph.sequence_offset + record.identity.turn_index
                or record.run_id != graph.run.run_id
                or record.session_id != graph.session.session_id
                or record.grant_id != graph.grant.grant_id
                or record.fence != controller.fence(graph.attempt)
                or record.input_snapshot != executions[0].payload.snapshot
                or record.identity != executions[0].payload.identity
                or set(operation.result.artifact_ids)
                != {value.artifact.artifact_id for value in record.artifacts}
                or any(
                    tx.get_artifact(value.artifact.artifact_id) != value.artifact
                    for value in record.artifacts
                )
            ):
                continue
        records[item.operation_id] = record
    return tuple(records.values())
