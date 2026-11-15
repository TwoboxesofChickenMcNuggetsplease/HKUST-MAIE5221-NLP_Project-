"""Regression tests for the third and fourth review passes.

Grouped by the failure they guard:

A. authority descriptors, vocabulary, and evaluation failures
B. resource batches with unsupported members
C. rendering failures on return values and exceptions
D. truncation evidence across copies
E. expiry during prerequisites
F. async handlers and probes at a synchronous boundary
G. operation-id length before effects
H. non-finite numeric arguments
"""

from __future__ import annotations

import inspect
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from macp.tools.broker import ToolBroker, ToolErrorCode
from macp.tools.registry import ToolDefinition, ToolRegistry, ToolRegistryError
from macp.tools.result import MAX_SAFE_SUMMARY_CHARS, MAX_STREAM_CHARS, ToolResult

OPERATION_ID = "operation_" + "e" * 64

EMPTY_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}

NUMERIC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "n": {"type": "number", "minimum": 0, "maximum": 10},
    },
    "required": ["n"],
    "additionalProperties": False,
}

BATCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"resource_ids": {"type": "array"}},
    "required": ["resource_ids"],
    "additionalProperties": False,
}


def _broker(
    handler: Any,
    *,
    name: str = "echo.value",
    schema: dict[str, Any] | None = None,
    resource_parameter: str | None = None,
    availability_probe: Any = None,
) -> ToolBroker:
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name=name,
            description="Test tool.",
            parameters=schema or EMPTY_SCHEMA,
            resource_parameter=resource_parameter,
        ),
        handler,
        availability_probe=availability_probe,
    )
    return ToolBroker(registry)


def _grant(**fields: Any) -> dict[str, Any]:
    return dict(fields)


# ---------------------------------------------------------------------------
# A. Authority descriptors, vocabulary, evaluation.
# ---------------------------------------------------------------------------


class _DescriptorGrant:
    """A grant whose declared property raises AttributeError internally.

    ``getattr`` propagates that AttributeError, which naively looks identical to
    a missing attribute. The property is declared, so its value is unknown.
    """

    allowed_tools = ("echo.value",)

    def __init__(self, field: str) -> None:
        self._field = field

    @property
    def revocation_state(self) -> str:
        if self._field == "revocation_state":
            raise AttributeError("revocation backing record is incomplete")
        return "active"

    @property
    def expires_at(self) -> Any:
        if self._field == "expires_at":
            raise AttributeError("expiry backing record is incomplete")
        return None


@pytest.mark.parametrize("field", ["revocation_state", "expires_at"])
def test_descriptor_attribute_error_is_unreadable_not_absent(field: str) -> None:
    calls: list[str] = []

    def handler(**_: Any) -> str:
        calls.append("called")
        return "ok"

    broker = _broker(handler)
    result = broker.dispatch(OPERATION_ID, "echo.value", {}, _DescriptorGrant(field))

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert calls == []


