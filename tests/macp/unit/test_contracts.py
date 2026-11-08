"""Deterministic, offline acceptance checks for the MACP contract boundary."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import get_args
from uuid import UUID

import pytest
from pydantic import TypeAdapter, ValidationError

from macp.contracts import domain
from macp.contracts.decisions import (
    DecisionContext,
    DecisionKind,
    InvalidDecisionError,
    OperationPolicy,
    UnauthorizedDecisionError,
    UnsupportedOperationError,
    load_operation_policy,
    parse_decision,
)
from macp.contracts.domain import (
    AgentSession,
    Artifact,
    Attempt,
    AttemptState,
    BudgetReservation,
    Grant,
    ModelProposal,
    RelativePath,
    Run,
    Task,
    TaskSpec,
    TaskState,
    Usage,
    derive_operation_id,
)
from macp.contracts.handoff import CheckEvidence, HandoffResult, OperationObservation
from macp.contracts.messages import Message
from macp.contracts.ports import (
    ExecutionFence,
    ExecutionRequest,
    JobObservation,
    OperationIdentity,
    OutboxItem,
    ProviderFailure,
    ProviderRequest,
    ProviderResponse,
)

ROOT = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 11, 8, 8, 0, tzinfo=timezone.utc)  # noqa: UP017 - Retain Python 3.10 compatibility.
HASH = "a" * 64
MVP_OPERATIONS = {
    "spawn_subagent", "send_message", "wait_for", "call_tool",
    "publish_artifact", "submit_handoff", "report_result", "ask_human",
}
KINDS = get_args(DecisionKind)


def entity_id(prefix: str, number: int = 1) -> str:
    """Return a repeatable identifier with valid UUID4 version and variant bits."""
    return f"{prefix}_{UUID(int=number, version=4).hex}"


def task_spec_data() -> dict:
    return {
        "profile_id": "worker_v1",
        "objective": "Write an evidence-backed Markdown summary.",
        "acceptance_criteria": ["Include the measured checks."],
        "input_artifact_ids": [entity_id("artifact")],
        "requested_capabilities": ["fs.read"],
        "requested_read_resources": [entity_id("resource")],
        "requested_write_resources": [],
        "requested_channels": [entity_id("channel")],
        "budget": {"max_model_calls": 2, "max_tokens": 100},
        "deadline_seconds": 30,
        "depends_on": [entity_id("task", 2)],
    }


def decision_data(kind: str) -> dict:
    """Exercise every declared operation, including disabled future operations."""
    operation_id = derive_operation_id(entity_id("attempt"), 0, 0)
    arguments = {
        "spawn_subagent": task_spec_data(),
        "list_peers": {"required_capability": "fs.read", "channel_id": None},
        "propose_assignment": {
            "peer_id": entity_id("agent"), "task_spec": task_spec_data(),
            "result_contract": ["Deliver measured evidence."],
            "expires_at": "2026-11-08T09:00:00Z",
        },
        "accept_assignment": {
            "proposal_id": entity_id("proposal"),
            "allocation": {"max_model_calls": 1, "max_tokens": 100},
        },
        "reject_assignment": {
            "proposal_id": entity_id("proposal"), "reason": "Unavailable.",
        },
        "send_message": {
            "channel_id": entity_id("channel"),
            "recipient_ids": [entity_id("agent")], "message_type": "status",
            "body": "Ready.", "correlation_id": None, "reply_to": None,
            "artifact_ids": [entity_id("artifact")],
        },
        "wait_for": {
            "task_ids": [entity_id("task")], "correlation_id": None,
            "mode": "all", "deadline_seconds": 30,
        },
        "call_tool": {
            "tool_name": "fs.read", "arguments": {"path": "notes/input.txt"},
        },
        "publish_artifact": {
            "relative_path": None, "text": "Observed result.",
            "artifact_kind": "markdown", "base_revision": None,
            "requested_acl": [{"principal_id": entity_id("agent"), "rights": ["read"]}],
        },
        "submit_handoff": {
            "target_task_id": entity_id("task"), "target_agent_id": entity_id("agent"),
            "artifact_ids": [entity_id("artifact")], "check_operation_ids": [operation_id],
            "summary": "Ready for review.", "unresolved_issues": [],
            "proposed_next_action": "Review the candidate.",
        },
        "request_approval": {
            "pending_operation_id": operation_id, "question": "Allow this read?",
            "requested_scope": {"tool_capabilities": ["fs.read"]},
        },
        "ask_human": {
            "question": "Which audience should the summary address?",
            "answer_contract": "A short audience description.", "deadline_seconds": 30,
        },
        "report_result": {
            "artifact_ids": [entity_id("artifact")], "check_operation_ids": [operation_id],
            "summary": "Ready for acceptance.", "claimed_outcome": "completed",
            "remaining_issues": [],
        },
        "cancel_child": {"task_id": entity_id("task"), "reason": "No longer needed."},
    }
    return {"kind": kind, "args": arguments[kind]}


class FileReadArgs(ModelProposal):
    """A local registry schema; it does not execute a file operation."""

    path: RelativePath


@pytest.fixture
def context() -> DecisionContext:
    references = {entity_id(prefix) for prefix in domain.ID_PREFIXES.values()}
    references.update({
        entity_id("task", 2), derive_operation_id(entity_id("attempt"), 0, 0),
    })
    return DecisionContext(
        policy=OperationPolicy(version="all_operations_test_v1", enabled_operations=KINDS),
        run_policy_version="all_operations_test_v1",
        known_profile_ids=frozenset({"worker_v1"}),
        known_reference_ids=frozenset(references),
        known_capabilities=frozenset({"fs.read"}),
        tool_argument_models={"fs.read": FileReadArgs},
        tool_reference_validators={"fs.read": lambda arguments, known_ids: True},
        authorize=lambda decision: True,
    )


def parse(data: dict, context: DecisionContext):
    return parse_decision(json.dumps(data), context=context)


@pytest.mark.parametrize("kind", KINDS)
def test_every_decision_kind_is_a_valid_strict_proposal(kind, context):
    proposal = parse(decision_data(kind), context)
    assert proposal.kind == kind
    assert parse_decision(proposal.model_dump_json(), context=context) == proposal


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("location", ["envelope", "args"])
def test_decisions_reject_extra_fields_recursively(kind, location, context):
    data = decision_data(kind)
    target = data if location == "envelope" else data["args"]
    target["unexpected"] = "not permitted"
    with pytest.raises(InvalidDecisionError) as rejected:
        parse(data, context)
    assert rejected.value.code == "invalid_decision"


@pytest.mark.parametrize("kind", ["unknown", "Spawn_Subagent", " spawn_subagent", None, 1])
def test_unknown_or_noncanonical_kind_is_never_repaired(kind, context):
    with pytest.raises(InvalidDecisionError):
        parse({"kind": kind, "args": {}}, context)


@pytest.mark.parametrize("raw", [
    "{}", "[]", "null", "not JSON",
    '{"kind":"list_peers","kind":"ask_human","args":{}}',
    '{"kind":"call_tool","args":{"tool_name":"fs.read","arguments":{"path":"a","path":"b"}}}',
    '{"kind":"ask_human","args":{"question":NaN}}',
])
def test_invalid_or_ambiguous_json_fails_directly(raw, context):
    with pytest.raises(InvalidDecisionError):
        parse_decision(raw, context=context)


@pytest.mark.parametrize("field", [
    "task_id", "run_id", "assignee", "grant_id", "state", "revision", "generation",
    "lease_owner", "operation_id", "content_hash", "actual_cost", "policy_version",
])
def test_spawn_proposal_cannot_supply_host_authority(field, context):
    data = decision_data("spawn_subagent")
    data["args"][field] = "forged"
    with pytest.raises(InvalidDecisionError):
        parse(data, context)


@pytest.mark.parametrize("field", ["exit_code", "passed", "generation", "artifact_refs", "checks"])
def test_handoff_proposal_cannot_supply_measured_results(field, context):
    data = decision_data("submit_handoff")
    data["args"][field] = 0
    with pytest.raises(InvalidDecisionError):
        parse(data, context)


def test_registered_tool_arguments_keep_their_concrete_schema(context):
    decision = parse(decision_data("call_tool"), context)
    assert isinstance(decision.args.arguments, FileReadArgs)
    assert decision.args.arguments.path == "notes/input.txt"
    data = decision_data("call_tool")
    data["args"]["arguments"]["grant_id"] = entity_id("grant")
    with pytest.raises(InvalidDecisionError):
        parse(data, context)


@pytest.mark.parametrize("mutation", ["profile", "tool", "reference", "capability"])
def test_host_registries_require_exact_existing_names(mutation, context):
    data = decision_data("call_tool" if mutation == "tool" else "spawn_subagent")
    args = data["args"]
    if mutation == "profile":
        args["profile_id"] = "invented_profile"
    elif mutation == "tool":
        args["tool_name"] = "FS.Read"
    elif mutation == "reference":
        args["input_artifact_ids"] = [entity_id("artifact", 99)]
    else:
        args["requested_capabilities"] = ["fs.delete"]
    with pytest.raises(InvalidDecisionError):
        parse(data, context)


@pytest.mark.parametrize("value", [True, "2", 2.0, 0, -1])
def test_budget_limits_are_never_coerced(value, context):
    data = decision_data("spawn_subagent")
    data["args"]["budget"]["max_model_calls"] = value
    with pytest.raises(InvalidDecisionError):
        parse(data, context)


def test_nested_scope_and_budget_forbid_unapproved_fields(context):
    data = decision_data("request_approval")
    data["args"]["requested_scope"]["policy_version"] = "bypass_v1"
    with pytest.raises(InvalidDecisionError):
        parse(data, context)
    data = decision_data("spawn_subagent")
    data["args"]["budget"]["grant_id"] = entity_id("grant")
    with pytest.raises(InvalidDecisionError):
        parse(data, context)


def test_mvp_policy_is_versioned_and_has_exactly_eight_operations(context):
    policy = load_operation_policy(ROOT / "configs" / "macp" / "mvp_policy_v1.json")
    assert policy.version == "mvp_policy_v1"
    assert set(policy.enabled_operations) == MVP_OPERATIONS
    assert len(policy.enabled_operations) == 8
    for kind in MVP_OPERATIONS:
        assert parse(decision_data(kind), replace(
            context, policy=policy, run_policy_version=policy.version,
        )).kind == kind


@pytest.mark.parametrize("kind", sorted(set(KINDS) - MVP_OPERATIONS))
def test_future_operations_are_unsupported_before_authorization(kind, context):
    policy = load_operation_policy(ROOT / "configs" / "macp" / "mvp_policy_v1.json")
    checks = []
    ctx = replace(
        context, policy=policy, run_policy_version=policy.version,
        authorize=lambda decision: checks.append(decision) or False,
    )
    with pytest.raises(UnsupportedOperationError) as rejected:
        parse(decision_data(kind), ctx)
    assert rejected.value.code == "unsupported_operation"
    assert checks == []
    data = decision_data(kind)
    data["args"]["unexpected"] = True
    with pytest.raises(InvalidDecisionError):
        parse(data, ctx)


@pytest.mark.parametrize("authorized", [False, None, 1, "true"])
def test_enabled_but_denied_operations_have_unauthorized_error(authorized, context):
    with pytest.raises(UnauthorizedDecisionError) as rejected:
        parse(decision_data("send_message"), replace(context, authorize=lambda _: authorized))
    assert rejected.value.code == "unauthorized"


def test_authorization_errors_fail_closed(context):
    def unavailable(_decision):
        raise RuntimeError("The current grant could not be loaded.")

    with pytest.raises(UnauthorizedDecisionError):
        parse(decision_data("send_message"), replace(context, authorize=unavailable))


@pytest.mark.parametrize("changes", [
    {"authorize": None}, {"policy": None}, {"tool_argument_models": None},
    {"tool_reference_validators": None}, {"tool_reference_validators": {}},
    {"run_policy_version": "other_v1"},
])
def test_incomplete_or_mismatched_host_context_fails_closed(changes, context):
    with pytest.raises(InvalidDecisionError):
        parse(decision_data("call_tool"), replace(context, **changes))


@pytest.mark.parametrize("bad_id", [
    "../task_escape", "task_..", "/task_absolute", "task_a/b", "task_a\\b",
    "C:\\task", "\\\\server\\share", "task_%2e%2e", " task_name", "task_name ",
    "task_" + "0" * 32, "task_" + UUID(int=1, version=1).hex,
    entity_id("task").upper(), entity_id("task") + "\n", entity_id("agent"),
    "task_" + UUID(int=1, version=4).hex[:-1], True, 1,
])
def test_model_task_ids_reject_malformed_paths_and_wrong_entity(bad_id, context):
    data = decision_data("cancel_child")
    data["args"]["task_id"] = bad_id
    with pytest.raises(InvalidDecisionError):
        parse(data, context)


@pytest.mark.parametrize("alias,prefix", [
    (alias, prefix) for alias, prefix in domain.ID_PREFIXES.items() if alias != "OperationId"
])
def test_entity_id_aliases_preserve_their_exact_uuid4_prefix(alias, prefix):
    adapter = TypeAdapter(getattr(domain, alias))
    value = entity_id(prefix)
    assert adapter.validate_python(value, strict=True) == value
    with pytest.raises(ValidationError):
        adapter.validate_python("wrong_" + value.split("_", 1)[1], strict=True)


@pytest.mark.parametrize("bad_path", [
    "../escape.txt", "notes/../../escape", "/root/file", "C:/file", "C:\\file",
    "//server/share", "notes\\file.txt", "./notes.txt", "notes//file.txt",
    "notes/", "notes/CON.txt", "AUX", "notes/LPT1", "notes/file.", "notes/file ",
    "notes/file\x00.txt",
])
def test_tool_paths_reject_noncanonical_and_escaping_inputs(bad_path, context):
    data = decision_data("call_tool")
    data["args"]["arguments"]["path"] = bad_path
    with pytest.raises(InvalidDecisionError):
        parse(data, context)


def test_operation_identity_is_deterministic_and_separate_from_generation():
    attempt = entity_id("attempt")
    identity = derive_operation_id(attempt, 7, 2)
    assert identity == derive_operation_id(attempt, 7, 2)
    assert TypeAdapter(domain.OperationId).validate_python(identity) == identity
    assert len({
        identity, derive_operation_id(attempt, 8, 2), derive_operation_id(attempt, 7, 3),
        derive_operation_id(entity_id("attempt", 2), 7, 2),
    }) == 4


@pytest.mark.parametrize("indices", [(True, 0), (0, False), ("1", 0), (-1, 0), (0, 1.0)])
def test_operation_id_rejects_unstable_or_coerced_indices(indices):
    with pytest.raises(ValueError):
        derive_operation_id(entity_id("attempt"), *indices)


def task_data() -> dict:
    return {
        "task_id": entity_id("task"), "run_id": entity_id("run"),
        "parent_task_id": None, "objective": "Summarize measured evidence.",
        "acceptance_criteria": ("Use Markdown.",), "assignee": entity_id("session"),
        "grant_id": entity_id("grant"),
    }


def test_task_states_match_the_confirmed_twelve_states_exactly():
    expected = {
        "queued", "running", "waiting_for_children", "waiting_for_message",
        "waiting_for_tool", "waiting_for_human", "validating", "paused",
        "cancelling", "succeeded", "failed", "cancelled",
    }
    assert len(get_args(TaskState)) == 12
    assert set(get_args(TaskState)) == expected
    assert set(get_args(AttemptState)) == {"pending", "running", "ended"}
    for state in expected:
        assert Task(**task_data(), state=state).state == state
    with pytest.raises(ValidationError):
        Task(**task_data(), state="completed")


def test_unaccepted_spec_and_accepted_task_are_separate_contracts():
    spec = TaskSpec.model_validate_json(json.dumps(task_spec_data()))
    assert not isinstance(spec, Task)
    assert "assignee" not in type(spec).model_fields
    with pytest.raises(ValidationError):
        Task.model_validate_json(spec.model_dump_json())
    for field in ("assignee", "grant_id"):
        with pytest.raises(ValidationError):
            Task(**{**task_data(), field: None})
    with pytest.raises(ValidationError):
        Task(**{**task_data(), "assignee": entity_id("agent")})


def test_task_binding_cannot_be_reassigned_or_cleared_by_copy():
    task = Task(**task_data())
    with pytest.raises(ValidationError):
        task.assignee = entity_id("session", 2)
    for update in ({"assignee": entity_id("session", 2)}, {"grant_id": None}):
        with pytest.raises(ValueError):
            task.model_copy(update=update)
    with pytest.raises(ValidationError):
        task.model_copy(update={"revision": "1"})
    with pytest.raises(ValidationError):
        task.model_copy(update={"unexpected": True})
    next_task = task.model_copy(update={"revision": 1, "state": "running"})
    assert next_task.assignee == task.assignee and next_task.grant_id == task.grant_id
    assert task.revision == 0 and next_task.revision == 1


def test_task_local_dependencies_and_schema_versions_are_strict():
    for dependencies in ((entity_id("task"),), (entity_id("task", 2),) * 2):
        with pytest.raises(ValidationError):
            Task(**task_data(), depends_on=dependencies)
    for value in (True, "1", 1.0, 2):
        with pytest.raises(ValidationError):
            Task(**task_data(), schema_version=value)


def test_attempt_end_reason_is_independent_of_task_success():
    identity = {
        "attempt_id": entity_id("attempt"), "task_id": entity_id("task"),
        "session_id": entity_id("session"), "generation": 2,
    }
    pending = Attempt(**identity)
    assert pending.last_durable_turn is None and pending.exit_reason is None
    with pytest.raises(ValidationError):
        Attempt(**identity, state="running")
    running = Attempt(**identity, state="running", lease_owner=entity_id("host"),
                      lease_expires_at=NOW)
    with pytest.raises(ValidationError):
        running.model_copy(update={"exit_reason": "completed"})
    ended = running.model_copy(update={"state": "ended", "exit_reason": "completed"})
    assert ended.state == "ended"
    assert Task(**task_data(), state="validating").state == "validating"
    with pytest.raises(ValidationError):
        Attempt(**identity, state="ended")


def test_session_cursor_is_scoped_per_channel_and_parent_depth_is_consistent():
    data = {
        "session_id": entity_id("session"), "agent_id": entity_id("agent"),
        "profile_id": "worker_v1", "profile_version": "v1", "run_id": entity_id("run"),
        "parent_agent_id": None, "depth": 0, "grant_id": entity_id("grant"),
    }
    cursor = domain.ChannelCursor(channel_id=entity_id("channel"), sequence=4)
    session = AgentSession(**data, context_cursor=(cursor,))
    assert session.context_cursor[0].sequence == 4
    with pytest.raises(ValidationError):
        AgentSession(**data, context_cursor=(cursor, cursor))
    with pytest.raises(ValidationError):
        AgentSession(**{**data, "depth": 1})


def grant_data() -> dict:
    return {
        "grant_id": entity_id("grant"), "issuer_id": entity_id("host"),
        "subject_id": entity_id("session"), "project_id": entity_id("project"),
        "run_id": entity_id("run"), "tool_capabilities": ("fs.read",),
        "delegable_subset": domain.ScopeRequest(tool_capabilities=("fs.read",)),
        "expires_at": NOW + timedelta(hours=1), "policy_version": "mvp_policy_v1",
    }


def test_grant_delegation_cannot_expand_authority_and_revocation_keeps_task_binding():
    grant = Grant(**grant_data())
    with pytest.raises(ValidationError):
        grant.model_copy(update={
            "delegable_subset": domain.ScopeRequest(tool_capabilities=("fs.delete",)),
        })
    with pytest.raises(ValidationError):
        grant.model_copy(update={"revocation_state": "revoked"})
    revoked = grant.model_copy(update={"revocation_state": "revoked", "revoked_at": NOW})
    assert revoked.grant_id == Task(**task_data()).grant_id
    with pytest.raises(ValidationError):
        grant.model_copy(update={"expires_at": NOW.replace(tzinfo=None)})


def test_artifact_hash_and_acl_are_strict_immutable_host_records():
    artifact = Artifact(
        artifact_id=entity_id("artifact"), content_hash=HASH, owner_id=entity_id("agent"),
        project_id=entity_id("project"), run_id=entity_id("run"), media_type="text/markdown",
        creation_attempt_id=entity_id("attempt"), generation=1,
        acl=(domain.AclEntry(principal_id=entity_id("user"), rights=("read",)),),
    )
    assert Artifact.model_validate_json(artifact.model_dump_json()) == artifact
    with pytest.raises(ValidationError):
        artifact.content_hash = "b" * 64
    for changes in ({"content_hash": HASH.upper()}, {"media_type": "application/octet-stream"}):
        with pytest.raises(ValidationError):
            artifact.model_copy(update=changes)


def usage_data() -> dict:
    return {
        "usage_id": entity_id("usage"), "run_id": entity_id("run"),
        "task_id": entity_id("task"), "attempt_id": entity_id("attempt"),
        "session_id": entity_id("session"), "agent_id": entity_id("agent"),
        "generation": 1, "request_id": entity_id("request"), "request_attempt_index": 0,
        "reservation_id": entity_id("reservation"), "provider": "deepseek",
        "model": "configured-model", "started_at": NOW,
    }


def test_unknown_usage_stays_null_without_synthesized_totals_or_cost():
    usage = Usage(**usage_data())
    data = json.loads(usage.model_dump_json())
    for field in ("input_tokens", "output_tokens", "total_tokens", "actual_cost", "duration_ms"):
        assert data[field] is None
    with pytest.raises(ValidationError):
        usage.model_copy(update={"total_tokens": 0})
    partial = usage.model_copy(update={"usage_source": "provider", "input_tokens": 3})
    assert partial.total_tokens is None and partial.output_tokens is None
    with pytest.raises(ValidationError):
        partial.model_copy(update={"total_tokens": 2})
    with pytest.raises(ValidationError):
        partial.model_copy(update={"output_tokens": 4, "total_tokens": 8})


def test_usage_estimates_have_provenance_and_never_become_actual_usage():
    usage = Usage(**usage_data())
    with pytest.raises(ValidationError):
        usage.model_copy(update={"estimated_total_tokens": 7})
    estimated = usage.model_copy(update={
        "estimated_total_tokens": 7, "estimated_cost": Decimal("0.01"),
        "currency": "USD", "estimate_source": "host_estimator",
        "estimate_method": "bounded_input_estimate", "estimate_version": "v1",
    })
    assert estimated.total_tokens is None and estimated.actual_cost is None
    with pytest.raises(ValidationError):
        estimated.model_copy(update={"provider": "fake", "usage_source": "provider"})


def reservation_data() -> dict:
    return {
        "reservation_id": entity_id("reservation"), "root_ledger_id": entity_id("ledger"),
        "run_id": entity_id("run"), "task_id": entity_id("task"),
        "attempt_id": entity_id("attempt"), "generation": 1,
        "request_id": entity_id("request"), "kind": "model_request",
        "reserved_maximum": domain.BudgetRequest(max_model_calls=1, max_tokens=100),
        "created_at": NOW,
    }


def test_reservation_retains_unknown_charges_and_requires_known_settlement():
    reservation = BudgetReservation(**reservation_data())
    assert reservation.actual_tokens is None and reservation.actual_cost is None
    with pytest.raises(ValidationError):
        reservation.model_copy(update={"state": "settled", "reconciled_at": NOW})
    held = reservation.model_copy(update={"state": "uncertain"})
    assert held.actual_model_calls is None
    settled = reservation.model_copy(update={
        "state": "settled", "reconciled_at": NOW,
        "actual_model_calls": 1, "actual_tokens": 40,
    })
    assert settled.actual_cost is None
    with pytest.raises(ValidationError):
        settled.model_copy(update={"reserved_cost": Decimal(1), "currency": "USD"})


def test_run_persists_the_selected_policy_version_and_limits_provider_names():
    run = Run(
        run_id=entity_id("run"), owner_id=entity_id("user"), project_id=entity_id("project"),
        root_task_id=entity_id("task"), policy_version="mvp_policy_v1", provider="deepseek",
        provider_config_version="v1", active_deadline_seconds=60, wall_deadline_at=NOW,
        root_ledger_id=entity_id("ledger"),
        budget=domain.BudgetRequest(max_model_calls=1, max_tokens=100),
    )
    assert Run.model_validate_json(run.model_dump_json()).policy_version == "mvp_policy_v1"
    with pytest.raises(ValidationError):
        run.model_copy(update={"provider": "unapproved"})


def message_data() -> dict:
    return {
        "message_id": entity_id("message"), "run_id": entity_id("run"),
        "channel_id": entity_id("channel"), "sender_id": entity_id("agent"),
        "recipient_ids": (entity_id("user"),), "sender_kind": "agent", "type": "status",
        "correlation_id": None, "reply_to": None, "task_id": entity_id("task"),
        "created_at": NOW, "channel_sequence": 1, "body": "Ready for review.",
        "artifact_ids": (entity_id("artifact"),),
    }


def test_message_round_trip_preserves_the_entire_sealed_envelope():
    message = Message(**message_data())
    encoded = json.loads(message.model_dump_json())
    assert set(encoded) == {
        "schema_version", "message_id", "run_id", "channel_id", "sender_id",
        "recipient_ids", "sender_kind", "type", "correlation_id", "reply_to", "task_id",
        "created_at", "channel_sequence", "body", "artifact_ids", "expires_at", "hop_count",
    }
    assert encoded["reply_to"] is None and encoded["correlation_id"] is None
    assert Message.model_validate_json(message.model_dump_json()) == message


@pytest.mark.parametrize("changes", [
    {"sender_kind": "system"}, {"type": "system_event"}, {"type": "human_request"},
    {"recipient_ids": ()}, {"recipient_ids": (entity_id("user"),) * 2},
    {"artifact_ids": (entity_id("artifact"),) * 2}, {"expires_at": NOW},
    {"channel_sequence": 0}, {"channel_sequence": "1"}, {"hop_count": True},
    {"reply_to": entity_id("message")}, {"grant_id": entity_id("grant")},
])
def test_message_rejects_inconsistent_identity_delivery_and_extra_authority(changes):
    with pytest.raises(ValidationError):
        Message(**{**message_data(), **changes})


def snapshot_data() -> domain.SnapshotRef:
    return domain.SnapshotRef(
        snapshot_id=entity_id("snapshot"), content_hash=HASH, revision="baseline_v1",
    )


def check_data() -> dict:
    return {
        "operation_id": derive_operation_id(entity_id("attempt"), 0, 0),
        "ok": True, "error_code": None, "stdout": "1 passed", "stderr": "",
        "exit_code": 0, "timed_out": False, "duration_ms": 21,
        "checked_snapshot": snapshot_data(),
    }


def handoff_data() -> dict:
    return {
        "handoff_id": entity_id("handoff"), "run_id": entity_id("run"),
        "task_id": entity_id("task"), "attempt_id": entity_id("attempt"), "generation": 3,
        "summary": "The candidate is ready for independent acceptance.",
        "artifact_refs": (domain.ArtifactRef(artifact_id=entity_id("artifact"), content_hash=HASH),),
        "base_snapshot": snapshot_data(), "changed_files": ("notes/result.md",),
        "checks": (CheckEvidence(**check_data()),), "unresolved_issues": (),
        "worker_exit_reason": "completed", "proposed_next_action": "Review the candidate.",
    }


def test_handoff_keeps_artifact_hash_snapshot_and_actual_check_evidence():
    handoff = HandoffResult(**handoff_data())
    restored = HandoffResult.model_validate_json(handoff.model_dump_json())
    assert restored == handoff
    assert restored.artifact_refs[0].artifact_id == entity_id("artifact")
    assert restored.artifact_refs[0].content_hash == HASH
    assert restored.checks[0].exit_code == 0
    assert restored.checks[0].checked_snapshot == snapshot_data()
    assert restored.worker_exit_reason == "completed"
    assert "state" not in type(restored).model_fields
    encoded = json.loads(handoff.model_dump_json())
    del encoded["artifact_refs"][0]["content_hash"]
    with pytest.raises(ValidationError):
        HandoffResult.model_validate_json(json.dumps(encoded))


@pytest.mark.parametrize("mutation", ["duplicate_artifact", "duplicate_check", "path", "extra_check"])
def test_handoff_rejects_conflicting_evidence_and_unsafe_paths(mutation):
    data = handoff_data()
    if mutation == "duplicate_artifact":
        data["artifact_refs"] *= 2
    elif mutation == "duplicate_check":
        data["checks"] *= 2
    elif mutation == "path":
        data["changed_files"] = ("../outside.md",)
    else:
        encoded = json.loads(HandoffResult(**data).model_dump_json())
        encoded["checks"][0]["claimed_pass"] = True
        with pytest.raises(ValidationError):
            HandoffResult.model_validate_json(json.dumps(encoded))
        return
    with pytest.raises(ValidationError):
        HandoffResult(**data)


def test_unavailable_operation_measurements_remain_null():
    observation = OperationObservation(
        operation_id=derive_operation_id(entity_id("attempt"), 0, 0), ok=False,
        error_code="result_unavailable", stdout=None, stderr=None, exit_code=None,
        timed_out=None, duration_ms=None,
    )
    data = json.loads(observation.model_dump_json())
    assert all(data[field] is None for field in ("stdout", "stderr", "exit_code", "timed_out", "duration_ms"))


@pytest.mark.parametrize("changes", [
    {"ok": True, "timed_out": True}, {"ok": True, "exit_code": 2},
    {"ok": True, "error_code": "failed"}, {"exit_code": False}, {"duration_ms": -1},
])
def test_check_results_reject_coercion_and_false_success(changes):
    with pytest.raises(ValidationError):
        CheckEvidence(**{**check_data(), **changes})


def execution_request() -> ExecutionRequest:
    arguments = FileReadArgs(path="notes/input.txt")
    canonical = json.dumps(
        {"tool_name": "fs.read", "arguments": arguments.model_dump(mode="json")},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False,
    ).encode("ascii")
    return ExecutionRequest(
        identity=OperationIdentity(
            operation_id=derive_operation_id(entity_id("attempt"), 0, 0),
            attempt_id=entity_id("attempt"), turn_index=0, command_index=0,
            arguments_hash=hashlib.sha256(canonical).hexdigest(),
        ),
        fence=ExecutionFence(task_id=entity_id("task"), attempt_id=entity_id("attempt"), generation=2),
        run_id=entity_id("run"), session_id=entity_id("session"), grant_id=entity_id("grant"),
        tool_name="fs.read", arguments=arguments, snapshot=snapshot_data(),
        deadline_at=NOW + timedelta(minutes=1), timeout_seconds=10,
        max_output_bytes=4096, max_workspace_bytes=8192,
    )


def test_execution_contract_binds_typed_arguments_to_stable_operation_and_fence():
    request = execution_request()
    assert isinstance(request.arguments, FileReadArgs)
    assert request.arguments.path == "notes/input.txt"
    with pytest.raises(ValidationError):
        request.identity.model_copy(update={"turn_index": 1})
    changed = {field: getattr(request, field) for field in type(request).model_fields}
    changed["arguments"] = FileReadArgs(path="notes/other.txt")
    with pytest.raises(ValidationError):
        ExecutionRequest(**changed)
    changed["arguments"] = request.arguments
    changed["fence"] = request.fence.model_copy(update={"attempt_id": entity_id("attempt", 2)})
    with pytest.raises(ValidationError):
        ExecutionRequest(**changed)


def test_execution_cannot_accept_raw_or_unvalidated_model_arguments():
    request = execution_request()
    data = {field: getattr(request, field) for field in type(request).model_fields}
    for arguments in ({"path": "notes/input.txt"}, FileReadArgs.model_construct(path="../escape")):
        with pytest.raises(ValidationError):
            ExecutionRequest(**{**data, "arguments": arguments})


def test_outbox_generation_cannot_disagree_with_its_execution_payload():
    request = execution_request()
    item = OutboxItem(
        dispatch_id=entity_id("dispatch"), event_id=entity_id("event"),
        operation_id=request.identity.operation_id, originating_attempt_id=entity_id("attempt"),
        generation=2, destination_id=entity_id("host"), kind="execute", payload=request,
    )
    assert item.payload.fence.generation == item.generation
    claimed = item.model_copy(update={
        "state": "claimed", "claim_owner": entity_id("host"),
        "claim_expires_at": NOW + timedelta(minutes=1), "claim_revision": 1,
    })
    assert isinstance(claimed.payload.arguments, FileReadArgs)
    assert claimed.payload.identity == item.payload.identity
    assert item.state == "pending" and claimed.state == "claimed"
    data = {field: getattr(item, field) for field in type(item).model_fields}
    with pytest.raises(ValidationError):
        OutboxItem(**{**data, "generation": 1})


def test_job_cleanup_records_old_generation_without_claiming_unknown_work_stopped():
    old_fence = ExecutionFence(task_id=entity_id("task"), attempt_id=entity_id("attempt"), generation=1)
    job = JobObservation(
        job_id=entity_id("job"), operation_id=derive_operation_id(entity_id("attempt"), 0, 0),
        fence=old_fence, state="unknown", termination_confirmed=False, observed_at=NOW, result=None,
    )
    assert job.fence.generation == 1 and not job.termination_confirmed
    with pytest.raises(ValidationError):
        job.model_copy(update={"termination_confirmed": True})
    with pytest.raises(ValidationError):
        job.model_copy(update={"state": "ended"})


def test_provider_contract_requires_request_attribution_without_credentials_or_urls():
    usage = Usage(**usage_data())
    request = ProviderRequest(
        request_id=usage.request_id, request_attempt_index=0, run_id=usage.run_id,
        session_id=usage.session_id, fence=ExecutionFence(
            task_id=usage.task_id, attempt_id=usage.attempt_id, generation=usage.generation,
        ), reservation_id=usage.reservation_id, provider="deepseek", provider_config_version="v1",
        model="configured-model", prompt="Return a proposal.", max_output_tokens=100, deadline_at=NOW,
    )
    response = ProviderResponse(request_id=request.request_id, request_attempt_index=0,
                                output_text="{}", usage=usage)
    assert response.usage.actual_cost is None
    with pytest.raises(ValidationError):
        response.model_copy(update={"request_attempt_index": 1})
    with pytest.raises(ValidationError):
        request.model_copy(update={"base_url": "not a configured reference"})
    failure = ProviderFailure(
        request_id=request.request_id, request_attempt_index=0, error_code="transport_error",
        retryable=True, safe_summary="The request did not return a result.",
        usage=usage.model_copy(update={"error_code": "transport_error"}),
    )
    assert failure.usage.total_tokens is None
    with pytest.raises(ValidationError):
        failure.model_copy(update={"error_code": "other_error"})


def test_private_states_are_not_public_contract_exports():
    from macp import contracts

    for name in ("SessionState", "ReservationState", "_SessionState", "_ReservationState"):
        assert name not in contracts.__all__
        assert not hasattr(contracts, name)
    for name in ("StoragePort", "StorageTransaction", "ExecutorPort", "ProviderPort"):
        assert getattr(contracts, name)._is_protocol


def test_tool_reference_semantics_are_explicit_and_precede_authorization(context):
    class ArtifactReadArgs(ModelProposal):
        artifact_id: domain.ArtifactId

    authorization_calls = []
    ctx = replace(
        context, tool_argument_models={"artifact.read": ArtifactReadArgs},
        tool_reference_validators={
            "artifact.read": lambda arguments, known_ids: arguments.artifact_id in known_ids,
        },
        authorize=lambda decision: authorization_calls.append(decision) or True,
    )
    data = {"kind": "call_tool", "args": {
        "tool_name": "artifact.read", "arguments": {"artifact_id": entity_id("artifact", 99)},
    }}
    with pytest.raises(InvalidDecisionError):
        parse(data, ctx)
    assert authorization_calls == []
    data["args"]["arguments"]["artifact_id"] = entity_id("artifact")
    assert parse(data, ctx).args.arguments.artifact_id == entity_id("artifact")
    assert len(authorization_calls) == 1


@pytest.mark.parametrize("validation_result", [False, None, 1, "true"])
def test_tool_reference_validation_requires_explicit_success(validation_result, context):
    ctx = replace(context, tool_reference_validators={"fs.read": lambda *_: validation_result})
    with pytest.raises(InvalidDecisionError):
        parse(decision_data("call_tool"), ctx)


def test_tool_reference_validation_exception_fails_closed(context):
    def unavailable(_arguments, _known_ids):
        raise RuntimeError("The reference registry is unavailable.")

    with pytest.raises(InvalidDecisionError):
        parse(decision_data("call_tool"), replace(
            context, tool_reference_validators={"fs.read": unavailable},
        ))


@pytest.mark.parametrize("container", [list[RelativePath], set[RelativePath], frozenset[RelativePath]])
def test_tool_arguments_cannot_contain_mutable_or_unordered_collections(container, context):
    class MutableArgs(ModelProposal):
        files: container

    ctx = replace(context, tool_argument_models={"fs.read": MutableArgs})
    data = decision_data("call_tool")
    data["args"]["arguments"] = {"files": ["notes/input.txt"]}
    with pytest.raises(InvalidDecisionError):
        parse(data, ctx)


def test_nested_tool_arguments_are_checked_recursively_for_immutable_values(context):
    class InnerArgs(ModelProposal):
        files: list[RelativePath]

    class NestedArgs(ModelProposal):
        selection: InnerArgs

    ctx = replace(context, tool_argument_models={"fs.read": NestedArgs})
    data = decision_data("call_tool")
    data["args"]["arguments"] = {"selection": {"files": ["notes/input.txt"]}}
    with pytest.raises(InvalidDecisionError):
        parse(data, ctx)


def test_tool_arguments_reject_open_mappings_and_allow_immutable_tuples(context):
    class OpenArgs(ModelProposal):
        files: dict[str, str]

    data = decision_data("call_tool")
    data["args"]["arguments"] = {"files": {"entry": "notes/input.txt"}}
    with pytest.raises(InvalidDecisionError):
        parse(data, replace(context, tool_argument_models={"fs.read": OpenArgs}))

    class TupleArgs(ModelProposal):
        files: tuple[RelativePath, ...]

    data["args"]["arguments"] = {"files": ["notes/input.txt"]}
    decision = parse(data, replace(context, tool_argument_models={"fs.read": TupleArgs}))
    assert decision.args.arguments.files == ("notes/input.txt",)


def test_measured_zero_usage_is_distinct_from_unavailable_usage():
    usage = Usage(**usage_data(), usage_source="provider", input_tokens=0,
                  output_tokens=0, total_tokens=0, actual_cost=Decimal(0), currency="USD")
    assert usage.total_tokens == 0 and usage.actual_cost == Decimal(0)
    assert Usage(**usage_data()).total_tokens is None
