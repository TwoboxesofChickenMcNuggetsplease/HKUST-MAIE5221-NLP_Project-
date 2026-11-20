"""Follow-up regressions for the four P2 findings tracked after PR #11.

Groups:
A. resource authority is re-checked after the availability probe
B. oversized marker digits are bounded and contained
C. truncation provenance is trusted only when carried by a copy
D. cleanup-property failures on custom awaitables
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest

from macp.tools.broker import ToolBroker, ToolErrorCode
from macp.tools.registry import ToolDefinition, ToolRegistry
from macp.tools.result import MAX_SAFE_SUMMARY_CHARS, MAX_STREAM_CHARS, ToolResult

OPERATION_ID = "operation_" + "f" * 64

BATCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"resource_ids": {"type": "array", "items": {"type": "string"}}},
    "required": ["resource_ids"],
    "additionalProperties": False,
}

MARKER = "\n...[truncated: showing {shown} of {total} characters]"


def _broker(
    handler: Any,
    *,
    access: str = "read",
    availability_probe: Any = None,
) -> ToolBroker:
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="doc.read",
            description="Read resources.",
            parameters=BATCH_SCHEMA,
            resource_parameter="resource_ids",
            resource_access=access,
        ),
        handler,
        availability_probe=availability_probe,
    )
    return ToolBroker(registry)


# ---------------------------------------------------------------------------
# A. Resource scope is re-checked after the probe.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("access", "field"),
    [("read", "readable_resources"), ("write", "writable_resources")],
)
def test_resource_authority_withdrawn_during_probe_is_refused(
    access: str, field: str
) -> None:
    calls: list[dict[str, Any]] = []
    grant: dict[str, Any] = {
        "allowed_tools": ("doc.read",),
        field: ("res_a",),
    }

    def probe() -> bool:
        # Authority is withdrawn while the prerequisite is being checked.
        grant[field] = ()
        return True

    def handler(**params: Any) -> str:
        calls.append(params)
        return "ok"

    broker = _broker(handler, access=access, availability_probe=probe)
    result = broker.dispatch(
        OPERATION_ID, "doc.read", {"resource_ids": ["res_a"]}, grant
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert calls == []


@pytest.mark.parametrize(
    ("access", "field"),
    [("read", "readable_resources"), ("write", "writable_resources")],
)
def test_unchanged_resource_scope_still_runs(access: str, field: str) -> None:
    calls: list[dict[str, Any]] = []
    grant: dict[str, Any] = {
        "allowed_tools": ("doc.read",),
        field: ("res_a",),
    }

    def handler(**params: Any) -> str:
        calls.append(params)
        return "ok"

    broker = _broker(
        handler, access=access, availability_probe=lambda: True
    )
    result = broker.dispatch(
        OPERATION_ID, "doc.read", {"resource_ids": ["res_a"]}, grant
    )

    assert result.ok is True
    assert calls == [{"resource_ids": ["res_a"]}]


# ---------------------------------------------------------------------------
# B. Oversized marker digits.
# ---------------------------------------------------------------------------


def _huge_marker(total_digits: int = 5000, limit: int = MAX_STREAM_CHARS) -> str:
    return MARKER.format(shown=limit, total="9" * total_digits)


@pytest.mark.parametrize(
    ("field", "limit"),
    [
        ("stdout", MAX_STREAM_CHARS),
        ("stderr", MAX_STREAM_CHARS),
        ("safe_summary", MAX_SAFE_SUMMARY_CHARS),
    ],
)
def test_huge_marker_digits_are_bounded(field: str, limit: int) -> None:
    text = "x" * limit + _huge_marker()

    result = ToolResult(operation_id=OPERATION_ID, ok=True, **{field: text})
    stored = getattr(result, field)

    assert stored is not None
    assert len(stored) <= limit + 200
    assert "of 999" not in stored


def test_exception_text_with_huge_marker_is_contained() -> None:
    def handler(**_: Any) -> str:
        raise RuntimeError("x" * MAX_STREAM_CHARS + _huge_marker())

    broker = ToolBroker(
        _registry_with(handler)
    )
    result = broker.dispatch(
        OPERATION_ID, "echo.value", {}, {"allowed_tools": ("echo.value",)}
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.HANDLER_ERROR
    assert result.stderr is not None
    assert len(result.stderr) <= MAX_STREAM_CHARS + 200


def _registry_with(handler: Any) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="echo.value",
            description="Echo.",
            parameters={"type": "object", "properties": {}},
        ),
        handler,
    )
    return registry


# ---------------------------------------------------------------------------
# C. Truncation provenance.
# ---------------------------------------------------------------------------


def test_raw_marker_text_cannot_claim_a_fabricated_total() -> None:
    fake = MARKER.format(shown=MAX_STREAM_CHARS, total=12_345_678)
    raw = "x" * (MAX_STREAM_CHARS + 52) + fake

    result = ToolResult(operation_id=OPERATION_ID, ok=True, stdout=raw)

    assert result.stdout is not None
    assert "12345678" not in result.stdout
    assert f"of {len(raw)} characters" in result.stdout
    assert len(result.stdout) <= MAX_STREAM_CHARS + 200


def test_metadata_only_copy_preserves_genuine_total() -> None:
    original = ToolResult(operation_id=OPERATION_ID, ok=True, stdout="x" * 100_000)

    copied = original.validated_copy(update={"operation_id": OPERATION_ID})

    assert "showing 4000 of 100000 characters" in (original.stdout or "")
    assert "showing 4000 of 100000 characters" in (copied.stdout or "")


def test_replaced_field_is_measured_fresh() -> None:
    original = ToolResult(operation_id=OPERATION_ID, ok=True, stdout="x" * 100_000)

    copied = original.validated_copy(update={"stdout": "y" * 9_000})

    assert copied.stdout is not None
    assert "of 9000 characters" in copied.stdout
    assert "100000" not in copied.stdout


def test_output_cap_survives_metadata_copy() -> None:
    original = ToolResult(operation_id=OPERATION_ID, ok=True, stdout="x" * 100_000)

    copied = original.validated_copy()

    assert copied.stdout is not None
    assert len(copied.stdout) <= MAX_STREAM_CHARS + 200


def test_fresh_constructor_still_caps_every_field() -> None:
    result = ToolResult(
        operation_id=OPERATION_ID,
        ok=True,
        stdout="x" * 50_000,
        stderr="y" * 50_000,
        safe_summary="s" * 50_000,
    )

    assert len(result.stdout or "") <= MAX_STREAM_CHARS + 200
    assert len(result.stderr or "") <= MAX_STREAM_CHARS + 200
    assert len(result.safe_summary) <= MAX_SAFE_SUMMARY_CHARS + 200


# ---------------------------------------------------------------------------
# D. Custom awaitables whose close getter fails.
# ---------------------------------------------------------------------------


class _BadCloseAwaitable:
    """An awaitable whose ``close`` property raises before it can be called."""

    def __await__(self) -> Any:
        return iter(())

    @property
    def close(self) -> Any:
        raise RuntimeError("close getter failed")


def test_probe_with_failing_close_property_is_unavailable() -> None:
    calls: list[str] = []

    def probe() -> Any:
        return _BadCloseAwaitable()

    def handler(**_: Any) -> str:
        calls.append("called")
        return "ok"

    broker = _broker(handler, availability_probe=probe)
    result = broker.dispatch(
        OPERATION_ID,
        "doc.read",
        {"resource_ids": ["res_a"]},
        {"allowed_tools": ("doc.read",), "readable_resources": ("res_a",)},
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.TOOL_UNAVAILABLE
    assert calls == []


def test_handler_with_failing_close_property_is_contained() -> None:
    def handler(**_: Any) -> Any:
        return _BadCloseAwaitable()

    broker = ToolBroker(_registry_with(handler))
    result = broker.dispatch(
        OPERATION_ID, "echo.value", {}, {"allowed_tools": ("echo.value",)}
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.HANDLER_ERROR


async def _native_coroutine() -> str:
    return "never"


def test_native_coroutine_is_still_closed() -> None:
    created: list[Any] = []

    def handler(**_: Any) -> Any:
        coroutine = _native_coroutine()
        created.append(coroutine)
        return coroutine

    broker = ToolBroker(_registry_with(handler))
    result = broker.dispatch(
        OPERATION_ID, "echo.value", {}, {"allowed_tools": ("echo.value",)}
    )

    assert result.error_code == ToolErrorCode.HANDLER_ERROR
    assert inspect.getcoroutinestate(created[0]) == inspect.CORO_CLOSED