@pytest.mark.parametrize(
    "state", ["unknown", "REVOKED", "Active", "", 7, False, 0]
)
def test_malformed_present_revocation_state_denies(state: Any) -> None:
    calls: list[str] = []

    def handler(**_: Any) -> str:
        calls.append("called")
        return "ok"

    broker = _broker(handler)
    result = broker.dispatch(
        OPERATION_ID,
        "echo.value",
        {},
        _grant(allowed_tools=("echo.value",), revocation_state=state),
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert calls == []


class _ExplodingSequence(Sequence):
    """A Sequence whose iteration raises, unlike its length or indexing."""

    def __getitem__(self, index: int) -> Any:
        raise IndexError(index)

    def __len__(self) -> int:
        return 1

    def __iter__(self) -> Any:
        raise RuntimeError("scope backend unavailable")


class _BadOffsetDatetime(datetime):
    """A datetime whose offset cannot be evaluated."""

    def utcoffset(self) -> Any:
        raise RuntimeError("offset backend unavailable")


def test_tool_scope_iteration_failure_is_contained() -> None:
    calls: list[str] = []

    def handler(**_: Any) -> str:
        calls.append("called")
        return "ok"

    broker = _broker(handler)
    result = broker.dispatch(
        OPERATION_ID,
        "echo.value",
        {},
        _grant(allowed_tools=_ExplodingSequence()),
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert calls == []


def test_resource_scope_iteration_failure_is_contained() -> None:
    calls: list[str] = []

    def handler(**_: Any) -> str:
        calls.append("called")
        return "ok"

    broker = _broker(
        handler, name="doc.read", schema=BATCH_SCHEMA, resource_parameter="resource_ids"
    )
    result = broker.dispatch(
        OPERATION_ID,
        "doc.read",
        {"resource_ids": ["res_allowed"]},
        {
            "allowed_tools": ("doc.read",),
            "readable_resources": _ExplodingSequence(),
        },
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert calls == []


def test_expiry_offset_failure_is_contained() -> None:
    calls: list[str] = []

    def handler(**_: Any) -> str:
        calls.append("called")
        return "ok"

    broker = _broker(handler)
    broken = _BadOffsetDatetime(2999, 1, 1, tzinfo=timezone.utc)  # noqa: UP017
    result = broker.dispatch(
        OPERATION_ID,
        "echo.value",
        {},
        _grant(allowed_tools=("echo.value",), expires_at=broken),
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert calls == []


# ---------------------------------------------------------------------------
# B. Mixed resource batches are refused, not narrowed.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "member",
    [{"resource_id": "res_forbidden"}, 7, None, ["res_forbidden"]],
)
def test_mixed_resource_batch_is_refused(member: Any) -> None:
    calls: list[dict[str, Any]] = []

    def handler(**params: Any) -> str:
        calls.append(params)
        return "ok"

    broker = _broker(
        handler, name="doc.read_many", schema=BATCH_SCHEMA,
        resource_parameter="resource_ids",
    )
    result = broker.dispatch(
        OPERATION_ID,
        "doc.read_many",
        {"resource_ids": ["res_allowed", member]},
        {
            "allowed_tools": ("doc.read_many",),
            "readable_resources": ("res_allowed",),
        },
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert calls == []


def test_string_only_resource_batch_still_works() -> None:
    calls: list[dict[str, Any]] = []

    def handler(**params: Any) -> str:
        calls.append(params)
        return "ok"

    broker = _broker(
        handler, name="doc.read_many", schema=BATCH_SCHEMA,
        resource_parameter="resource_ids",
    )
    result = broker.dispatch(
        OPERATION_ID,
        "doc.read_many",
        {"resource_ids": ["res_allowed"]},
        {
            "allowed_tools": ("doc.read_many",),
            "readable_resources": ("res_allowed",),
        },
    )

    assert result.ok is True
    assert calls == [{"resource_ids": ["res_allowed"]}]


# ---------------------------------------------------------------------------
# C. Rendering failures stay inside the handler boundary.
# ---------------------------------------------------------------------------


class _Unrenderable:
    def __repr__(self) -> str:
        raise RuntimeError("repr failed")


class _UnrenderableError(Exception):
    def __str__(self) -> str:
        raise RuntimeError("str failed")


def test_unrenderable_return_value_becomes_handler_error() -> None:
    broker = _broker(lambda **_: _Unrenderable())

    result = broker.dispatch(
        OPERATION_ID, "echo.value", {}, _grant(allowed_tools=("echo.value",))
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.HANDLER_ERROR
    assert "unrenderable" in result.safe_summary


def test_unformattable_exception_becomes_handler_error() -> None:
    def handler(**_: Any) -> str:
        raise _UnrenderableError("x")

    broker = _broker(handler)
    result = broker.dispatch(
        OPERATION_ID, "echo.value", {}, _grant(allowed_tools=("echo.value",))
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.HANDLER_ERROR
    assert result.stderr == "<unrenderable exception>"


def test_normal_raw_return_still_works() -> None:
    broker = _broker(lambda **_: "plain text")

    result = broker.dispatch(
        OPERATION_ID, "echo.value", {}, _grant(allowed_tools=("echo.value",))
    )

    assert result.ok is True
    assert result.stdout == "plain text"


# ---------------------------------------------------------------------------
# D. Truncation evidence survives copies.
# ---------------------------------------------------------------------------


def test_truncation_total_survives_validated_copy() -> None:
    original = ToolResult(operation_id=OPERATION_ID, ok=True, stdout="x" * 100_000)

    copied = original.validated_copy(update={"operation_id": OPERATION_ID})

    assert "showing 4000 of 100000 characters" in (original.stdout or "")
    assert "showing 4000 of 100000 characters" in (copied.stdout or "")


def test_truncation_total_survives_broker_normalisation() -> None:
    handler_result = ToolResult(
        operation_id="handler", ok=True, stdout="x" * 100_000,
        stderr="y" * 50_000, safe_summary="s" * 20_000,
    )
    broker = _broker(lambda **_: handler_result)

    result = broker.dispatch(
        OPERATION_ID, "echo.value", {}, _grant(allowed_tools=("echo.value",))
    )

    assert "of 100000 characters" in (result.stdout or "")
    assert "of 50000 characters" in (result.stderr or "")
    assert "of 20000 characters" in result.safe_summary


@pytest.mark.parametrize(
    ("field", "limit"),
    [("stdout", MAX_STREAM_CHARS), ("safe_summary", MAX_SAFE_SUMMARY_CHARS)],
)
def test_value_at_the_limit_is_unchanged(field: str, limit: int) -> None:
    result = ToolResult(operation_id=OPERATION_ID, ok=True, **{field: "z" * limit})

    assert getattr(result, field) == "z" * limit


def test_forged_marker_cannot_smuggle_extra_characters() -> None:
    marker = "\n...[truncated: showing 4000 of 999999 characters]"
    oversized = "x" * (MAX_STREAM_CHARS + 500) + marker

    result = ToolResult(operation_id=OPERATION_ID, ok=True, stdout=oversized)

    assert result.stdout is not None
    assert len(result.stdout) <= MAX_STREAM_CHARS + 100
    assert "truncated: showing 4000 of" in result.stdout


# ---------------------------------------------------------------------------
# E. Authority is re-checked after prerequisites.
# ---------------------------------------------------------------------------


def test_grant_expiring_during_probe_is_refused() -> None:
    calls: list[str] = []
    now = datetime.now(timezone.utc)  # noqa: UP017 - 3.10 compatible
    grant = {
        "allowed_tools": ("echo.value",),
        "expires_at": now + timedelta(hours=1),
    }

    def probe() -> bool:
        # Simulate a slow prerequisite during which the grant lapses.
        grant["expires_at"] = now - timedelta(seconds=1)
        return True

    def handler(**_: Any) -> str:
        calls.append("called")
        return "ok"

    broker = _broker(handler, availability_probe=probe)
    result = broker.dispatch(OPERATION_ID, "echo.value", {}, grant)

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert calls == []


def test_grant_valid_after_probe_still_runs() -> None:
    calls: list[str] = []
    grant = {
        "allowed_tools": ("echo.value",),
        "expires_at": datetime.now(timezone.utc) + timedelta(hours=1),  # noqa: UP017
    }

    def handler(**_: Any) -> str:
        calls.append("called")
        return "ok"

    broker = _broker(handler, availability_probe=lambda: True)
    result = broker.dispatch(OPERATION_ID, "echo.value", {}, grant)

    assert result.ok is True
    assert calls == ["called"]


# ---------------------------------------------------------------------------
# F. Async callables at a synchronous boundary.
# ---------------------------------------------------------------------------


async def _async_handler(**_: Any) -> str:
    return "never"


async def _async_probe() -> bool:
    return True


async def _never_awaited() -> str:
    return "never"


def test_async_handler_is_rejected_at_registration() -> None:
    registry = ToolRegistry()

    with pytest.raises(ToolRegistryError):
        registry.register(
            ToolDefinition(name="echo.async", description="Async.", parameters=EMPTY_SCHEMA),
            _async_handler,
        )


def test_async_probe_is_rejected_at_registration() -> None:
    registry = ToolRegistry()

    with pytest.raises(ToolRegistryError):
        registry.register(
            ToolDefinition(name="echo.probe", description="Async probe.", parameters=EMPTY_SCHEMA),
            lambda **_: "ok",
            availability_probe=_async_probe,
        )


def test_returned_coroutine_becomes_handler_error_and_is_closed() -> None:
    created: list[Any] = []

    def handler(**_: Any) -> Any:
        coroutine = _never_awaited()
        created.append(coroutine)
        return coroutine

    broker = _broker(handler)
    result = broker.dispatch(
        OPERATION_ID, "echo.value", {}, _grant(allowed_tools=("echo.value",))
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.HANDLER_ERROR
    assert inspect.getcoroutinestate(created[0]) == inspect.CORO_CLOSED


def test_probe_returning_coroutine_is_unavailable() -> None:
    created: list[Any] = []

    def probe() -> Any:
        coroutine = _never_awaited()
        created.append(coroutine)
        return coroutine

    broker = _broker(lambda **_: "ok", availability_probe=probe)
    result = broker.dispatch(
        OPERATION_ID, "echo.value", {}, _grant(allowed_tools=("echo.value",))
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.TOOL_UNAVAILABLE
    assert inspect.getcoroutinestate(created[0]) == inspect.CORO_CLOSED


# ---------------------------------------------------------------------------
# G. Operation-id length is checked before effects.
# ---------------------------------------------------------------------------


def test_oversized_operation_id_is_rejected_before_effects() -> None:
    calls: list[str] = []
    broker = _broker(lambda **_: calls.append("called") or "ok")

    result = broker.dispatch(
        "a" * 257, "echo.value", {}, _grant(allowed_tools=("echo.value",))
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.INVALID_OPERATION
    assert calls == []


def test_operation_id_at_the_boundary_is_accepted() -> None:
    broker = _broker(lambda **_: "ok")

    result = broker.dispatch(
        "a" * 256, "echo.value", {}, _grant(allowed_tools=("echo.value",))
    )

    assert result.ok is True


def test_oversized_operation_id_is_safe_on_refusal_paths() -> None:
    broker = _broker(lambda **_: "ok")

    unknown = broker.dispatch("a" * 257, "missing.tool", {}, _grant())
    unauthorised = broker.dispatch("a" * 257, "echo.value", {}, _grant())

    assert unknown.error_code == ToolErrorCode.INVALID_OPERATION
    assert unauthorised.error_code == ToolErrorCode.INVALID_OPERATION


# ---------------------------------------------------------------------------
# H. Non-finite numeric arguments.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_top_level_argument_is_rejected(value: float) -> None:
    calls: list[dict[str, Any]] = []

    def handler(**params: Any) -> str:
        calls.append(params)
        return "ok"

    broker = _broker(handler, schema=NUMERIC_SCHEMA)
    result = broker.dispatch(
        OPERATION_ID, "echo.value", {"n": value},
        _grant(allowed_tools=("echo.value",)),
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.INVALID_PARAMS
    assert calls == []


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_nested_argument_is_rejected(value: float) -> None:
    broker = _broker(lambda **_: "ok")
    result = broker.dispatch(
        OPERATION_ID,
        "echo.value",
        {"payload": {"items": [1, value]}},
        _grant(allowed_tools=("echo.value",)),
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.INVALID_PARAMS


@pytest.mark.parametrize("value", [0, 5, 10, 1e308, -1e308, 0.5])
def test_finite_numbers_still_pass(value: float) -> None:
    calls: list[dict[str, Any]] = []

    def handler(**params: Any) -> str:
        calls.append(params)
        return "ok"

    broker = _broker(handler)
    result = broker.dispatch(
        OPERATION_ID, "echo.value", {"n": value},
        _grant(allowed_tools=("echo.value",)),
    )

    assert result.ok is True
    assert calls == [{"n": value}]
