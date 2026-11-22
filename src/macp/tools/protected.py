"""Read-only tools for protected resources: artifacts and confirmed notes.

These exist to make one week-3 requirement testable end to end: a grant that
authorises the *tool* but not the *resource* must not download it. The broker
already enforces that rule for any tool declaring ``resource_parameter``; this
module supplies tools whose resource is an artifact or a note rather than a
workspace file, so the denial can be demonstrated against the same code path a
reviewer or a downstream worker would use.

The stores are injected and read-only. This module owns neither artifact
persistence nor note semantics — it never writes, never lists directories, and
never invents an identifier.
"""

from __future__ import annotations

from collections.abc import Mapping

from macp.tools.registry import ToolDefinition, ToolRegistry
from macp.tools.result import ToolResult

__all__ = ["register_protected_resource_tools"]

_ARTIFACT_SCHEMA = {
    "type": "object",
    "properties": {
        "artifact_id": {"type": "string", "minLength": 1, "maxLength": 256},
    },
    "required": ["artifact_id"],
    "additionalProperties": False,
}

_NOTE_SCHEMA = {
    "type": "object",
    "properties": {
        "note_id": {"type": "string", "minLength": 1, "maxLength": 256},
    },
    "required": ["note_id"],
    "additionalProperties": False,
}


def _not_found(kind: str) -> ToolResult:
    # Deliberately uniform: the caller learns that the id is unknown, not
    # whether it exists but is out of scope. Scope denial is reported by the
    # broker before the handler runs, so this branch is only about absence.
    return ToolResult(
        operation_id="protected",
        ok=False,
        error_code="RESOURCE_NOT_FOUND",
        safe_summary=f"The requested {kind} is not available.",
    )


def register_protected_resource_tools(
    registry: ToolRegistry,
    *,
    artifacts: Mapping[str, bytes],
    notes: Mapping[str, str],
) -> None:
    """Register ``artifact.read`` and ``note.read`` over injected stores.

    Both tools declare a required resource parameter, so every call is checked
    against the grant's readable resources before the handler is reached. A
    grant that lists the tool but not the identifier is refused with
    ``UNAUTHORIZED`` and the handler never sees the request.
    """

    artifact_store = dict(artifacts)
    note_store = dict(notes)

    def read_artifact(artifact_id: str) -> ToolResult:
        content = artifact_store.get(artifact_id)
        if content is None:
            return _not_found("artifact")
        return ToolResult(
            operation_id="protected",
            ok=True,
            exit_code=0,
            stdout=bytes(content).decode("utf-8", errors="replace"),
            safe_summary=f"Read artifact of {len(content)} bytes.",
        )

    def read_note(note_id: str) -> ToolResult:
        text = note_store.get(note_id)
        if text is None:
            return _not_found("note")
        return ToolResult(
            operation_id="protected",
            ok=True,
            exit_code=0,
            stdout=str(text),
            safe_summary="Read one confirmed note.",
        )

    registry.register(
        ToolDefinition(
            name="artifact.read",
            description="Read one exported artifact by identifier.",
            parameters=_ARTIFACT_SCHEMA,
            capability="artifacts",
            resource_parameter="artifact_id",
            resource_access="read",
            resource_kind="artifact",
        ),
        read_artifact,
    )
    registry.register(
        ToolDefinition(
            name="note.read",
            description="Read one confirmed note by identifier.",
            parameters=_NOTE_SCHEMA,
            capability="notes",
            resource_parameter="note_id",
            resource_access="read",
            resource_kind="note",
        ),
        read_note,
    )
