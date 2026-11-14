"""Broker authorisation tests: registration is not permission.

The central claim under test is negative: a tool that exists in the registry
must not run when the current grant does not name it, and the refusal must be
returned as a failed ``ToolResult`` rather than raised as an exception.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import pytest

from macp.contracts.domain import Grant, ScopeRequest
from macp.sandbox.policy import SandboxLimits
from macp.tools.broker import ToolBroker, ToolErrorCode
from macp.tools.registry import (
    ToolDefinition,
    ToolRegistry,
    ToolRegistryError,
)
from macp.tools.result import ToolResult

OPERATION_ID = "operation_" + "a" * 64

READ_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"path": {"type": "string"}},
    "required": ["path"],
    "additionalProperties": False,
}

WRITE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {"type": "string"},
        "content": {"type": "string"},
    },
    "required": ["path", "content"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class DummyGrant:
    """Stand-in for ``macp.contracts.domain.Grant`` with only the fields we read.

    Mirrors the real record's vocabulary so the broker can be tested without
    constructing a full host-issued grant.
    """

    allowed_tools: tuple[str, ...] = ()
    revocation_state: str = "active"
    expires_at: datetime | None = None
    readable_resources: tuple[str, ...] = ()
    writable_resources: tuple[str, ...] = ()


def _identity(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


def _utc_now() -> datetime:
    # ``timezone.utc`` keeps the tests runnable on Python 3.10 too.
    return datetime.now(timezone.utc)  # noqa: UP017


@pytest.fixture
def reads() -> list[dict[str, Any]]:
    """Records every handler invocation so denial can be proven by omission."""

    return []


@pytest.fixture
def registry(reads: list[dict[str, Any]]) -> ToolRegistry:
    registry = ToolRegistry()

    def read_file(**params: Any) -> str:
        reads.append(params)
        return f"contents of {params['path']}"

    def write_file(**params: Any) -> ToolResult:
        reads.append(params)
        return ToolResult(
            operation_id="handler-supplied",
            ok=True,
            exit_code=0,
            safe_summary="wrote the file",
            artifact_ids=["artifact_1"],
        )

    registry.register(
        ToolDefinition(
            name="file.read",
            description="Read a UTF-8 file inside the workspace.",
            parameters=READ_SCHEMA,
            capability="filesystem",
        ),
        read_file,
    )
    registry.register(
        ToolDefinition(
            name="file.write",
            description="Write a UTF-8 file inside the workspace.",
            parameters=WRITE_SCHEMA,
            capability="filesystem",
        ),
        write_file,
    )
    return registry


@pytest.fixture
def broker(registry: ToolRegistry) -> ToolBroker:
    return ToolBroker(registry, limits=SandboxLimits())


# ---------------------------------------------------------------------------
# The core negative claim: registered but not granted means denied.
# ---------------------------------------------------------------------------


def test_registered_tool_without_grant_is_denied(
    broker: ToolBroker, registry: ToolRegistry, reads: list[dict[str, Any]]
) -> None:
    assert registry.is_registered("file.read") is True

    result = broker.dispatch(
        OPERATION_ID, "file.read", {"path": "notes.txt"}, DummyGrant()
    )

    assert isinstance(result, ToolResult)
    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert result.operation_id == OPERATION_ID
    assert result.exit_code is None
    assert result.stdout is None
    assert result.timed_out is False
    # The handler must not have been reached at all: no side effect, no I/O.
    assert reads == []


def test_grant_for_a_different_tool_does_not_leak_authority(
    broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    grant = DummyGrant(allowed_tools=("file.write",))

    result = broker.dispatch(OPERATION_ID, "file.read", {"path": "x"}, grant)

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert reads == []


def test_missing_grant_is_denied(broker: ToolBroker, reads: list[dict[str, Any]]) -> None:
    result = broker.dispatch(OPERATION_ID, "file.read", {"path": "x"}, None)

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert reads == []


def test_empty_grant_scope_is_denied(
    broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    result = broker.dispatch(OPERATION_ID, "file.read", {"path": "x"}, {})

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert reads == []


def test_revoked_grant_is_denied(broker: ToolBroker, reads: list[dict[str, Any]]) -> None:
    grant = DummyGrant(allowed_tools=("file.read",), revocation_state="revoked")

    result = broker.dispatch(OPERATION_ID, "file.read", {"path": "x"}, grant)

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert reads == []


def test_expired_grant_is_denied(broker: ToolBroker, reads: list[dict[str, Any]]) -> None:
    grant = DummyGrant(
        allowed_tools=("file.read",),
        expires_at=_utc_now() - timedelta(seconds=1),
    )

    result = broker.dispatch(OPERATION_ID, "file.read", {"path": "x"}, grant)

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert reads == []


def test_naive_expiry_timestamp_is_treated_as_expired(
    broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    """An uncomparable timestamp is ambiguous, and ambiguity must deny."""

    grant = DummyGrant(
        allowed_tools=("file.read",),
        expires_at=datetime(2999, 1, 1),  # no tzinfo
    )

    result = broker.dispatch(OPERATION_ID, "file.read", {"path": "x"}, grant)

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert reads == []


def test_unknown_tool_is_reported_without_running_anything(
    broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    result = broker.dispatch(
        OPERATION_ID,
        "shell.exec",
        {"command": "rm -rf /"},
        DummyGrant(allowed_tools=("*",)),
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNKNOWN_TOOL
    assert reads == []


def test_wildcard_grant_does_not_authorise_everything(
    broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    """There is no implicit wildcard: ``*`` is a literal name, not a pattern."""

    result = broker.dispatch(
        OPERATION_ID, "file.read", {"path": "x"}, DummyGrant(allowed_tools=("*",))
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert reads == []


# ---------------------------------------------------------------------------
# Positive path: an authorised call runs exactly once.
# ---------------------------------------------------------------------------


def test_authorised_call_runs_the_handler_once(
    broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    result = broker.dispatch(
        OPERATION_ID,
        "file.read",
        {"path": "notes/todo.txt"},
        DummyGrant(allowed_tools=("file.read",)),
    )

    assert result.ok is True
    assert result.error_code is None
    assert result.exit_code == 0
    assert result.stdout == "contents of notes/todo.txt"
    assert result.duration_ms >= 0
    assert reads == [{"path": "notes/todo.txt"}]


def test_capability_tag_can_authorise_a_tool(
    broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    """Grants may be expressed in capability terms rather than tool names."""

    result = broker.dispatch(
        OPERATION_ID,
        "file.read",
        {"path": "x"},
        {"tool_capabilities": ("filesystem",)},
    )

    assert result.ok is True
    assert reads == [{"path": "x"}]


def test_handler_supplied_tool_result_keeps_broker_operation_id(
    broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    result = broker.dispatch(
        OPERATION_ID,
        "file.write",
        {"path": "out.txt", "content": "hello"},
        DummyGrant(allowed_tools=("file.write",)),
    )

    assert result.ok is True
    assert result.operation_id == OPERATION_ID  # not "handler-supplied"
    assert result.artifact_ids == ("artifact_1",)
    assert result.safe_summary == "wrote the file"


# ---------------------------------------------------------------------------
# Real contract integration: use A's Grant, not only the dummy.
# ---------------------------------------------------------------------------


def test_real_grant_scope_is_enforced(
    broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    grant = Grant(
        grant_id=_identity("grant"),
        issuer_id=_identity("user"),
        subject_id=_identity("agent"),
        project_id=_identity("project"),
        run_id=_identity("run"),
        tool_capabilities=("file.read",),
        delegable_subset=ScopeRequest(tool_capabilities=("file.read",)),
        expires_at=_utc_now() + timedelta(hours=1),
        policy_version="policy_v1",
    )

    allowed = broker.dispatch(OPERATION_ID, "file.read", {"path": "a"}, grant)
    denied = broker.dispatch(OPERATION_ID, "file.write", {"path": "a", "content": "b"}, grant)

    assert allowed.ok is True
    assert denied.ok is False
    assert denied.error_code == ToolErrorCode.UNAUTHORIZED
    assert reads == [{"path": "a"}]


def test_real_revoked_grant_is_denied(
    broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    grant = Grant(
        grant_id=_identity("grant"),
        issuer_id=_identity("user"),
        subject_id=_identity("agent"),
        project_id=_identity("project"),
        run_id=_identity("run"),
        tool_capabilities=("file.read",),
        delegable_subset=ScopeRequest(tool_capabilities=("file.read",)),
        expires_at=_utc_now() + timedelta(hours=1),
        policy_version="policy_v1",
        revocation_state="revoked",
        revoked_at=_utc_now(),
    )

    result = broker.dispatch(OPERATION_ID, "file.read", {"path": "a"}, grant)

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert reads == []


# ---------------------------------------------------------------------------
# Parameter validation happens before execution.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"path": 7},
        {"path": "a", "unexpected": True},
        ["path", "a"],
    ],
)
def test_invalid_parameters_are_rejected_before_execution(
    broker: ToolBroker,
    reads: list[dict[str, Any]],
    params: Any,
) -> None:
    result = broker.dispatch(
        OPERATION_ID,
        "file.read",
        params,
        DummyGrant(allowed_tools=("file.read",)),
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.INVALID_PARAMS
    assert reads == []


def test_none_parameters_are_treated_as_empty_and_fail_required_fields(
    broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    result = broker.dispatch(
        OPERATION_ID, "file.read", None, DummyGrant(allowed_tools=("file.read",))
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.INVALID_PARAMS
    assert reads == []


# ---------------------------------------------------------------------------
# Handler failures are contained, not propagated.
# ---------------------------------------------------------------------------


def test_handler_exception_becomes_a_failed_result_and_host_survives(
    broker: ToolBroker, registry: ToolRegistry
) -> None:
    def explode(**_: Any) -> str:
        raise RuntimeError("boom inside the sandbox")

    registry.register(
        ToolDefinition(
            name="file.explode",
            description="Always raises.",
            parameters={"type": "object", "properties": {}},
        ),
        explode,
    )

    failed = broker.dispatch(
        OPERATION_ID, "file.explode", {}, DummyGrant(allowed_tools=("file.explode",))
    )
    healthy = broker.dispatch(
        OPERATION_ID, "file.read", {"path": "still-works"}, DummyGrant(allowed_tools=("file.read",))
    )

    assert failed.ok is False
    assert failed.error_code == ToolErrorCode.HANDLER_ERROR
    assert failed.stderr is not None and "RuntimeError" in failed.stderr
    # The prompt-facing summary must not echo the exception text.
    assert "boom" not in failed.safe_summary
    assert healthy.ok is True


def test_missing_operation_id_does_not_raise(broker: ToolBroker, reads: list[dict[str, Any]]) -> None:
    result = broker.dispatch("", "file.read", {"path": "x"}, DummyGrant(allowed_tools=("file.read",)))

    assert result.ok is False
    assert result.error_code == ToolErrorCode.INVALID_OPERATION
    assert result.operation_id == "operation_unassigned"
    assert reads == []


# ---------------------------------------------------------------------------
# Availability is a runtime property, never an authority.
# ---------------------------------------------------------------------------


def test_unavailable_tool_is_refused_after_authorisation(
    broker: ToolBroker, registry: ToolRegistry, reads: list[dict[str, Any]]
) -> None:
    def dummy(**_: Any) -> str:
        reads.append({"called": True})
        return "should not run"

    registry.register(
        ToolDefinition(
            name="docker.run",
            description="Requires Docker.",
            parameters={"type": "object", "properties": {}},
            requires=("docker",),
        ),
        dummy,
        availability_probe=lambda: False,
    )
    grant = DummyGrant(allowed_tools=("docker.run",))

    unavailable = broker.dispatch(OPERATION_ID, "docker.run", {}, grant)
    # An explicit denial must not reveal whether the prerequisite is installed.
    unauthorised = broker.dispatch(OPERATION_ID, "docker.run", {}, DummyGrant())

    assert unavailable.ok is False
    assert unavailable.error_code == ToolErrorCode.TOOL_UNAVAILABLE
    assert unauthorised.error_code == ToolErrorCode.UNAUTHORIZED
    assert reads == []


def test_availability_probe_that_raises_is_treated_as_unavailable(
    registry: ToolRegistry,
) -> None:
    def probe() -> bool:
        raise OSError("docker socket missing")

    registry.register(
        ToolDefinition(
            name="probe.raises",
            description="Probe raises.",
            parameters={"type": "object", "properties": {}},
        ),
        lambda **_: "x",
        availability_probe=probe,
    )

    assert registry.is_registered("probe.raises") is True
    assert registry.is_available("probe.raises") is False
    assert "probe.raises" not in registry.available_names()


# ---------------------------------------------------------------------------
# Registry contract: schemas are public, handlers are not.
# ---------------------------------------------------------------------------


def test_definitions_expose_schemas_without_handlers(registry: ToolRegistry) -> None:
    definitions = registry.get_definitions()
    payload = repr(definitions)

    assert {definition["name"] for definition in definitions} == {"file.read", "file.write"}
    for definition in definitions:
        assert set(definition) == {"name", "description", "parameters"}
        assert "handler" not in definition
    assert "function read_file" not in payload


def test_definitions_can_be_filtered_by_availability(registry: ToolRegistry) -> None:
    registry.register(
        ToolDefinition(
            name="gated.tool",
            description="Off by default.",
            parameters={"type": "object", "properties": {}},
        ),
        lambda **_: "x",
        availability_probe=lambda: False,
    )

    available = registry.get_definitions(only_available=True)

    assert "gated.tool" not in {definition["name"] for definition in available}
    assert registry.is_registered("gated.tool") is True


def test_duplicate_registration_is_rejected(registry: ToolRegistry) -> None:
    with pytest.raises(ToolRegistryError):
        registry.register(
            ToolDefinition(
                name="file.read",
                description="Shadow attempt.",
                parameters={"type": "object", "properties": {}},
            ),
            lambda **_: "x",
        )


def test_replacement_is_explicit(registry: ToolRegistry) -> None:
    registry.register(
        ToolDefinition(
            name="file.read",
            description="Replacement.",
            parameters={"type": "object", "properties": {}},
        ),
        lambda **_: "x",
        replace=True,
    )

    assert len(registry) == 2


def test_invalid_tool_name_is_rejected_at_registration() -> None:
    with pytest.raises(ToolRegistryError):
        ToolDefinition(name="../escape", description="Bad name.")


def test_non_callable_handler_is_rejected(registry: ToolRegistry) -> None:
    with pytest.raises(ToolRegistryError):
        registry.register(
            ToolDefinition(name="bad.handler", description="No handler."),
            "not callable",  # type: ignore[arg-type]
        )


# ---------------------------------------------------------------------------
# Resource-scope authority: a tool grant must not become a resource grant.
# ---------------------------------------------------------------------------

RESOURCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"resource_id": {"type": "string"}},
    "required": ["resource_id"],
    "additionalProperties": False,
}

BATCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "resource_ids": {"type": "array", "items": {"type": "string"}}
    },
    "required": ["resource_ids"],
    "additionalProperties": False,
}


@pytest.fixture
def resource_broker(
    reads: list[dict[str, Any]],
) -> ToolBroker:
    """A broker whose tools declare the resource each call touches."""

    scope = ToolRegistry()

    def read_doc(**params: Any) -> str:
        reads.append(params)
        return "document body"

    def write_doc(**params: Any) -> str:
        reads.append(params)
        return "written"

    def read_many(**params: Any) -> str:
        reads.append(params)
        return "batch"

    scope.register(
        ToolDefinition(
            name="doc.read",
            description="Read one document resource.",
            parameters=RESOURCE_SCHEMA,
            resource_parameter="resource_id",
            resource_access="read",
        ),
        read_doc,
    )
    scope.register(
        ToolDefinition(
            name="doc.write",
            description="Write one document resource.",
            parameters=RESOURCE_SCHEMA,
            resource_parameter="resource_id",
            resource_access="write",
        ),
        write_doc,
    )
    scope.register(
        ToolDefinition(
            name="doc.read_many",
            description="Read several document resources.",
            parameters=BATCH_SCHEMA,
            resource_parameter="resource_ids",
            resource_access="read",
        ),
        read_many,
    )
    return ToolBroker(scope)


def test_resource_inside_readable_scope_is_allowed(
    resource_broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    grant = DummyGrant(allowed_tools=("doc.read",), readable_resources=("res_a",))

    result = resource_broker.dispatch(
        OPERATION_ID, "doc.read", {"resource_id": "res_a"}, grant
    )

    assert result.ok is True
    assert reads == [{"resource_id": "res_a"}]


def test_resource_outside_readable_scope_is_denied(
    resource_broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    """Tool authority alone is not enough: the specific resource must be granted."""

    grant = DummyGrant(allowed_tools=("doc.read",), readable_resources=("res_a",))

    result = resource_broker.dispatch(
        OPERATION_ID, "doc.read", {"resource_id": "res_b"}, grant
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert reads == []


def test_tool_grant_without_any_resource_scope_is_denied(
    resource_broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    grant = DummyGrant(allowed_tools=("doc.read",))

    result = resource_broker.dispatch(
        OPERATION_ID, "doc.read", {"resource_id": "res_a"}, grant
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert reads == []


def test_read_authority_does_not_imply_write_authority(
    resource_broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    grant = DummyGrant(allowed_tools=("doc.write",), readable_resources=("res_a",))

    result = resource_broker.dispatch(
        OPERATION_ID, "doc.write", {"resource_id": "res_a"}, grant
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert reads == []


def test_write_authority_does_not_imply_read_authority(
    resource_broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    grant = DummyGrant(allowed_tools=("doc.read",), writable_resources=("res_a",))

    result = resource_broker.dispatch(
        OPERATION_ID, "doc.read", {"resource_id": "res_a"}, grant
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert reads == []


def test_write_scope_is_checked_against_writable_resources(
    resource_broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    grant = DummyGrant(allowed_tools=("doc.write",), writable_resources=("res_a",))

    result = resource_broker.dispatch(
        OPERATION_ID, "doc.write", {"resource_id": "res_a"}, grant
    )

    assert result.ok is True
    assert reads == [{"resource_id": "res_a"}]


def test_every_resource_in_a_batch_must_be_authorised(
    resource_broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    partial = DummyGrant(
        allowed_tools=("doc.read_many",), readable_resources=("res_a",)
    )
    complete = DummyGrant(
        allowed_tools=("doc.read_many",), readable_resources=("res_a", "res_b")
    )

    denied = resource_broker.dispatch(
        OPERATION_ID, "doc.read_many", {"resource_ids": ["res_a", "res_b"]}, partial
    )
    allowed = resource_broker.dispatch(
        OPERATION_ID, "doc.read_many", {"resource_ids": ["res_a", "res_b"]}, complete
    )

    assert denied.ok is False
    assert denied.error_code == ToolErrorCode.UNAUTHORIZED
    assert allowed.ok is True
    # Only the authorised call reached the handler.
    assert reads == [{"resource_ids": ["res_a", "res_b"]}]


def test_empty_resource_list_is_denied(
    resource_broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    grant = DummyGrant(
        allowed_tools=("doc.read_many",), readable_resources=("res_a",)
    )

    result = resource_broker.dispatch(
        OPERATION_ID, "doc.read_many", {"resource_ids": []}, grant
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert reads == []


def test_missing_resource_parameter_fails_schema_validation(
    resource_broker: ToolBroker, reads: list[dict[str, Any]]
) -> None:
    grant = DummyGrant(allowed_tools=("doc.read",), readable_resources=("res_a",))

    result = resource_broker.dispatch(OPERATION_ID, "doc.read", {}, grant)

    assert result.ok is False
    assert result.error_code == ToolErrorCode.INVALID_PARAMS
    assert reads == []


def test_real_grant_resource_scope_is_enforced(resource_broker: ToolBroker) -> None:
    allowed_resource = _identity("resource")
    denied_resource = _identity("resource")
    grant = Grant(
        grant_id=_identity("grant"),
        issuer_id=_identity("user"),
        subject_id=_identity("agent"),
        project_id=_identity("project"),
        run_id=_identity("run"),
        tool_capabilities=("doc.read",),
        readable_resources=(allowed_resource,),
        delegable_subset=ScopeRequest(
            tool_capabilities=("doc.read",),
            readable_resources=(allowed_resource,),
        ),
        expires_at=_utc_now() + timedelta(hours=1),
        policy_version="policy_v1",
    )

    allowed = resource_broker.dispatch(
        OPERATION_ID, "doc.read", {"resource_id": allowed_resource}, grant
    )
    denied = resource_broker.dispatch(
        OPERATION_ID, "doc.read", {"resource_id": denied_resource}, grant
    )

    assert allowed.ok is True
    assert denied.ok is False
    assert denied.error_code == ToolErrorCode.UNAUTHORIZED


def test_resource_parameter_must_exist_in_the_schema() -> None:
    with pytest.raises(ToolRegistryError):
        ToolDefinition(
            name="bad.resource",
            description="Declares a parameter it never describes.",
            parameters={"type": "object", "properties": {}, "required": []},
            resource_parameter="resource_id",
        )


def test_resource_parameter_must_be_required() -> None:
    with pytest.raises(ToolRegistryError):
        ToolDefinition(
            name="bad.required",
            description="Resource parameter is optional.",
            parameters={
                "type": "object",
                "properties": {"resource_id": {"type": "string"}},
                "required": [],
            },
            resource_parameter="resource_id",
        )


def test_invalid_resource_access_direction_is_rejected() -> None:
    with pytest.raises(ToolRegistryError):
        ToolDefinition(
            name="bad.access",
            description="Unknown direction.",
            parameters={
                "type": "object",
                "properties": {"resource_id": {"type": "string"}},
                "required": ["resource_id"],
            },
            resource_parameter="resource_id",
            resource_access="delete",  # type: ignore[arg-type]
        )
