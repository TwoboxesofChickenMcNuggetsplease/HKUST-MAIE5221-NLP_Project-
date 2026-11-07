"""Validate the shared decision contract and host-supplied reference allowlists."""

import json
import math
from collections.abc import Mapping
from copy import deepcopy

from jsonschema import Draft202012Validator
from pydantic import ValidationError
from referencing import Registry

from macp.adapters.provider_usage import DecisionValidationError, TurnFailure
from macp.contracts.decisions import (
    TURN_DECISION_ADAPTER,
    CallToolDecision,
    SendMessageDecision,
    SpawnSubagentDecision,
    TurnDecision,
    WaitForDecision,
)


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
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
    """Validate syntax and references, without granting authority or running tools.

    Tool schemas come from C's registry. A/C must still check the current grant,
    generation, resource paths, deadline and budget before any actual effect.
    An empty reference allowlist denies all references of that category.
    """

    def __init__(
        self, *, tool_schemas: Mapping[str, dict] | None = None,
        recipient_ids: frozenset[str] = frozenset(),
        artifact_ids: frozenset[str] = frozenset(),
        task_ids: frozenset[str] = frozenset(),
        profile_ids: frozenset[str] = frozenset(),
        capabilities: frozenset[str] = frozenset(),
        allowed_kinds: frozenset[str] = frozenset({"report_result"}),
        max_response_bytes: int = 16384,
    ) -> None:
        if not 1 <= max_response_bytes <= 1048576:
            raise ValueError("Invalid decision response limit.")
        self.max_response_bytes = max_response_bytes
        self.recipient_ids = frozenset(recipient_ids)
        self.artifact_ids = frozenset(artifact_ids)
        self.task_ids = frozenset(task_ids)
        self.profile_ids = frozenset(profile_ids)
        self.capabilities = frozenset(capabilities)
        self.allowed_kinds = frozenset(allowed_kinds)
        self._tools = {}
        for name, schema in (tool_schemas or {}).items():
            schema = deepcopy(schema)
            Draft202012Validator.check_schema(schema)
            if schema.get("type") != "object" or schema.get("additionalProperties") is not False:
                raise ValueError("Tool schemas must forbid unknown object arguments.")
            # The empty registry has no remote retriever; references never fetch URLs.
            self._tools[name] = Draft202012Validator(schema, registry=Registry())

    def tool_definitions(self) -> dict[str, dict]:
        return {name: deepcopy(item.schema) for name, item in self._tools.items()}

    def validate(self, raw: str) -> TurnDecision:
        """Parse raw JSON exactly once; never extract, coerce or repair output."""
        try:
            if not isinstance(raw, str) or len(raw.encode("utf-8")) > self.max_response_bytes:
                raise ValueError("Response exceeds its text limit.")
            data = json.loads(
                raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant,
                parse_float=_finite_float,
            )
            decision = TURN_DECISION_ADAPTER.validate_python(data, strict=True)
        except (ValueError, RecursionError) as exc:
            if isinstance(exc, ValidationError):
                issues = tuple(
                    f"{'.'.join(map(str, item['loc']))}: {item['type']}"
                    for item in exc.errors(include_input=False, include_url=False)[:8]
                )
            else:
                issues = ("A single strict JSON decision object is required.",)
            raise DecisionValidationError("invalid_decision", issues) from None
        if decision.kind not in self.allowed_kinds:
            raise DecisionValidationError("operation_not_allowed")
        args = decision.args
        if isinstance(decision, CallToolDecision):
            validator = self._tools.get(args.tool_name)
            if validator is None:
                raise DecisionValidationError("unknown_tool")
            try:
                invalid = next(validator.iter_errors(args.arguments), None)
            except Exception:  # noqa: BLE001 - unavailable validators must fail closed.
                raise TurnFailure("tool_validator_unavailable") from None
            if invalid is not None:
                raise DecisionValidationError("invalid_tool_arguments")
        if isinstance(decision, SendMessageDecision):
            self._check_ids([args.recipient_id], self.recipient_ids, "unknown_recipient")
        self._check_ids(
            getattr(args, "artifact_ids", []), self.artifact_ids, "unknown_artifact",
        )
        if isinstance(decision, SpawnSubagentDecision):
            self._check_ids([args.profile_id], self.profile_ids, "unknown_profile")
            self._check_ids(args.input_artifact_ids, self.artifact_ids, "unknown_artifact")
            self._check_ids(args.depends_on, self.task_ids, "unknown_task")
            self._check_ids(args.requested_capabilities, self.capabilities, "unknown_capability")
        if isinstance(decision, WaitForDecision):
            self._check_ids(args.task_ids, self.task_ids, "unknown_task")
        return decision

    @staticmethod
    def _check_ids(values: list[str], allowed: frozenset[str], code: str) -> None:
        if any(value not in allowed for value in values):
            raise DecisionValidationError(code)
