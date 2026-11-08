"""Validate model proposals without granting authority or executing effects."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, Literal, TypeAlias, TypeVar, cast

from pydantic import (
    BaseModel,
    Field,
    PrivateAttr,
    SerializeAsAny,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from macp.contracts.domain import (
    AgentId,
    ArtifactId,
    BoundedText,
    BudgetRequest,
    ChannelId,
    CorrelationId,
    HostRecord,
    MessageId,
    ModelProposal,
    NonEmptyText,
    OperationId,
    PositiveInt,
    PrincipalId,
    ProfileId,
    ProposalId,
    RelativePath,
    ScopeRequest,
    TaskId,
    TaskSpec,
    UtcDateTime,
    VersionId,
)

DecisionKind: TypeAlias = Literal[
    "spawn_subagent",
    "list_peers",
    "propose_assignment",
    "accept_assignment",
    "reject_assignment",
    "send_message",
    "wait_for",
    "call_tool",
    "publish_artifact",
    "submit_handoff",
    "request_approval",
    "ask_human",
    "report_result",
    "cancel_child",
]

AgentMessageType: TypeAlias = Literal[
    "task_proposal",
    "task_accept",
    "task_reject",
    "help_request",
    "help_reply",
    "artifact_handoff",
    "review_feedback",
    "status",
]


class ListPeersArgs(ModelProposal):
    required_capability: NonEmptyText
    channel_id: ChannelId | None


class ProposeAssignmentArgs(ModelProposal):
    peer_id: AgentId
    task_spec: TaskSpec
    result_contract: Annotated[tuple[NonEmptyText, ...], Field(min_length=1)]
    expires_at: UtcDateTime


class AcceptAssignmentArgs(ModelProposal):
    proposal_id: ProposalId
    allocation: BudgetRequest


class RejectAssignmentArgs(ModelProposal):
    proposal_id: ProposalId
    reason: NonEmptyText


class SendMessageArgs(ModelProposal):
    channel_id: ChannelId
    recipient_ids: Annotated[tuple[PrincipalId, ...], Field(min_length=1)]
    message_type: AgentMessageType
    body: BoundedText
    correlation_id: CorrelationId | None
    reply_to: MessageId | None
    artifact_ids: tuple[ArtifactId, ...]

    @model_validator(mode="after")
    def unique_references(self) -> SendMessageArgs:
        _require_unique(self.recipient_ids, "recipient_ids")
        _require_unique(self.artifact_ids, "artifact_ids")
        return self


class WaitForArgs(ModelProposal):
    task_ids: tuple[TaskId, ...]
    correlation_id: CorrelationId | None
    mode: Literal["all", "any"]
    deadline_seconds: PositiveInt

    @model_validator(mode="after")
    def exactly_one_target(self) -> WaitForArgs:
        if bool(self.task_ids) == (self.correlation_id is not None):
            raise ValueError("Provide task_ids or correlation_id, but not both.")
        _require_unique(self.task_ids, "task_ids")
        return self


_ToolProposalT = TypeVar("_ToolProposalT", bound="_ContextualToolProposal")


class _ContextualToolProposal(ModelProposal):
    """Retain host validation state privately for checked immutable copies.

    The context is neither serialized nor part of value equality. It is retained
    by reference so copies consult the live host registries and authorization,
    including deep copies. Structural-only storage contexts cannot authorize a
    copy; they must be admitted again through a complete host DecisionContext.
    """

    _decision_context: DecisionContext | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def retain_host_context(self, info: ValidationInfo) -> _ContextualToolProposal:
        if isinstance(info.context, DecisionContext):
            self._decision_context = info.context
        return self

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, _ContextualToolProposal) or type(self) is not type(
            other
        ):
            return NotImplemented
        return self.__pydantic_extra__ == other.__pydantic_extra__ and all(
            getattr(self, name) == getattr(other, name)
            for name in type(self).model_fields
        )

    def __deepcopy__(  # noqa: PYI019 - Retain Python 3.10 compatibility without typing.Self.
        self: _ToolProposalT, memo: dict[int, Any] | None = None
    ) -> _ToolProposalT:
        memo = {} if memo is None else memo
        context = self._decision_context
        if context is not None:
            memo[id(context)] = context
        return super().__deepcopy__(memo)

    def model_copy(  # noqa: PYI019 - Retain Python 3.10 compatibility without typing.Self.
        self: _ToolProposalT,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> _ToolProposalT:
        """Revalidate public values and repeat current policy/authority checks."""
        context = _validate_decision_context(self._decision_context)
        values = {name: getattr(self, name) for name in type(self).model_fields}
        if update is not None:
            values.update(update)
        if deep:
            values = deepcopy(values, memo={id(context): context})
        if isinstance(self, CallToolArgs):
            copied = CallToolDecision.model_validate(
                {"kind": "call_tool", "args": values}, strict=True, context=context
            )
        else:
            copied = CallToolDecision.model_validate(
                values, strict=True, context=context
            )
        _validate_registries(copied, context)
        _authorize_decision(copied, context)
        return cast(
            _ToolProposalT, copied.args if isinstance(self, CallToolArgs) else copied
        )


class CallToolArgs(_ContextualToolProposal):
    tool_name: NonEmptyText
    arguments: SerializeAsAny[ModelProposal]

    @field_validator("arguments", mode="plain")
    @classmethod
    def registered_arguments(cls, value: object, info: ValidationInfo) -> ModelProposal:
        context = info.context
        if not isinstance(context, DecisionContext):
            raise ValueError("A host tool-schema registry is required.")  # noqa: TRY004 - Pydantic must wrap validation errors.
        tool_name = info.data.get("tool_name")
        argument_model = context.tool_argument_models.get(tool_name)
        if argument_model is None:
            raise ValueError("The tool name is not registered.")
        if not isinstance(argument_model, type) or not issubclass(
            argument_model, ModelProposal
        ):
            raise ValueError(  # noqa: TRY004 - Pydantic must wrap validation errors.
                "The tool argument schema must be a ModelProposal subclass."
            )
        config = argument_model.model_config
        if (
            config.get("strict") is not True
            or config.get("extra") != "forbid"
            or config.get("frozen") is not True
            or config.get("revalidate_instances") != "always"
        ):
            raise ValueError(
                "Tool schemas must be strict, frozen, closed, and revalidated."
            )
        _validate_tool_schema(argument_model.model_json_schema())
        if info.mode == "json":
            if not isinstance(value, dict):
                raise ValueError("Tool arguments must be a JSON object.")
            # JSON arrays may represent tuples; Python copies must remain strict.
            arguments = argument_model.model_validate_json(
                json.dumps(value, allow_nan=False), strict=True, context=context
            )
        else:
            if isinstance(value, BaseModel) and type(value) is not argument_model:
                raise ValueError("Tool arguments must use the exact registered schema.")
            if not isinstance(value, (dict, argument_model)):
                raise ValueError(
                    "Tool arguments must be typed values or a field mapping."
                )
            arguments = argument_model.model_validate(
                value, strict=True, context=context
            )
        validate_immutable_tool_arguments(arguments)
        validator = context.tool_reference_validators.get(tool_name)
        if not callable(validator):
            raise ValueError("The tool requires an explicit host reference validator.")  # noqa: TRY004 - Pydantic must wrap validation errors.
        try:
            references_valid = validator(arguments, context.known_reference_ids)
        except Exception as exc:
            raise ValueError(
                "Tool argument references could not be validated."
            ) from exc
        if references_valid is not True:
            raise ValueError("Tool argument references are invalid or unknown.")
        return arguments


class RequestedAclEntry(ModelProposal):
    principal_id: PrincipalId
    rights: Annotated[tuple[Literal["read", "share"], ...], Field(min_length=1)]

    @model_validator(mode="after")
    def unique_rights(self) -> RequestedAclEntry:
        _require_unique(self.rights, "rights")
        return self


class PublishArtifactArgs(ModelProposal):
    relative_path: RelativePath | None
    text: BoundedText | None
    artifact_kind: Literal["markdown", "text", "patch"]
    base_revision: NonEmptyText | None
    requested_acl: tuple[RequestedAclEntry, ...]

    @model_validator(mode="after")
    def exactly_one_source(self) -> PublishArtifactArgs:
        if (self.relative_path is None) == (self.text is None):
            raise ValueError("Provide relative_path or text, but not both.")
        principals = tuple(entry.principal_id for entry in self.requested_acl)
        _require_unique(principals, "requested_acl principal IDs")
        return self


class SubmitHandoffArgs(ModelProposal):
    target_task_id: TaskId
    target_agent_id: AgentId
    artifact_ids: tuple[ArtifactId, ...]
    check_operation_ids: tuple[OperationId, ...]
    summary: NonEmptyText
    unresolved_issues: tuple[BoundedText, ...]
    proposed_next_action: NonEmptyText

    @model_validator(mode="after")
    def unique_evidence(self) -> SubmitHandoffArgs:
        _require_unique(self.artifact_ids, "artifact_ids")
        _require_unique(self.check_operation_ids, "check_operation_ids")
        return self


class RequestApprovalArgs(ModelProposal):
    pending_operation_id: OperationId
    question: NonEmptyText
    requested_scope: ScopeRequest


class AskHumanArgs(ModelProposal):
    question: NonEmptyText
    answer_contract: NonEmptyText
    deadline_seconds: PositiveInt


class ReportResultArgs(ModelProposal):
    artifact_ids: tuple[ArtifactId, ...]
    check_operation_ids: tuple[OperationId, ...]
    summary: NonEmptyText
    claimed_outcome: Literal["completed", "partial", "failed"]
    remaining_issues: tuple[BoundedText, ...]

    @model_validator(mode="after")
    def unique_evidence(self) -> ReportResultArgs:
        _require_unique(self.artifact_ids, "artifact_ids")
        _require_unique(self.check_operation_ids, "check_operation_ids")
        return self


class CancelChildArgs(ModelProposal):
    task_id: TaskId
    reason: NonEmptyText


class SpawnSubagentDecision(ModelProposal):
    kind: Literal["spawn_subagent"]
    args: TaskSpec


class ListPeersDecision(ModelProposal):
    kind: Literal["list_peers"]
    args: ListPeersArgs


class ProposeAssignmentDecision(ModelProposal):
    kind: Literal["propose_assignment"]
    args: ProposeAssignmentArgs


class AcceptAssignmentDecision(ModelProposal):
    kind: Literal["accept_assignment"]
    args: AcceptAssignmentArgs


class RejectAssignmentDecision(ModelProposal):
    kind: Literal["reject_assignment"]
    args: RejectAssignmentArgs


class SendMessageDecision(ModelProposal):
    kind: Literal["send_message"]
    args: SendMessageArgs


class WaitForDecision(ModelProposal):
    kind: Literal["wait_for"]
    args: WaitForArgs


class CallToolDecision(_ContextualToolProposal):
    kind: Literal["call_tool"]
    args: CallToolArgs


class PublishArtifactDecision(ModelProposal):
    kind: Literal["publish_artifact"]
    args: PublishArtifactArgs


class SubmitHandoffDecision(ModelProposal):
    kind: Literal["submit_handoff"]
    args: SubmitHandoffArgs


class RequestApprovalDecision(ModelProposal):
    kind: Literal["request_approval"]
    args: RequestApprovalArgs


class AskHumanDecision(ModelProposal):
    kind: Literal["ask_human"]
    args: AskHumanArgs


class ReportResultDecision(ModelProposal):
    kind: Literal["report_result"]
    args: ReportResultArgs


class CancelChildDecision(ModelProposal):
    kind: Literal["cancel_child"]
    args: CancelChildArgs


TurnDecision: TypeAlias = Annotated[
    SpawnSubagentDecision
    | ListPeersDecision
    | ProposeAssignmentDecision
    | AcceptAssignmentDecision
    | RejectAssignmentDecision
    | SendMessageDecision
    | WaitForDecision
    | CallToolDecision
    | PublishArtifactDecision
    | SubmitHandoffDecision
    | RequestApprovalDecision
    | AskHumanDecision
    | ReportResultDecision
    | CancelChildDecision,
    Field(discriminator="kind"),
]


class OperationPolicy(HostRecord):
    """Versioned host configuration; a model cannot enable an operation."""

    version: VersionId
    enabled_operations: tuple[DecisionKind, ...]

    @model_validator(mode="after")
    def unique_operations(self) -> OperationPolicy:
        _require_unique(self.enabled_operations, "enabled_operations")
        return self


@dataclass(frozen=True)
class DecisionContext:
    """Host registries and current authorization checks, never model inputs.

    Known references may span denied scopes: existence and authorization have
    separate errors. Every tool has an explicit reference validator, including
    tools without identity arguments. Recheck authority before dispatch.
    """

    policy: OperationPolicy
    run_policy_version: str
    known_profile_ids: frozenset[str]
    known_reference_ids: frozenset[str]
    known_capabilities: frozenset[str]
    tool_argument_models: Mapping[str, type[ModelProposal]]
    tool_reference_validators: Mapping[
        str, Callable[[ModelProposal, frozenset[str]], bool]
    ]
    authorize: Callable[[TurnDecision], bool] | None


class DecisionError(ValueError):
    """A rejected proposal has no execution side effect."""

    code: str


class InvalidDecisionError(DecisionError):
    code = "invalid_decision"


class UnsupportedOperationError(DecisionError):
    code = "unsupported_operation"


class UnauthorizedDecisionError(DecisionError):
    code = "unauthorized"


def validate_immutable_tool_arguments(arguments: ModelProposal) -> None:
    """Require deeply immutable typed values before authorization or execution.

    Model freezing alone does not freeze lists or other contained collections.
    Only closed, strict, frozen nested models, tuples, and immutable scalars are
    accepted. Dynamic registries must not return arbitrary object instances.
    """
    if not isinstance(arguments, ModelProposal) or type(arguments) is ModelProposal:
        raise ValueError("A concrete typed tool argument model is required.")

    def check(value: object) -> None:
        if isinstance(value, BaseModel):
            config = type(value).model_config
            if (
                config.get("strict") is not True
                or config.get("extra") != "forbid"
                or config.get("frozen") is not True
                or config.get("revalidate_instances") != "always"
            ):
                raise ValueError(
                    "Nested tool models must be strict, frozen, and closed."
                )
            for name in type(value).model_fields:
                check(getattr(value, name))
        elif isinstance(value, tuple):
            for item in value:
                check(item)
        elif isinstance(value, Enum):
            check(value.value)
        elif isinstance(value, datetime):
            if value.tzinfo is None or value.utcoffset() != timedelta(0):
                raise ValueError(
                    "Tool argument datetimes must have an explicit UTC offset."
                )
        elif isinstance(value, Decimal):
            if not value.is_finite():
                raise ValueError("Tool argument amounts must be finite.")
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError("Tool argument numbers must be finite.")
        elif value is None or isinstance(value, (str, bool, int)):
            return
        else:
            raise ValueError("Tool arguments cannot contain mutable or untyped values.")

    check(arguments)


def _validate_tool_schema(schema: dict[str, object]) -> None:
    """Reject untyped or open nested objects in registered model tool schemas."""
    structural_keys = {"type", "$ref", "anyOf", "oneOf", "allOf", "const", "enum"}
    if not structural_keys.intersection(schema):
        raise ValueError("Every tool argument must have a declared type.")
    if (
        schema.get("type") == "object"
        and schema.get("additionalProperties") is not False
    ):
        raise ValueError("Every tool argument object must reject extra fields.")
    for key in ("properties", "$defs"):
        children = schema.get(key, {})
        if isinstance(children, dict):
            for child in children.values():
                if not isinstance(child, dict):
                    raise ValueError("Tool argument schemas must be typed objects.")  # noqa: TRY004 - Called inside Pydantic validation.
                _validate_tool_schema(child)
    for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
        children = schema.get(key, [])
        if isinstance(children, list):
            for child in children:
                if not isinstance(child, dict):
                    raise ValueError("Tool argument schemas must be typed objects.")  # noqa: TRY004 - Called inside Pydantic validation.
                _validate_tool_schema(child)
    items = schema.get("items")
    if isinstance(items, dict):
        _validate_tool_schema(items)


def _require_unique(values: tuple[str, ...], field: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"Duplicate values are not allowed in {field}.")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object keys are not allowed.")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"Non-finite JSON constant is not allowed: {value}.")


def _check_json(raw_json: str) -> None:
    if not isinstance(raw_json, str):
        raise ValueError("A decision or policy must be supplied as JSON text.")  # noqa: TRY004 - Preserve the ValueError parser boundary.
    value = json.loads(
        raw_json, object_pairs_hook=_unique_object, parse_constant=_reject_constant
    )
    if not isinstance(value, dict):
        raise ValueError("The JSON document must be an object.")  # noqa: TRY004 - Preserve the ValueError parser boundary.


def load_operation_policy(path: str | Path) -> OperationPolicy:
    """Read an explicitly selected local policy without environment discovery."""
    try:
        raw_json = Path(path).read_text(encoding="utf-8")
        _check_json(raw_json)
        return OperationPolicy.model_validate_json(raw_json, strict=True)
    except (OSError, ValueError, ValidationError, RecursionError) as exc:
        raise InvalidDecisionError(
            "The operation policy is invalid or unavailable."
        ) from exc


def _task_references(spec: TaskSpec) -> tuple[str, ...]:
    return (
        *spec.input_artifact_ids,
        *spec.requested_read_resources,
        *spec.requested_write_resources,
        *spec.requested_channels,
        *spec.depends_on,
    )


def _scope_references(scope: ScopeRequest) -> tuple[str, ...]:
    return (
        *scope.readable_resources,
        *scope.writable_resources,
        *scope.permitted_channels,
    )


def _validate_registries(decision: TurnDecision, context: DecisionContext) -> None:
    references: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()
    profile_id: ProfileId | None = None
    args = decision.args
    if isinstance(decision, SpawnSubagentDecision):
        profile_id = args.profile_id
        references = _task_references(args)
        capabilities = args.requested_capabilities
    elif isinstance(decision, ListPeersDecision):
        references = () if args.channel_id is None else (args.channel_id,)
        capabilities = (args.required_capability,)
    elif isinstance(decision, ProposeAssignmentDecision):
        profile_id = args.task_spec.profile_id
        references = (args.peer_id, *_task_references(args.task_spec))
        capabilities = args.task_spec.requested_capabilities
    elif isinstance(decision, (AcceptAssignmentDecision, RejectAssignmentDecision)):
        references = (args.proposal_id,)
    elif isinstance(decision, SendMessageDecision):
        references = (
            args.channel_id,
            *args.recipient_ids,
            *args.artifact_ids,
            *((args.correlation_id,) if args.correlation_id is not None else ()),
            *((args.reply_to,) if args.reply_to is not None else ()),
        )
    elif isinstance(decision, WaitForDecision):
        references = (
            *args.task_ids,
            *((args.correlation_id,) if args.correlation_id is not None else ()),
        )
    elif isinstance(decision, PublishArtifactDecision):
        references = tuple(entry.principal_id for entry in args.requested_acl)
        if args.base_revision is not None:
            references += (args.base_revision,)
    elif isinstance(decision, SubmitHandoffDecision):
        references = (
            args.target_task_id,
            args.target_agent_id,
            *args.artifact_ids,
            *args.check_operation_ids,
        )
    elif isinstance(decision, RequestApprovalDecision):
        references = (
            args.pending_operation_id,
            *_scope_references(args.requested_scope),
        )
        capabilities = args.requested_scope.tool_capabilities
    elif isinstance(decision, ReportResultDecision):
        references = (*args.artifact_ids, *args.check_operation_ids)
    elif isinstance(decision, CancelChildDecision):
        references = (args.task_id,)
    if profile_id is not None and profile_id not in context.known_profile_ids:
        raise InvalidDecisionError("The requested profile is not registered.")
    if any(reference not in context.known_reference_ids for reference in references):
        raise InvalidDecisionError(
            "A referenced identity or baseline is not registered."
        )
    if any(capability not in context.known_capabilities for capability in capabilities):
        raise InvalidDecisionError("A requested capability is not registered.")


def _validate_decision_context(context: object) -> DecisionContext:
    """Require complete host prerequisites before parsing or copying proposals."""
    if not isinstance(context, DecisionContext) or not callable(context.authorize):
        raise InvalidDecisionError("Host validation and authorization are required.")
    if (
        not isinstance(context.policy, OperationPolicy)
        or not isinstance(context.run_policy_version, str)
        or not isinstance(context.tool_argument_models, Mapping)
        or not isinstance(context.tool_reference_validators, Mapping)
        or any(
            not isinstance(registry, frozenset)
            or any(not isinstance(value, str) for value in registry)
            for registry in (
                context.known_profile_ids,
                context.known_reference_ids,
                context.known_capabilities,
            )
        )
    ):
        raise InvalidDecisionError("All host validation registries must be supplied.")
    if context.run_policy_version != context.policy.version:
        raise InvalidDecisionError(
            "The run and operation policy versions do not match."
        )
    return context


def _authorize_decision(decision: TurnDecision, context: DecisionContext) -> None:
    """Check the pinned policy and current host authority without executing work."""
    if decision.kind not in context.policy.enabled_operations:
        raise UnsupportedOperationError("The operation is disabled by the run policy.")
    try:
        authorized = context.authorize(decision)
    except Exception as exc:
        raise UnauthorizedDecisionError(
            "Host authorization could not be established."
        ) from exc
    if authorized is not True:
        raise UnauthorizedDecisionError(
            "The operation is outside the current authority."
        )


def parse_decision(raw_json: str, *, context: DecisionContext) -> TurnDecision:
    """Validate one proposal; never execute, repair, or change host records.

    The caller persists an accepted proposal before effects and repeats current
    grant, generation, deadline, resource, and cancellation checks at dispatch.
    """
    _validate_decision_context(context)
    try:
        _check_json(raw_json)
        decision = TypeAdapter(TurnDecision).validate_json(
            raw_json, strict=True, context=context
        )
        _validate_registries(decision, context)
    except (ValueError, ValidationError, TypeError, RecursionError) as exc:
        if isinstance(exc, DecisionError):
            raise
        raise InvalidDecisionError(
            "The decision does not match its strict contract."
        ) from exc
    _authorize_decision(decision, context)
    return decision
