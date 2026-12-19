"""Week-3 scope denial for protected downloads.

A grant can name the tool and still not name the artifact or note. These tests
pin that separation: the broker refuses with ``UNAUTHORIZED`` before the handler
runs, the direction of the grant matters, and a genuinely unknown identifier is
reported differently from an unauthorised one.
"""

from __future__ import annotations

from typing import Any

import pytest

from macp.tools.broker import ToolBroker, ToolErrorCode
from macp.tools.protected import register_protected_resource_tools
from macp.tools.registry import ToolDefinition, ToolRegistry, ToolRegistryError

OPERATION_ID = "operation_" + "f" * 64

_ARTIFACTS = {"artifact_a": b"report body", "artifact_b": b"other body"}
_NOTES = {"note_a": "reviewer note", "note_b": "second note"}


def _broker() -> ToolBroker:
    registry = ToolRegistry()
    register_protected_resource_tools(registry, artifacts=_ARTIFACTS, notes=_NOTES)
    return ToolBroker(registry)


def test_granted_artifact_is_readable() -> None:
    result = _broker().dispatch(
        OPERATION_ID,
        "artifact.read",
        {"artifact_id": "artifact_a"},
        {"allowed_tools": ("artifact.read",), "readable_resources": ("artifact_a",)},
    )

    assert result.ok is True
    assert result.stdout == "report body"


