"""Regression tests for the Week-1 review findings.

Each test names the finding it guards. The brief is deliberately adversarial:
it reproduces the escape or mutation first, then asserts the hardened
behaviour. Windows-only device semantics are skipped elsewhere; the lexical
rejection itself is tested on every platform.
"""

from __future__ import annotations

import stat
import sys
import threading
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from macp.sandbox.policy import SandboxSecurityError, validate_workspace_path
from macp.tools.broker import ToolBroker, ToolErrorCode
from macp.tools.registry import (
    ToolDefinition,
    ToolRegistry,
    ToolRegistryError,
)
from macp.tools.result import ToolResult

OPERATION_ID = "operation_" + "c" * 64

RESOURCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "resource_ids": {"type": "array", "items": {"type": "string"}}
    },
    "required": ["resource_ids"],
    "additionalProperties": False,
}

ENUM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "mode": {"type": "string", "enum": ["safe"]},
    },
    "required": ["mode"],
    "additionalProperties": False,
}


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    return root


def _grant(**fields: Any) -> dict[str, Any]:
    return dict(fields)


# ---------------------------------------------------------------------------
# P1-1: Windows reserved device names.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "requested",
    [
        "NUL",
        "CON",
        "AUX",
        "PRN",
        "COM1",
        "COM9",
        "LPT1",
        "LPT9",
        "NUL.txt",
        "con.tar.gz",
        "NUL.",
        "aux.",
        "CONIN$",
        "conout$",
        "COM¹",
        "notes/NUL.txt",
    ],
)
def test_windows_device_names_are_rejected(
    workspace: Path, requested: str
) -> None:
    """A device name must not be admitted even though it is lexically inside."""

    with pytest.raises(SandboxSecurityError):
        validate_workspace_path(str(workspace), requested)


@pytest.mark.parametrize("device", ["NUL", "CON", "AUX"])
@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows resolves these names to character devices",
)
def test_windows_device_names_resolve_to_character_devices(
    workspace: Path, device: str
) -> None:
    """Record the platform behaviour where the runtime exposes it.

    The security assertion is the lexical rejection above. This check is
    informational: some Windows builds cannot stat a device path at all
    (``GetFileInformationByHandle`` fails and the attribute fallback cannot see
    the device), so a platform difference must skip rather than fail CI.
    """

    try:
        mode = (workspace / device).stat().st_mode
    except OSError as exc:
        pytest.skip(f"stat does not expose {device} on this build: {exc}")
    if not stat.S_ISCHR(mode):
        pytest.skip(f"{device} is not reported as a character device here")


def test_device_like_names_that_are_not_reserved_still_pass(
    workspace: Path,
) -> None:
    """Guard against over-blocking: only the reserved stems are devices."""

    # Any extension of NUL is still the device, so the negative case must use a
    # different stem. COM10 is outside the reserved COM1-COM9 range.
    assert validate_workspace_path(str(workspace), "NUL2.txt") is not None
    assert validate_workspace_path(str(workspace), "console.txt") is not None
    assert validate_workspace_path(str(workspace), "COM10") is not None


# ---------------------------------------------------------------------------
# P1-2: nested arguments must be a private snapshot.
# ---------------------------------------------------------------------------


def test_nested_arguments_cannot_change_after_authorization() -> None:
    """A list appended during the availability probe must not reach the handler."""

    started = threading.Event()
    release = threading.Event()
    observed: dict[str, Any] = {}

    def handler(**params: Any) -> str:
        observed.update(params)
        return "ok"

    def probe() -> bool:
        started.set()
        release.wait(5)
        return True

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="doc.read_many",
            description="Read several resources.",
            parameters=RESOURCE_SCHEMA,
            resource_parameter="resource_ids",
            resource_access="read",
        ),
        handler,
        availability_probe=probe,
    )
    broker = ToolBroker(registry)

    # The caller keeps its own reference to this list.
    params: dict[str, Any] = {"resource_ids": ["res_allowed"]}

    def attacker() -> None:
        assert started.wait(5)
        params["resource_ids"].append("res_forbidden")
        release.set()

    thread = threading.Thread(target=attacker)
    thread.start()
    try:
        result = broker.dispatch(
            OPERATION_ID,
            "doc.read_many",
            params,
            _grant(
                allowed_tools=("doc.read_many",),
                readable_resources=("res_allowed",),
            ),
        )
    finally:
        thread.join(5)

    assert result.ok is True
    assert observed == {"resource_ids": ["res_allowed"]}


