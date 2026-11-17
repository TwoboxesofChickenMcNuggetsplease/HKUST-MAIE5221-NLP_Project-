"""Adapt the host's shared decision parser to one bounded model response."""

import json
import math
from copy import deepcopy

from pydantic import TypeAdapter

from macp.adapters.provider_usage import DecisionValidationError, TurnFailure
from macp.contracts.decisions import (
    DecisionContext,
    DecisionError,
    TurnDecision,
    UnsupportedOperationError,
    parse_decision,
)

SCHEMA_VERSION = "turn-decision/1"
TURN_DECISION_ADAPTER: TypeAdapter[TurnDecision] = TypeAdapter(TurnDecision)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON fields are forbidden.")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError("Nonfinite JSON numbers are forbidden.")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Nonfinite JSON numbers are forbidden.")
    return number


class DecisionValidator:
    """Use explicit host registries, policy and current authorization.

    The shared parser validates strict proposals and typed immutable tool
    arguments. Validation never executes effects; the host still persists the
    proposal and repeats authorization, generation and budget checks at dispatch.
    """

    def __init__(
        self, *, context: DecisionContext | None = None,
        visible_reference_ids: frozenset[str] = frozenset(),
        visible_profile_ids: frozenset[str] = frozenset(),
        visible_capabilities: frozenset[str] = frozenset(),
        visible_tool_names: frozenset[str] = frozenset(),
        max_response_bytes: int = 16384,
    ) -> None:
        if not isinstance(context, DecisionContext) or not callable(context.authorize):
            raise TurnFailure("decision_validator_unavailable")
        if type(max_response_bytes) is not int or not 1 <= max_response_bytes <= 1048576:
            raise ValueError("Invalid decision response limit.")
        self.max_response_bytes = max_response_bytes
        self.context = context
        # Existence registries may include denied scopes; prompt hints are an
        # explicit host projection, separate from current authorization.
        for supplied, known in (
            (visible_reference_ids, context.known_reference_ids),
            (visible_profile_ids, context.known_profile_ids),
            (visible_capabilities, context.known_capabilities),
            (visible_tool_names, context.tool_argument_models.keys()),
        ):
            if not isinstance(supplied, frozenset) or not supplied.issubset(known):
                raise ValueError("Visible prompt references must be registered host values.")
        self.visible_reference_ids = visible_reference_ids
        self.visible_profile_ids = visible_profile_ids
        self.visible_capabilities = visible_capabilities
        self.visible_tool_names = visible_tool_names

    @property
    def allowed_kinds(self) -> frozenset[str]:
        return frozenset(self.context.policy.enabled_operations)

    @property
    def artifact_ids(self) -> frozenset[str]:
        return frozenset(
            reference for reference in self.context.known_reference_ids
            if reference.startswith("artifact_")
        )

    def tool_definitions(self) -> dict[str, dict]:
        return {
            name: deepcopy(model.model_json_schema())
            for name, model in self.context.tool_argument_models.items()
            if name in self.visible_tool_names
        }

    def validate(self, raw: str) -> TurnDecision:
        """Reject malformed text and delegate to the unchanged shared parser."""
        try:
            if not isinstance(raw, str) or len(raw.encode("utf-8")) > self.max_response_bytes:
                raise ValueError("Response exceeds its text limit.")
            json.loads(
                raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant,
                parse_float=_finite_float,
            )
        except (ValueError, RecursionError):
            raise DecisionValidationError(
                "invalid_decision", ("A single strict JSON decision object is required.",),
            ) from None
        try:
            return parse_decision(raw, context=self.context)
        except UnsupportedOperationError:
            raise DecisionValidationError("operation_not_allowed") from None
        except DecisionError as exc:
            raise DecisionValidationError(exc.code) from None
