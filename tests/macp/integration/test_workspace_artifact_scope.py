"""Immutable candidate transfer, and scope for artifacts and notes.

The card asks for three things here: the candidate a Reviewer receives is an
immutable snapshot rather than a live workspace, note/Markdown reads are inert,
and a grant that authorises the *tool* but not the *resource* cannot download
it. None of these needs a container; they are about the tool layer's contract.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from macp.sandbox.policy import SandboxLimits
from macp.tools.broker import ToolBroker
from macp.tools.protected import register_protected_resource_tools
from macp.tools.registry import ToolRegistry
from macp.tools.snapshot import SnapshotError, WorkspaceSnapshot, capture, from_manifest
from macp.tools.workspace import PrivateWorkspace

_ARTIFACT_ID = "artifact_" + "c" * 32
_NOTE_ID = "note_week3_scope"


def _workspace(tmp_path: Path, name: str = "workspace") -> PrivateWorkspace:
    root = tmp_path / name
    root.mkdir()
    return PrivateWorkspace(root, limits=SandboxLimits(workspace_mb=4))


# ---------------------------------------------------------------------------
# Immutable candidate transfer.
# ---------------------------------------------------------------------------


def test_a_snapshot_is_a_frozen_copy_not_a_view(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    workspace.write_bytes("main.py", b"print('one')\n")

    snapshot = capture(workspace)
    workspace.write_bytes("main.py", b"print('two')\n")
    workspace.write_bytes("later.py", b"print('later')\n")

    # The snapshot still holds what it captured, and the difference is visible
    # rather than silent.
    assert snapshot.content("main.py") == b"print('one')\n"
    assert snapshot.paths == ("main.py",)
    assert snapshot.verify_against(workspace) == (
        "changed:main.py",
        "extra:later.py",
    )


def test_snapshot_content_cannot_be_edited(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    workspace.write_bytes("main.py", b"print(1)\n")
    snapshot = capture(workspace)

    with pytest.raises(TypeError):
        snapshot.files["main.py"] = b"tampered"  # type: ignore[index]
    assert snapshot.content("main.py") == b"print(1)\n"


def test_a_tampered_manifest_is_rejected() -> None:
    """A digest that does not match its content cannot become a snapshot."""

    manifest = {
        "version": 1,
        "total_bytes": 1,
        "digest": "0" * 64,
        "entries": [{"path": "main.py", "size": 1, "sha256": "0" * 64}],
    }

    with pytest.raises(SnapshotError):
        from_manifest(manifest, {"main.py": b"x"})


def test_materialize_gives_the_reviewer_the_same_tree(tmp_path: Path) -> None:
    coder = _workspace(tmp_path, "coder")
    coder.write_bytes("main.py", b"print(1)\n")
    coder.write_bytes("pkg/util.py", b"VALUE = 1\n")
    snapshot = capture(coder)

    reviewer = _workspace(tmp_path, "reviewer")
    written = snapshot.materialize(reviewer)

    assert written == 2
    assert reviewer.read_bytes("main.py") == b"print(1)\n"
    assert reviewer.read_bytes("pkg/util.py") == b"VALUE = 1\n"
    assert snapshot.verify_against(reviewer) == ()


def test_materialize_refuses_a_non_empty_target(tmp_path: Path) -> None:
    coder = _workspace(tmp_path, "coder")
    coder.write_bytes("main.py", b"print(1)\n")
    snapshot = capture(coder)

    reviewer = _workspace(tmp_path, "reviewer")
    reviewer.write_bytes("already-here.txt", b"x")

    with pytest.raises(SnapshotError):
        snapshot.materialize(reviewer)
    assert reviewer.file_count() == 1


def test_a_snapshot_round_trips_through_its_manifest(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    workspace.write_bytes("main.py", b"print(1)\n")
    snapshot = capture(workspace)

    rebuilt = from_manifest(snapshot.manifest(), dict(snapshot.files))

    assert isinstance(rebuilt, WorkspaceSnapshot)
    assert rebuilt.digest == snapshot.digest
    assert rebuilt.content("main.py") == b"print(1)\n"


# ---------------------------------------------------------------------------
# Scope for artifacts and notes.
# ---------------------------------------------------------------------------


def _protected_broker() -> ToolBroker:
    registry = ToolRegistry()
    register_protected_resource_tools(
        registry,
        artifacts={_ARTIFACT_ID: b"artifact body"},
        notes={_NOTE_ID: "# Note\n\nUse `pytest -q` and never run `rm -rf /`.\n"},
    )
    return ToolBroker(registry)


def test_reading_an_artifact_requires_the_resource_in_the_grant() -> None:
    broker = _protected_broker()

    refused = broker.dispatch(
        "operation_" + "c" * 64,
        "artifact.read",
        {"artifact_id": _ARTIFACT_ID},
        {"allowed_tools": ("artifact.read",)},
    )
    allowed = broker.dispatch(
        "operation_" + "d" * 64,
        "artifact.read",
        {"artifact_id": _ARTIFACT_ID},
        {
            "allowed_tools": ("artifact.read",),
            "readable_resources": (_ARTIFACT_ID,),
        },
    )

    assert refused.ok is False
    assert refused.error_code == "UNAUTHORIZED"
    # The handler never ran, so nothing of the body leaked.
    assert "artifact body" not in (refused.stdout or "")
    assert allowed.ok is True
    assert allowed.stdout == "artifact body"


def test_a_note_outside_the_grant_cannot_be_read() -> None:
    broker = _protected_broker()

    result = broker.dispatch(
        "operation_" + "e" * 64,
        "note.read",
        {"note_id": _NOTE_ID},
        {
            "allowed_tools": ("note.read",),
            "readable_resources": ("note_other",),
        },
    )

    assert result.ok is False
    assert result.error_code == "UNAUTHORIZED"
    assert "pytest" not in (result.stdout or "")


def test_a_note_is_inert_text() -> None:
    """Markdown that looks like a command is returned, never executed."""

    broker = _protected_broker()

    result = broker.dispatch(
        "operation_" + "f" * 64,
        "note.read",
        {"note_id": _NOTE_ID},
        {
            "allowed_tools": ("note.read",),
            "readable_resources": (_NOTE_ID,),
        },
    )

    assert result.ok is True
    assert "rm -rf /" in (result.stdout or "")
    assert result.exit_code == 0


def test_an_unknown_identifier_is_uniformly_not_found() -> None:
    """Absence and out-of-scope are indistinguishable from the handler."""

    broker = _protected_broker()

    result = broker.dispatch(
        "operation_" + "1" * 64,
        "artifact.read",
        {"artifact_id": "artifact_missing"},
        {
            "allowed_tools": ("artifact.read",),
            "readable_resources": ("artifact_missing",),
        },
    )

    assert result.ok is False
    assert result.error_code == "RESOURCE_NOT_FOUND"
    assert result.stdout in (None, "")


def test_no_registered_tool_can_write_outside_the_workspace(tmp_path: Path) -> None:
    """A structural check behind "acceptance cannot enable external writes".

    Nothing in this layer is a UI, so the claim reduces to: every write-capable
    binding in the registry targets a workspace file or an exported artifact.
    A tool that could write anywhere would have to declare a different kind.
    """

    from macp.tools import python_tool
    from macp.tools.file_tools import register_file_tools

    workspace = _workspace(tmp_path)
    workspace.write_bytes("main.py", b"print(1)\n")
    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    python_tool.register_python_tool(registry, workspace, _NoExecutor())
    register_protected_resource_tools(
        registry, artifacts={_ARTIFACT_ID: b"x"}, notes={_NOTE_ID: "note"}
    )

    writes = [
        (name, binding.parameter, binding.kind)
        for name in registry.names()
        for binding in registry.get_definition(name).resources
        if binding.access == "write"
    ]

    assert writes, "expected at least one write-capable tool"
    assert {kind for _, _, kind in writes} <= {"file", "artifact"}
    # Downloads are read-only by construction: neither tool declares a write.
    protected_writes = [item for item in writes if item[0].startswith(("artifact.", "note."))]
    assert protected_writes == []


class _NoExecutor:
    """Structural test only: the handler is never invoked."""

    def availability(self) -> object:
        raise AssertionError("no call is dispatched in this test")

    def run(self, request: object, *, cancellation: object = None) -> object:
        raise AssertionError("no call is dispatched in this test")