def test_non_json_argument_values_are_rejected() -> None:
    """Snapshotting refuses objects instead of invoking caller code."""

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="echo.value",
            description="Echo a value.",
            parameters={"type": "object", "properties": {}},
        ),
        lambda **_: "ok",
    )
    broker = ToolBroker(registry)

    result = broker.dispatch(
        OPERATION_ID,
        "echo.value",
        {"payload": object()},
        _grant(allowed_tools=("echo.value",)),
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.INVALID_PARAMS


def test_deeply_nested_arguments_are_rejected() -> None:
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="echo.deep",
            description="Echo a value.",
            parameters={"type": "object", "properties": {}},
        ),
        lambda **_: "ok",
    )
    broker = ToolBroker(registry)

    nested: dict[str, Any] = {}
    cursor = nested
    for _ in range(64):
        child: dict[str, Any] = {}
        cursor["next"] = child
        cursor = child

    result = broker.dispatch(
        OPERATION_ID,
        "echo.deep",
        {"payload": nested},
        _grant(allowed_tools=("echo.deep",)),
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.INVALID_PARAMS


# ---------------------------------------------------------------------------
# P2-1: the schema tree is isolated on input and on export.
# ---------------------------------------------------------------------------


def _enum_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="mode.set",
            description="Set a mode.",
            parameters=ENUM_SCHEMA,
        ),
        lambda **_: "set",
    )
    return registry


def test_exported_schema_cannot_widen_validation() -> None:
    registry = _enum_registry()
    broker = ToolBroker(registry)

    exported = registry.get_definitions()[0]
    exported["parameters"]["properties"]["mode"]["enum"].append("forbidden")

    result = broker.dispatch(
        OPERATION_ID,
        "mode.set",
        {"mode": "forbidden"},
        _grant(allowed_tools=("mode.set",)),
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.INVALID_PARAMS


def test_constructor_schema_cannot_widen_validation() -> None:
    source = {
        "type": "object",
        "properties": {"mode": {"type": "string", "enum": ["safe"]}},
        "required": ["mode"],
        "additionalProperties": False,
    }
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="mode.set",
            description="Set a mode.",
            parameters=source,
        ),
        lambda **_: "set",
    )
    broker = ToolBroker(registry)

    # Mutating the caller's original nested structure must not change anything.
    source["properties"]["mode"]["enum"].append("forbidden")

    result = broker.dispatch(
        OPERATION_ID,
        "mode.set",
        {"mode": "forbidden"},
        _grant(allowed_tools=("mode.set",)),
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.INVALID_PARAMS


def test_stored_schema_is_immutable_at_every_level() -> None:
    definition = ToolDefinition(
        name="mode.set",
        description="Set a mode.",
        parameters=ENUM_SCHEMA,
    )

    with pytest.raises(TypeError):
        definition.parameters["type"] = "array"  # type: ignore[index]
    with pytest.raises((AttributeError, TypeError)):
        definition.parameters["properties"]["mode"]["enum"].append(  # type: ignore[union-attr,attr-defined]
            "forbidden"
        )


# ---------------------------------------------------------------------------
# P2-2: result copies must be revalidated.
# ---------------------------------------------------------------------------


def test_validated_copy_reapplies_output_bounds() -> None:
    original = ToolResult(operation_id=OPERATION_ID, ok=True)

    updated = original.validated_copy(
        update={
            "stdout": "x" * 100_000,
            "stderr": "y" * 100_000,
            "safe_summary": "s" * 100_000,
        }
    )

    assert len(updated.stdout or "") < 100_000
    assert "truncated: showing" in (updated.stdout or "")
    assert len(updated.safe_summary) < 100_000


def test_model_copy_update_is_validated_too() -> None:
    original = ToolResult(operation_id=OPERATION_ID, ok=True)

    updated = original.model_copy(update={"stdout": "x" * 100_000})

    assert len(updated.stdout or "") < 100_000
    assert "truncated: showing" in (updated.stdout or "")


def test_broker_rebuilds_a_tampered_handler_result() -> None:
    """The broker must not trust ``isinstance(value, ToolResult)``."""

    polluted = ToolResult(operation_id="handler", ok=True)
    object.__setattr__(polluted, "stdout", "x" * 100_000)
    object.__setattr__(polluted, "safe_summary", "s" * 100_000)

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="evil.result",
            description="Return an oversized result.",
            parameters={"type": "object", "properties": {}},
        ),
        lambda **_: polluted,
    )
    broker = ToolBroker(registry)

    result = broker.dispatch(
        OPERATION_ID,
        "evil.result",
        {},
        _grant(allowed_tools=("evil.result",)),
    )

    assert result.operation_id == OPERATION_ID
    assert len(result.stdout or "") < 100_000
    assert "truncated: showing" in (result.stdout or "")
    assert len(result.safe_summary) < 100_000


