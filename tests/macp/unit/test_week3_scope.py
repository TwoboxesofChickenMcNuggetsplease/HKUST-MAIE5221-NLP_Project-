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
