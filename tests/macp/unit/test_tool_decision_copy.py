"""Validated tool copies retain live host checks without serializing authority."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from pydantic import TypeAdapter, ValidationError

from macp.contracts.decisions import (
    CallToolArgs,
    CallToolDecision,
    DecisionContext,
    InvalidDecisionError,
    OperationPolicy,
    TurnDecision,
    UnauthorizedDecisionError,
    UnsupportedOperationError,
    parse_decision,
)
from macp.contracts.domain import ModelProposal, RelativePath


class ReadArguments(ModelProposal):
    path: RelativePath


@pytest.fixture
def context() -> DecisionContext:
    return DecisionContext(
        policy=OperationPolicy(
            version="copy_test_v1", enabled_operations=("call_tool",)
        ),
        run_policy_version="copy_test_v1",
        known_profile_ids=frozenset(),
        known_reference_ids=frozenset(),
        known_capabilities=frozenset({"fs.read"}),
        tool_argument_models={"fs.read": ReadArguments},
        tool_reference_validators={"fs.read": lambda _args, _known: True},
        authorize=lambda _decision: True,
    )


def tool_decision(context: DecisionContext):
    return parse_decision(
        json.dumps(
            {
                "kind": "call_tool",
                "args": {
                    "tool_name": "fs.read",
                    "arguments": {"path": "notes/input.txt"},
                },
            }
        ),
        context=context,
    )


@pytest.mark.parametrize("deep", [False, True])
def test_tool_decision_and_argument_copies_validate_without_losing_context(
    context, deep
):
    decision = tool_decision(context)
    copied = decision.model_copy(deep=deep)
    copied_args = decision.args.model_copy(deep=deep)
    assert copied == decision and copied is not decision
    assert copied_args == decision.args and copied_args is not decision.args
    assert type(copied.args.arguments) is ReadArguments
    assert type(copied_args.arguments) is ReadArguments
    assert copied.args.arguments.path == "notes/input.txt"


@pytest.mark.parametrize("deep", [False, True])
def test_tool_copy_accepts_revalidated_argument_updates(context, deep):
    decision = tool_decision(context)
    updated_args = decision.args.model_copy(
        update={"arguments": ReadArguments(path="notes/updated.txt")},
        deep=deep,
    )
    updated = decision.model_copy(update={"args": updated_args}, deep=deep)
    assert updated.args.arguments.path == "notes/updated.txt"
    assert decision.args.arguments.path == "notes/input.txt"


@pytest.mark.parametrize("target", ["decision", "args"])
@pytest.mark.parametrize("deep", [False, True])
def test_tool_copy_validates_mapping_updates_in_python_mode(context, target, deep):
    decision = tool_decision(context)
    values = {"tool_name": "fs.read", "arguments": {"path": "notes/updated.txt"}}
    original = decision if target == "decision" else decision.args
    copied = original.model_copy(
        update={"args": values} if target == "decision" else values,
        deep=deep,
    )
    args = copied.args if target == "decision" else copied
    assert args.arguments.path == "notes/updated.txt"


@pytest.mark.parametrize(
    "arguments",
    [
        {"path": "../escape.txt"},
        {"path": True},
        {"path": "notes/input.txt", "unexpected": True},
        ["notes/input.txt"],
        ReadArguments.model_construct(path="../escape.txt"),
        ReadArguments.model_construct(path=True),
    ],
)
def test_tool_copy_rejects_invalid_or_unchecked_arguments(context, arguments):
    decision = tool_decision(context)
    with pytest.raises(ValidationError):
        decision.args.model_copy(update={"arguments": arguments})
    with pytest.raises(ValidationError):
        decision.model_copy(
            update={
                "args": {
                    "tool_name": "fs.read",
                    "arguments": arguments,
                }
            }
        )


@pytest.mark.parametrize("extra_location", ["fields", "extras"])
def test_tool_copy_rejects_tampered_typed_argument_extras(context, extra_location):
    decision = tool_decision(context)
    arguments = ReadArguments.model_construct(path="notes/input.txt")
    if extra_location == "fields":
        object.__setattr__(arguments, "unexpected", True)
    else:
        object.__setattr__(arguments, "__pydantic_extra__", {"unexpected": True})
    with pytest.raises(ValidationError):
        decision.args.model_copy(update={"arguments": arguments})


@pytest.mark.parametrize("subclass", [False, True])
def test_tool_copy_rejects_a_foreign_registered_argument_type(context, subclass):
    class ForeignArguments(ReadArguments if subclass else ModelProposal):
        path: RelativePath

    with pytest.raises(ValidationError, match="exact registered schema"):
        tool_decision(context).args.model_copy(
            update={
                "arguments": ForeignArguments(path="notes/input.txt"),
            }
        )


def test_tool_copy_preserves_immutable_nested_tuple_arguments(context):
    class Selection(ModelProposal):
        paths: tuple[RelativePath, ...]

    class TupleArguments(ModelProposal):
        selection: Selection

    ctx = replace(context, tool_argument_models={"fs.read": TupleArguments})
    decision = parse_decision(
        json.dumps(
            {
                "kind": "call_tool",
                "args": {
                    "tool_name": "fs.read",
                    "arguments": {"selection": {"paths": ["input.txt"]}},
                },
            }
        ),
        context=ctx,
    )
    copied = decision.model_copy(deep=True)
    assert copied.args.arguments.selection.paths == ("input.txt",)
    assert copied.args.arguments.selection is not decision.args.arguments.selection
    valid = decision.args.model_copy(
        update={
            "arguments": {"selection": {"paths": ("updated.txt",)}},
        }
    )
    assert valid.arguments.selection.paths == ("updated.txt",)
    with pytest.raises(ValidationError):
        decision.args.model_copy(
            update={
                "arguments": {"selection": {"paths": ["updated.txt"]}},
            }
        )


@pytest.mark.parametrize("change", ["removed", "replaced", "mutable"])
def test_tool_copy_rechecks_the_live_tool_schema_registry(context, change):
    decision = tool_decision(context)
    if change == "removed":
        del context.tool_argument_models["fs.read"]
    elif change == "replaced":

        class NewArguments(ModelProposal):
            path: RelativePath

        context.tool_argument_models["fs.read"] = NewArguments
    else:

        class MutableArguments(ModelProposal):
            paths: list[RelativePath]

        context.tool_argument_models["fs.read"] = MutableArguments
    with pytest.raises(ValidationError):
        decision.model_copy(deep=True)
    with pytest.raises(ValidationError):
        decision.args.model_copy()


@pytest.mark.parametrize("result", [False, None, 1, "true"])
def test_tool_copy_rechecks_live_reference_validation(context, result):
    decision = tool_decision(context)
    context.tool_reference_validators["fs.read"] = lambda _args, _known: result
    with pytest.raises(ValidationError, match="references are invalid"):
        decision.model_copy()
    with pytest.raises(ValidationError, match="references are invalid"):
        decision.args.model_copy(deep=True)


@pytest.mark.parametrize("missing", [False, True])
def test_tool_copy_fails_closed_when_reference_validation_is_unavailable(
    context, missing
):
    decision = tool_decision(context)

    def unavailable(_args, _known):
        raise RuntimeError("The reference store is unavailable.")

    if missing:
        del context.tool_reference_validators["fs.read"]
    else:
        context.tool_reference_validators["fs.read"] = unavailable
    with pytest.raises(ValidationError):
        decision.model_copy()


def test_tool_copy_rechecks_authority_for_updated_arguments(context):
    observed = []

    def authorize(decision):
        observed.append(decision.args.arguments.path)
        return decision.args.arguments.path == "notes/input.txt"

    decision = tool_decision(replace(context, authorize=authorize))
    assert decision.model_copy().args.arguments.path == "notes/input.txt"
    with pytest.raises(UnauthorizedDecisionError):
        decision.args.model_copy(
            update={"arguments": ReadArguments(path="forbidden.txt")}
        )
    assert observed == ["notes/input.txt", "notes/input.txt", "forbidden.txt"]


@pytest.mark.parametrize("result", [False, None, 1, "true", "raises"])
def test_tool_copy_rechecks_revoked_or_unavailable_authority(context, result):
    authority = [True]

    def authorize(_decision):
        if authority[0] == "raises":
            raise RuntimeError("The authorization store is unavailable.")
        return authority[0]

    decision = tool_decision(replace(context, authorize=authorize))
    authority[0] = result
    with pytest.raises(UnauthorizedDecisionError):
        decision.model_copy(deep=True)
    with pytest.raises(UnauthorizedDecisionError):
        decision.args.model_copy()


@pytest.mark.parametrize("mismatched_version", [False, True])
def test_tool_copy_rechecks_current_pinned_policy(context, mismatched_version):
    decision = tool_decision(context)
    policy = OperationPolicy(
        version="different_v1" if mismatched_version else context.policy.version,
        enabled_operations=(),
    )
    object.__setattr__(context, "policy", policy)
    expected = InvalidDecisionError if mismatched_version else UnsupportedOperationError
    with pytest.raises(expected):
        decision.model_copy()


@pytest.mark.parametrize("target", ["decision", "args"])
def test_structural_only_context_cannot_authorize_a_tool_copy(context, target):
    source = tool_decision(context).model_dump_json()
    structural = TypeAdapter(TurnDecision).validate_json(
        source,
        strict=True,
        context=replace(context, authorize=None),
    )
    original = structural if target == "decision" else structural.args
    with pytest.raises(InvalidDecisionError, match="authorization are required"):
        original.model_copy()


def test_unchecked_tool_construct_cannot_supply_missing_copy_authority():
    args = CallToolArgs.model_construct(
        tool_name="fs.read",
        arguments=ReadArguments(path="input.txt"),
    )
    decision = CallToolDecision.model_construct(kind="call_tool", args=args)
    for original in (decision, args):
        with pytest.raises(InvalidDecisionError):
            original.model_copy()


@pytest.mark.parametrize("location", ["decision", "args", "arguments"])
def test_model_output_cannot_inject_private_copy_context(context, location):
    decision = tool_decision(context)
    values = decision.model_dump(mode="json")
    target = values if location == "decision" else values["args"]
    if location == "arguments":
        target = target["arguments"]
    target["_decision_context"] = {"authorize": True}
    with pytest.raises(InvalidDecisionError):
        parse_decision(json.dumps(values), context=context)
    with pytest.raises(ValidationError):
        decision.model_copy(update={"_decision_context": context})
    with pytest.raises(ValidationError):
        decision.args.model_copy(update={"_decision_context": context})


def test_tool_context_is_private_and_does_not_change_value_equality(context):
    decision = tool_decision(context)
    other = tool_decision(replace(context, authorize=lambda _decision: True))
    assert decision == other
    assert decision.args == other.args
    assert hash(decision) == hash(other)
    assert decision.model_dump() == {
        "kind": "call_tool",
        "args": {"tool_name": "fs.read", "arguments": {"path": "notes/input.txt"}},
    }
    for serialized in (
        decision.model_dump_json(),
        decision.args.model_dump_json(),
        json.dumps(type(decision).model_json_schema()),
    ):
        assert "_decision_context" not in serialized
        assert "authorize" not in serialized


def test_deep_copy_never_clones_incoming_or_retained_host_context(context):
    class HostRegistry(dict):
        def __deepcopy__(self, _memo):
            raise AssertionError("Host registries must never be copied.")

    ctx = replace(
        context, tool_argument_models=HostRegistry({"fs.read": ReadArguments})
    )
    decision = tool_decision(ctx)
    other = tool_decision(
        replace(
            context,
            tool_argument_models=HostRegistry({"fs.read": ReadArguments}),
        )
    )
    copied = decision.model_copy(update={"args": other.args}, deep=True)
    assert copied == decision
    ctx.tool_reference_validators["fs.read"] = lambda _args, _known: False
    with pytest.raises(ValidationError):
        copied.model_copy()


def test_context_free_argument_models_keep_their_copy_contract():
    arguments = ReadArguments(path="input.txt")
    assert arguments.model_copy(deep=True) == arguments
    assert arguments.model_copy(update={"path": "updated.txt"}).path == "updated.txt"
    with pytest.raises(ValidationError):
        arguments.model_copy(update={"path": "../escape.txt"})