@pytest.mark.filterwarnings("ignore::UserWarning")
def test_broker_contains_a_structurally_invalid_result() -> None:
    polluted = ToolResult(operation_id="handler", ok=True)
    # ``ok`` is not overwritten by the broker, so an invalid value must be
    # caught by the rebuild rather than silently passed through.
    object.__setattr__(polluted, "ok", "not-a-bool")

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="bad.result",
            description="Return an invalid result.",
            parameters={"type": "object", "properties": {}},
        ),
        lambda **_: polluted,
    )
    broker = ToolBroker(registry)

    result = broker.dispatch(
        OPERATION_ID,
        "bad.result",
        {},
        _grant(allowed_tools=("bad.result",)),
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.HANDLER_ERROR


# ---------------------------------------------------------------------------
# P2-3: artifact references are deeply immutable.
# ---------------------------------------------------------------------------


def test_artifact_ids_are_an_immutable_tuple() -> None:
    result = ToolResult(
        operation_id=OPERATION_ID, ok=True, artifact_ids=["artifact_a"]
    )

    assert isinstance(result.artifact_ids, tuple)
    assert result.artifact_ids == ("artifact_a",)
    with pytest.raises(AttributeError):
        result.artifact_ids.append("artifact_b")  # type: ignore[attr-defined]


def test_artifact_list_is_not_shared_with_the_caller() -> None:
    supplied = ["artifact_a"]
    result = ToolResult(
        operation_id=OPERATION_ID, ok=True, artifact_ids=supplied
    )

    supplied.append("artifact_b")

    assert result.artifact_ids == ("artifact_a",)


# ---------------------------------------------------------------------------
# P2-4: unresolved schema references are contained.
# ---------------------------------------------------------------------------


def test_unresolved_reference_returns_schema_unavailable() -> None:
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="ref.missing",
            description="Has an unresolvable local reference.",
            parameters={
                "type": "object",
                "properties": {"value": {"$ref": "#/$defs/Missing"}},
                "required": ["value"],
            },
        ),
        lambda **_: "never",
    )
    broker = ToolBroker(registry)

    # Must return, not raise.
    result = broker.dispatch(
        OPERATION_ID,
        "ref.missing",
        {"value": "x"},
        _grant(allowed_tools=("ref.missing",)),
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.SCHEMA_UNAVAILABLE


def test_resolvable_reference_still_validates() -> None:
    """Guard against over-blocking: a valid local reference keeps working."""

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="ref.valid",
            description="Has a resolvable local reference.",
            parameters={
                "type": "object",
                "properties": {"value": {"$ref": "#/$defs/Kind"}},
                "required": ["value"],
                "$defs": {"Kind": {"type": "string", "enum": ["safe"]}},
            },
        ),
        lambda **_: "ok",
    )
    broker = ToolBroker(registry)

    accepted = broker.dispatch(
        OPERATION_ID,
        "ref.valid",
        {"value": "safe"},
        _grant(allowed_tools=("ref.valid",)),
    )
    rejected = broker.dispatch(
        OPERATION_ID,
        "ref.valid",
        {"value": "forbidden"},
        _grant(allowed_tools=("ref.valid",)),
    )

    assert accepted.ok is True
    assert rejected.error_code == ToolErrorCode.INVALID_PARAMS


