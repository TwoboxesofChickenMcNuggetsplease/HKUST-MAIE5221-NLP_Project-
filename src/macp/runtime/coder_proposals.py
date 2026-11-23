"""Fenced Coder publication and peer handoff proposals; neither ends the worker.

The host publishes a byte-verified patch and stores the subsequently authorized
handoff proposal privately. Only the separate terminal report can create a v1
HandoffResult, which requires durable worker exit evidence.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime

from macp.contracts.decisions import PublishArtifactDecision, SubmitHandoffDecision
from macp.contracts.domain import (
    Artifact,
    ArtifactRef,
    ContractModel,
    EvidenceRef,
    NonNegativeInt,
    OperationId,
    SnapshotRef,
)
from macp.contracts.handoff import OperationObservation
from macp.contracts.messages import Message
from macp.contracts.ports import DomainEvent, OutboxItem
from macp.runtime.evidence import CandidateEvidence, EvidenceBlocked, EvidenceVerifier
from macp.storage.sqlite_store import canonical_arguments_hash
from macp.workspace.teammates import TeammateBinding

_KINDS = ("publish_artifact", "submit_handoff")
_SUMMARIES = {
    "publish_artifact": "Verified patch published; no acceptance inferred.",
    "submit_handoff": "Handoff proposal recorded; worker exit and delivery pending.",
}
_EVENTS = {
    "publish_artifact": "coder_patch_published",
    "submit_handoff": "coder_handoff_proposed",
}


@dataclass(frozen=True)
class CoderProposalHooks:
    """An intake-pinned byte verifier; prepare_patch must not publish or execute."""

    version: str
    prepare_patch: Callable[
        [TeammateBinding, PublishArtifactDecision, CandidateEvidence, str], Artifact
    ]

    def __post_init__(self):
        if (
            not isinstance(self.version, str)
            or not 0 < len(self.version.strip()) <= 128
            or not callable(self.prepare_patch)
        ):
            raise ValueError("Provide a bounded version and a trusted patch verifier.")

    def fingerprint(self) -> dict[str, str]:
        return {"version": self.version, "adapter": "coder-proposals/1"}


class _Record(ContractModel):
    decision: PublishArtifactDecision | SubmitHandoffDecision
    patch: ArtifactRef
    write_operation_id: OperationId
    base: SnapshotRef
    candidate: SnapshotRef
    checks: tuple[OperationId, ...]
    claim_revision: NonNegativeInt
    input_revision: NonNegativeInt


def _ids(graph, kind):
    from macp.runtime.engine import stable_id

    key = graph.attempt.attempt_id + ":coder-proposal:" + kind
    msg = stable_id("message", key)
    return (
        msg,
        stable_id("event", key),
        stable_id("dispatch", msg + graph.root_session.agent_id),
    )


def is_proposal_message(item, graph) -> bool:
    """Recognize private intermediate envelopes without examining any model text."""
    return item.kind == "deliver_message" and any(
        item.payload.message_id == _ids(graph, kind)[0] for kind in _KINDS
    )


def _patch_valid(graph, artifact, proposal, base, operation_id):
    from macp.runtime.engine import stable_id

    args = proposal.args
    try:
        patch_bytes = args.text.encode("utf-8") if isinstance(args.text, str) else b""
    except UnicodeError:
        return False
    return (
        isinstance(artifact, Artifact)
        and args.artifact_kind == "patch"
        and args.relative_path is None
        and 0 < len(patch_bytes) <= 32768
        and not args.requested_acl
        and args.base_revision == base.snapshot_id
        and artifact.artifact_id == stable_id("artifact", operation_id + ":patch")
        and artifact.media_type == "text/plain"
        and artifact.base_revision == base
        and artifact.content_hash == hashlib.sha256(patch_bytes).hexdigest()
        and (
            artifact.run_id,
            artifact.project_id,
            artifact.owner_id,
            artifact.creation_attempt_id,
            artifact.generation,
        )
        == (
            graph.run.run_id,
            graph.run.project_id,
            graph.run.owner_id,
            graph.attempt.attempt_id,
            graph.attempt.generation,
        )
        and EvidenceRef(kind="operation", ref_id=operation_id) in artifact.provenance
        and {entry.principal_id: set(entry.rights) for entry in artifact.acl}
        == {
            graph.root_session.agent_id: {"read"},
            graph.run.owner_id: {"read"},
            graph.grant.subject_id: {"read", "share"},
            **({graph.reviewer_agent_id: {"read"}} if graph.reviewer_agent_id is not None else {}),
        }
    )


def _observation(operation_id, kind, patch_id):
    return OperationObservation(
        operation_id=operation_id,
        ok=True,
        error_code=None,
        stdout=None,
        stderr=None,
        exit_code=None,
        timed_out=None,
        duration_ms=None,
        artifact_ids=(patch_id,) if kind == "publish_artifact" else (),
        safe_summary=_SUMMARIES[kind],
    )


def _records(store, graph, tx, kind):
    msg_id, event_id, dispatch_id = _ids(graph, kind)
    items = [
        i
        for i in store.list_outbox(graph.run.run_id)
        if i.kind == "deliver_message" and i.payload.message_id == msg_id
    ]
    if not items:
        return None
    if len(items) != 1:
        raise EvidenceBlocked("coder_proposal_receipt_ambiguous")
    item = items[0]
    msg = item.payload
    op = tx.get_operation(item.operation_id)
    try:
        rec = _Record.model_validate_json(msg.body)
    except ValueError as exc:
        raise EvidenceBlocked("coder_proposal_receipt_invalid") from exc
    if (
        item.dispatch_id != dispatch_id
        or item.event_id != event_id
        or item.state == "withdrawn"
        or item.destination_id != graph.root_session.agent_id
        or item.originating_attempt_id != graph.attempt.attempt_id
        or item.generation != graph.attempt.generation
        or msg.recipient_ids != (item.destination_id,)
        or msg.sender_kind != "system"
        or msg.sender_id != graph.attempt.lease_owner
        or msg.type != "system_event"
        or msg.run_id != graph.run.run_id
        or msg.task_id != graph.task.task_id
        or msg.artifact_ids
        or msg.reply_to is not None
        or msg.correlation_id is not None
        or msg.channel_id not in graph.grant.permitted_channels
        or msg.channel_id not in graph.root_grant.permitted_channels
        or op is None
        or op.state != "completed"
        or op.job_id is not None
        or (op.fence.task_id, op.fence.attempt_id, op.fence.generation)
        != (graph.task.task_id, graph.attempt.attempt_id, graph.attempt.generation)
        or op.identity.operation_id != item.operation_id
        or op.identity.command_index != 0
        or op.identity.arguments_hash != canonical_arguments_hash(rec.decision)
        or msg.channel_sequence != 700_000_000 + op.identity.turn_index
        or rec.decision.kind != kind
        or op.result != _observation(item.operation_id, kind, rec.patch.artifact_id)
        or rec.base == rec.candidate
        or not rec.checks
        or len(set(rec.checks)) != len(rec.checks)
    ):
        raise EvidenceBlocked("coder_proposal_receipt_invalid")
    if kind == "publish_artifact":
        art = tx.get_artifact(rec.patch.artifact_id)
        if (
            not _patch_valid(graph, art, rec.decision, rec.base, item.operation_id)
            or art.content_hash != rec.patch.content_hash
        ):
            raise EvidenceBlocked("coder_patch_receipt_invalid")
    else:
        patch = _records(store, graph, tx, "publish_artifact")
        if (
            not patch
            or not _same_scope(rec, patch[0])
            or patch[1].identity.turn_index >= op.identity.turn_index
            or not _target(graph, rec.decision, rec.patch, rec.checks)
        ):
            raise EvidenceBlocked("coder_handoff_receipt_invalid")
    return rec, op


def _same_scope(a, b):
    return all(
        getattr(a, field) == getattr(b, field)
        for field in _Record.model_fields
        if field != "decision"
    )


def _target(graph, proposal, patch, checks):
    return (
        (proposal.args.target_task_id, proposal.args.target_agent_id) == graph.handoff_target
        and proposal.args.artifact_ids == (patch.artifact_id,)
        and tuple(proposal.args.check_operation_ids) == tuple(checks)
    )


def read_patch(
    store, graph, *, tx=None
) -> tuple[Artifact, PublishArtifactDecision] | None:
    """Read the unique verified, host-published patch; never a source-code alias."""
    with store.transaction() if tx is None else nullcontext(tx) as current:
        found = _records(store, graph, current, "publish_artifact")
        return (
            (current.get_artifact(found[0].patch.artifact_id), found[0].decision)
            if found
            else None
        )


def read_handoff(store, graph, *, tx=None) -> SubmitHandoffDecision | None:
    """A validated proposal, not an ended worker or a delivered HandoffResult."""
    with store.transaction() if tx is None else nullcontext(tx) as current:
        found = _records(store, graph, current, "submit_handoff")
        return found[0].decision if found else None


def _source_export(controller, receipt, graph, binding, candidate):
    """Require one authenticated, acknowledged write of precisely this candidate."""
    writes = {
        i.operation_id: i.payload
        for i in controller.store.list_outbox(receipt.run_id)
        if i.kind == "execute"
        and i.state == "delivered"
        and i.payload.tool_name == "fs.write"
        and i.payload.fence == controller.fence(graph.attempt)
    }
    refs = [
        r
        for r in controller.committed_exports(receipt)
        if r.input_snapshot == candidate.base_snapshot
        and r.output_snapshot == candidate.candidate_snapshot
        and r.source_claim_revision == binding.source.claim_revision
        and r.source_input_revision == binding.source.input_revision
        and r.session_id == binding.session.session_id
        and r.grant_id == binding.grant.grant_id
        and r.identity.operation_id in writes
        and r.identity == writes[r.identity.operation_id].identity
    ]
    if (
        len(refs) != 1
        or not refs[0].artifacts
        or candidate.base_snapshot == candidate.candidate_snapshot
    ):
        raise EvidenceBlocked("coder_proposal_write_unavailable")
    return refs[0]


def commit_proposal(controller, receipt, graph, outcome, operation, authorize):
    """Commit one nonterminal worker decision and its private receipt atomically."""
    hooks, config = controller.proposals, controller.evidence
    decision = outcome.decision
    if (
        not isinstance(hooks, CoderProposalHooks)
        or config is None
        or not isinstance(decision, (PublishArtifactDecision, SubmitHandoffDecision))
    ):
        raise EvidenceBlocked("coder_proposal_unavailable")
    identity, kind = operation.identity, decision.kind
    if (
        operation.state != "pending"
        or operation.job_id is not None
        or operation.result is not None
        or operation.fence != controller.fence(graph.attempt)
        or identity.command_index != 0
        or identity.turn_index != outcome.turn_index
        or identity.arguments_hash != canonical_arguments_hash(decision)
    ):
        raise EvidenceBlocked("coder_proposal_identity_denied")
    verifier = EvidenceVerifier(controller, config)
    binding = controller._live_binding(graph, outcome.binding)
    candidate = verifier.capture(binding, authorize=authorize)
    export = _source_export(controller, receipt, graph, binding, candidate)
    source_refs = tuple(
        ArtifactRef(
            artifact_id=e.artifact.artifact_id, content_hash=e.artifact.content_hash
        )
        for e in export.artifacts
    )
    if kind == "publish_artifact":
        if (
            candidate.artifact_refs != source_refs
            or decision.args.relative_path is not None
            or decision.args.requested_acl
            or decision.args.artifact_kind != "patch"
            or not decision.args.text
            or decision.args.base_revision != candidate.base_snapshot.snapshot_id
        ):
            raise EvidenceBlocked("coder_patch_proposal_denied")
        try:
            artifact = hooks.prepare_patch(
                binding, decision, candidate, identity.operation_id
            )
            if not _patch_valid(
                graph,
                artifact,
                decision,
                candidate.base_snapshot,
                identity.operation_id,
            ):
                raise ValueError("Mismatched patch metadata.")
        except Exception as exc:
            raise EvidenceBlocked("coder_patch_verification_failed") from exc
    else:
        existing = read_patch(controller.store, graph)
        if existing is None:
            raise EvidenceBlocked("coder_patch_unavailable")
        artifact = existing[0]
    ref = ArtifactRef(
        artifact_id=artifact.artifact_id, content_hash=artifact.content_hash
    )
    if kind == "submit_handoff" and (
        candidate.artifact_refs not in (source_refs, (ref,))
        or not _target(graph, decision, ref, candidate.required_check_ids)
    ):
        raise EvidenceBlocked("coder_handoff_proposal_denied")
    rec = _Record(
        decision=decision,
        patch=ref,
        write_operation_id=export.identity.operation_id,
        base=candidate.base_snapshot,
        candidate=candidate.candidate_snapshot,
        checks=candidate.required_check_ids,
        claim_revision=binding.source.claim_revision,
        input_revision=binding.source.input_revision,
    )
    msg_id, event_id, dispatch_id = _ids(graph, kind)
    sequence = 700_000_000 + identity.turn_index
    now = datetime.now(UTC)
    task = graph.task.model_copy(update={"revision": graph.task.revision + 1})
    event = DomainEvent(
        event_id=event_id,
        run_id=graph.run.run_id,
        task_id=task.task_id,
        attempt_id=graph.attempt.attempt_id,
        generation=graph.attempt.generation,
        aggregate_revision=task.revision,
        sequence=sequence + graph.sequence_offset,
        event_type=_EVENTS[kind],
        created_at=now,
        safe_summary=_SUMMARIES[kind],
    )
    msg = Message(
        message_id=msg_id,
        run_id=graph.run.run_id,
        task_id=task.task_id,
        channel_id=graph.grant.permitted_channels[0],
        sender_id=controller.execution_host(graph.run.run_id),
        sender_kind="system",
        type="system_event",
        recipient_ids=(graph.root_session.agent_id,),
        correlation_id=None,
        reply_to=None,
        created_at=now,
        channel_sequence=sequence,
        body=rec.model_dump_json(),
    )

    def allowed():
        return (
            controller.proposals is hooks
            and controller.evidence is config
            and controller._policy_unchanged(receipt)
            and EvidenceVerifier._true(config.authorize_current, binding, candidate)
            and EvidenceVerifier._true(authorize)
        )

    with controller.store.transaction() as tx:
        if (
            not allowed()
            or graph.grant.permitted_channels[0]
            not in graph.root_grant.permitted_channels
        ):
            raise EvidenceBlocked("coder_proposal_current_authority_denied")
        verifier.recheck(tx, graph, binding, candidate, authorize=authorize)
        write = tx.get_operation(export.identity.operation_id)
        if (
            write is None
            or write.state != "completed"
            or write.identity != export.identity
            or write.fence != operation.fence
            or write.job_id != export.job_id
            or write.result is None
            or not write.result.ok
            or set(write.result.artifact_ids) != {v.artifact_id for v in source_refs}
            or any(
                tx.get_artifact(e.artifact.artifact_id) != e.artifact
                for e in export.artifacts
            )
        ):
            raise EvidenceBlocked("coder_proposal_write_changed")
        if (
            _records(controller.store, graph, tx, kind)
            or tx.get_operation(identity.operation_id) is not None
        ):
            raise EvidenceBlocked("coder_proposal_duplicate")
        if kind == "submit_handoff":
            patch = _records(controller.store, graph, tx, "publish_artifact")
            if (
                not patch
                or not _same_scope(patch[0], rec)
                or patch[1].identity.turn_index >= identity.turn_index
            ):
                raise EvidenceBlocked("coder_handoff_patch_or_scope_changed")
        elif tx.get_artifact(artifact.artifact_id) is not None:
            raise EvidenceBlocked("coder_patch_identity_reused")
        tx.record_turn(operation.fence, outcome.turn_index, decision, ())
        tx.put_operation(operation)
        if kind == "publish_artifact":
            tx.put_artifact(artifact, operation.fence)
        tx.put_operation(
            operation.model_copy(
                update={
                    "state": "completed",
                    "result": _observation(
                        identity.operation_id, kind, ref.artifact_id
                    ),
                }
            )
        )
        tx.put_task(task, graph.task.revision, operation.fence)
        tx.append_event(event)
        tx.put_message(msg)
        tx.enqueue(
            OutboxItem(
                dispatch_id=dispatch_id,
                event_id=event_id,
                operation_id=identity.operation_id,
                originating_attempt_id=graph.attempt.attempt_id,
                generation=graph.attempt.generation,
                destination_id=graph.root_session.agent_id,
                kind="deliver_message",
                payload=msg,
            )
        )
        current = datetime.now(UTC)
        if (
            not allowed()
            or min(
                graph.attempt.lease_expires_at,
                graph.root_attempt.lease_expires_at,
                graph.run.wall_deadline_at,
                graph.grant.expires_at,
                graph.root_grant.expires_at,
            )
            <= current
        ):
            raise EvidenceBlocked("coder_proposal_current_authority_denied")
