"""Regressions for the final authority window and handler-error encoding.

F1. A slow resource-scope read can outlive expiry or revocation; the handler
    must not start.
F2. A handler exception containing an unpaired surrogate must still produce a
    ``HANDLER_ERROR`` result instead of raising during result construction.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from macp.tools.broker import ToolBroker, ToolErrorCode
from macp.tools.registry import ToolDefinition, ToolRegistry

OPERATION_ID = "operation_" + "c" * 64

BATCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"resource_ids": {"type": "array", "items": {"type": "string"}}},
    "required": ["resource_ids"],
    "additionalProperties": False,
}


class _TransitioningGrant(dict):
    """Mapping grant that changes its own authority during a scope read."""

    def __init__(self, field: str, transition: Any) -> None:
        super().__init__(
            allowed_tools=("doc.read",),
            **{field: ("res_a",)},
        )
        self._field = field
        self._transition = transition
        self._reads = 0

    @property
    def reads(self) -> int:
        return self._reads

    def __getitem__(self, key: str) -> Any:
        if key == self._field:
            self._reads += 1
            # Fire on the second read: the pre-probe check has already
            # passed, so only the post-scope check can refuse the call.
            if self._reads == 2:
                self._transition(self)
        return super().__getitem__(key)


def _broker(access: str, handler: Any) -> ToolBroker:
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
    )
    return ToolBroker(registry)


@pytest.mark.parametrize(
    ("access", "field"),
    [("read", "readable_resources"), ("write", "writable_resources")],
)
@pytest.mark.parametrize("transition", ["revoked", "expired"])
def test_authority_lost_during_final_scope_read_is_refused(
    access: str, field: str, transition: str
) -> None:
    calls: list[str] = []

    def handler(**_: Any) -> str:
        calls.append("called")
        return "ok"

    def revoke(grant: dict[str, Any]) -> None:
        grant["revocation_state"] = "revoked"

    def expire(grant: dict[str, Any]) -> None:
        grant["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)  # noqa: UP017

    grant = _TransitioningGrant(field, revoke if transition == "revoked" else expire)
    broker = _broker(access, handler)

    result = broker.dispatch(
        OPERATION_ID, "doc.read", {"resource_ids": ["res_a"]}, grant
    )

    assert grant.reads == 2
    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert calls == []


@pytest.mark.parametrize(
    ("access", "field"),
    [("read", "readable_resources"), ("write", "writable_resources")],
)
def test_unchanged_grant_still_runs(access: str, field: str) -> None:
    calls: list[str] = []

    def handler(**_: Any) -> str:
        calls.append("called")
        return "ok"

    grant = _TransitioningGrant(field, lambda _: None)
    broker = _broker(access, handler)

    result = broker.dispatch(
        OPERATION_ID, "doc.read", {"resource_ids": ["res_a"]}, grant
    )

    assert result.ok is True
    assert calls == ["called"]


# ---------------------------------------------------------------------------
# Handler exceptions with unpaired surrogates.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("code", [0xD800, 0xDCFF], ids=["high", "low"])
def test_surrogate_in_exception_is_contained(code: int) -> None:
    surrogate = chr(code)

    def handler(**_: Any) -> str:
        raise RuntimeError(surrogate + "x" * 4100)

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="echo.value",
            description="Echo.",
            parameters={"type": "object", "properties": {}},
        ),
        handler,
    )
    broker = ToolBroker(registry)

    result = broker.dispatch(
        OPERATION_ID, "echo.value", {}, {"allowed_tools": ("echo.value",)}
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.HANDLER_ERROR
    assert result.stderr is not None
    assert len(result.stderr) <= 4200