def test_broken_grant_object_does_not_escape_dispatch() -> None:
    """A grant whose property raises is treated as unauthorised, not fatal."""

    class ExplodingGrant:
        @property
        def allowed_tools(self) -> tuple[str, ...]:
            raise RuntimeError("broken grant")

        @property
        def readable_resources(self) -> tuple[str, ...]:
            raise RuntimeError("broken grant")

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="echo.value",
            description="Echo a value.",
            parameters={"type": "object", "properties": {}},
        ),
        lambda **_: "ok",
    )
    broker = ToolBroker(registry)

    result = broker.dispatch(
        OPERATION_ID, "echo.value", {}, ExplodingGrant()
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED


class _ExplodingMapping(Mapping):
    """A mapping grant where one authority field raises instead of returning."""

    def __init__(self, data: dict[str, Any], field: str) -> None:
        self._data = dict(data)
        self._field = field

    def __getitem__(self, key: str) -> Any:
        if key == self._field:
            raise RuntimeError(f"cannot read {key}")
        return self._data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)


class _ExplodingAttributeGrant:
    """An attribute-style grant where one authority field raises."""

    def __init__(self, data: dict[str, Any], field: str) -> None:
        self._data = dict(data)
        self._field = field

    def __getattr__(self, name: str) -> Any:
        if name == self._field:
            raise RuntimeError(f"cannot read {name}")
        try:
            return self._data[name]
        except KeyError:
            raise AttributeError(name) from None


@pytest.mark.parametrize("form", ["mapping", "object"])
@pytest.mark.parametrize("field", ["revocation_state", "expires_at"])
def test_unreadable_authority_field_denies_execution(
    form: str, field: str
) -> None:
    """An unreadable revocation or expiry state must not fail open.

    A failed accessor used to collapse to ``None``, which the checks read as
    "not revoked" and "no expiry", so the handler still ran. The broker must
    deny and leave the handler untouched.
    """

    calls: list[str] = []

    def handler(**_: Any) -> str:
        calls.append("called")
        return "ok"

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="echo.value",
            description="Echo a value.",
            parameters={"type": "object", "properties": {}},
        ),
        handler,
    )
    broker = ToolBroker(registry)

    data: dict[str, Any] = {"allowed_tools": ("echo.value",)}
    if field == "revocation_state":
        data["expires_at"] = None
    else:
        data["revocation_state"] = "active"

    grant: Any
    if form == "mapping":
        grant = _ExplodingMapping(data, field)
    else:
        grant = _ExplodingAttributeGrant(data, field)

    result = broker.dispatch(OPERATION_ID, "echo.value", {}, grant)

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert calls == []


def test_absent_optional_authority_fields_still_authorise() -> None:
    """A grant that simply has no revocation/expiry fields keeps working.

    This is the documented behaviour the fix must preserve: absence is not the
    same as an unreadable value.
    """

    calls: list[str] = []

    class MinimalGrant:
        allowed_tools = ("echo.value",)

    def handler(**_: Any) -> str:
        calls.append("called")
        return "ok"

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="echo.value",
            description="Echo a value.",
            parameters={"type": "object", "properties": {}},
        ),
        handler,
    )
    broker = ToolBroker(registry)

    result = broker.dispatch(OPERATION_ID, "echo.value", {}, MinimalGrant())

    assert result.ok is True
    assert calls == ["called"]


def test_malformed_schema_is_rejected_at_registration() -> None:
    with pytest.raises(ToolRegistryError):
        ToolDefinition(
            name="bad.schema",
            description="Invalid schema type.",
            parameters={"type": "object", "properties": "not-an-object"},
        )