def test_ungranted_artifact_is_denied() -> None:
    result = _broker().dispatch(
        OPERATION_ID,
        "artifact.read",
        {"artifact_id": "artifact_b"},
        {"allowed_tools": ("artifact.read",), "readable_resources": ("artifact_a",)},
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert result.stdout is None


def test_tool_scope_alone_does_not_download_an_artifact() -> None:
    """The failure this whole check exists for: a tool grant is not a data grant."""

    result = _broker().dispatch(
        OPERATION_ID,
        "artifact.read",
        {"artifact_id": "artifact_a"},
        {"allowed_tools": ("artifact.read",)},
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED


def test_write_scope_does_not_grant_a_download() -> None:
    result = _broker().dispatch(
        OPERATION_ID,
        "artifact.read",
        {"artifact_id": "artifact_a"},
        {
            "allowed_tools": ("artifact.read",),
            "writable_resources": ("artifact_a",),
        },
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED


def test_granted_note_is_readable_and_ungranted_note_is_denied() -> None:
    broker = _broker()
    grant = {"allowed_tools": ("note.read",), "readable_resources": ("note_a",)}

    allowed = broker.dispatch(
        OPERATION_ID, "note.read", {"note_id": "note_a"}, grant
    )
    denied = broker.dispatch(
        OPERATION_ID, "note.read", {"note_id": "note_b"}, grant
    )

    assert allowed.ok is True
    assert allowed.stdout == "reviewer note"
    assert denied.error_code == ToolErrorCode.UNAUTHORIZED


def test_unknown_but_authorised_identifier_is_reported_separately() -> None:
    result = _broker().dispatch(
        OPERATION_ID,
        "artifact.read",
        {"artifact_id": "artifact_x"},
        {"allowed_tools": ("artifact.read",), "readable_resources": ("artifact_x",)},
    )

    assert result.ok is False
    assert result.error_code == "RESOURCE_NOT_FOUND"


@pytest.mark.parametrize(
    ("tool", "params", "kind"),
    [
        ("artifact.read", {"artifact_id": "artifact_b"}, "artifact"),
        ("note.read", {"note_id": "note_b"}, "note"),
    ],
)
def test_denial_names_the_resource_kind(
    tool: str, params: dict[str, Any], kind: str
) -> None:
    result = _broker().dispatch(
        OPERATION_ID,
        tool,
        params,
        {"allowed_tools": (tool,), "readable_resources": ("only_this",)},
    )

    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert kind in result.safe_summary


def test_resource_kind_must_be_supported() -> None:
    with pytest.raises(ToolRegistryError):
        ToolDefinition(
            name="artifact.read",
            description="Read.",
            parameters={
                "type": "object",
                "properties": {"artifact_id": {"type": "string"}},
                "required": ["artifact_id"],
            },
            resource_parameter="artifact_id",
            resource_kind="binary",  # type: ignore[arg-type]
        )


def test_artifacts_are_returned_as_immutable_copies() -> None:
    """A caller mutating its own mapping cannot change what the tool returns."""

    artifacts = {"artifact_a": b"original"}
    registry = ToolRegistry()
    register_protected_resource_tools(registry, artifacts=artifacts, notes={})
    artifacts["artifact_a"] = b"mutated"

    result = ToolBroker(registry).dispatch(
        OPERATION_ID,
        "artifact.read",
        {"artifact_id": "artifact_a"},
        {"allowed_tools": ("artifact.read",), "readable_resources": ("artifact_a",)},
    )

    assert result.stdout == "original"


# ---------------------------------------------------------------------------
# The real Grant contract.
#
# The cases above use the compatibility dictionary. A typed ``Grant`` carries
# host-issued ``ResourceId`` values, while ``artifact.read`` takes an
# ``ArtifactId``; the two are different namespaces. Without a host resolver the
# valid typed grant must be denied, and with the intended mapping it must be
# allowed — otherwise "granted" only ever meant "the dictionary happened to use
# the same spelling".
# ---------------------------------------------------------------------------

from datetime import UTC, datetime, timedelta

from macp.contracts.domain import Grant, ScopeRequest
from macp.runtime.engine import stable_id

_ARTIFACT_RESOURCE = stable_id("resource", "artifact-a")


def _typed_grant(
    *, readable: tuple[str, ...] = (_ARTIFACT_RESOURCE,)
) -> Grant:
    scope = ScopeRequest(
        tool_capabilities=("artifact.read",),
        readable_resources=readable,
        writable_resources=(),
    )
    return Grant(
        grant_id=stable_id("grant", "week3-scope"),
        issuer_id=stable_id("agent", "root"),
        subject_id=stable_id("agent", "worker"),
        project_id=stable_id("project", "week3-scope"),
        run_id=stable_id("run", "week3-scope"),
        **scope.model_dump(),
        delegable_subset=scope,
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
        policy_version="scope_v1",
    )


def _resolving_broker(*, resolve) -> ToolBroker:
    registry = ToolRegistry()
    register_protected_resource_tools(
        registry,
        artifacts=_ARTIFACTS,
        notes=_NOTES,
        artifact_resource=resolve,
    )
    return ToolBroker(registry)


def test_a_typed_grant_is_allowed_through_its_host_resolver() -> None:
    broker = _resolving_broker(
        resolve=lambda artifact_id: (
            _ARTIFACT_RESOURCE if artifact_id == "artifact_a" else None
        )
    )

    result = broker.dispatch(
        OPERATION_ID,
        "artifact.read",
        {"artifact_id": "artifact_a"},
        _typed_grant(),
    )

    assert result.ok is True
    assert result.stdout == "report body"


def test_a_typed_grant_cannot_be_satisfied_by_the_raw_artifact_id() -> None:
    """No resolver: the artifact id is not the resource id a Grant carries."""

    broker = _resolving_broker(resolve=None)

    result = broker.dispatch(
        OPERATION_ID,
        "artifact.read",
        {"artifact_id": "artifact_a"},
        _typed_grant(),
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert result.stdout is None


def test_a_typed_grant_naming_another_resource_is_denied() -> None:
    broker = _resolving_broker(
        resolve=lambda artifact_id: (
            _ARTIFACT_RESOURCE if artifact_id == "artifact_a" else None
        )
    )

    result = broker.dispatch(
        OPERATION_ID,
        "artifact.read",
        {"artifact_id": "artifact_b"},
        _typed_grant(),
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED


def test_a_resolver_that_raises_denies_rather_than_falls_back() -> None:
    """A broken adapter must not hand the raw id through as authorised."""

    def explode(_artifact_id: str) -> str | None:
        raise RuntimeError("host registry unavailable")

    broker = _resolving_broker(resolve=explode)

    result = broker.dispatch(
        OPERATION_ID,
        "artifact.read",
        {"artifact_id": "artifact_a"},
        _typed_grant(),
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
