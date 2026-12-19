"""Week-2 review regressions: tool resource scope and the generation fence.

Two findings from a real-runtime review:

* the file and Python tools registered no resource binding, so a grant that
  named the tool authorised *any* workspace path — containment is not
  authorisation;
* the second generation check compared the same two caller-supplied integers,
  so it could not observe a generation advance during the availability probe.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from macp.sandbox.docker import DockerAvailability, SandboxRequest, SandboxRunResult
from macp.tools.broker import PublicationCandidate, ToolBroker, ToolErrorCode
from macp.tools.file_tools import register_file_tools
from macp.tools.python_tool import register_python_tool
from macp.tools.registry import (
    ResourceBinding,
    ToolDefinition,
    ToolRegistry,
    ToolRegistryError,
)
from macp.tools.result import ToolResult
from macp.tools.workspace import PrivateWorkspace

OPERATION_ID = "operation_" + "c" * 64

USABLE = DockerAvailability("test", "test", "1.0", True, "")


class _Executor:
    """Records whether the sandbox was asked to run anything."""

    def __init__(self, artifacts: dict[str, bytes] | None = None) -> None:
        self.requests: list[SandboxRequest] = []
        self.artifacts = artifacts or {}

    def availability(self, *, refresh: bool = False) -> DockerAvailability:
        return USABLE

    def run(
        self, request: SandboxRequest, *, cancellation: Any = None
    ) -> SandboxRunResult:
        self.requests.append(request)
        return SandboxRunResult(
            ok=True,
            exit_code=0,
            stdout="ran",
            stderr="",
            timed_out=False,
            duration_ms=1,
            artifacts=self.artifacts,
        )


@pytest.fixture
def workspace(tmp_path: Path) -> PrivateWorkspace:
    root = tmp_path / "ws"
    root.mkdir()
    workspace = PrivateWorkspace(root)
    workspace.write_bytes("main.py", b"print(1)\n")
    workspace.write_bytes("notes.txt", b"private notes")
    return workspace


# ---------------------------------------------------------------------------
# File tools: the grant must name the path.
# ---------------------------------------------------------------------------


def test_tool_scope_alone_does_not_read_a_file(workspace: PrivateWorkspace) -> None:
    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    broker = ToolBroker(registry)

    result = broker.dispatch(
        OPERATION_ID,
        "file.read",
        {"path": "notes.txt"},
        {"allowed_tools": ("file.read",)},
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert result.stdout is None


def test_grant_for_one_path_does_not_read_another(workspace: PrivateWorkspace) -> None:
    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    broker = ToolBroker(registry)

    result = broker.dispatch(
        OPERATION_ID,
        "file.read",
        {"path": "notes.txt"},
        {"allowed_tools": ("file.read",), "readable_resources": ("main.py",)},
    )

    assert result.error_code == ToolErrorCode.UNAUTHORIZED


def test_granted_path_is_readable(workspace: PrivateWorkspace) -> None:
    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    broker = ToolBroker(registry)

    result = broker.dispatch(
        OPERATION_ID,
        "file.read",
        {"path": "notes.txt"},
        {"allowed_tools": ("file.read",), "readable_resources": ("notes.txt",)},
    )

    assert result.ok is True
    assert result.stdout == "private notes"


def test_read_scope_does_not_authorise_a_write(workspace: PrivateWorkspace) -> None:
    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    broker = ToolBroker(registry)

    result = broker.dispatch(
        OPERATION_ID,
        "file.write",
        {"path": "notes.txt", "content": "overwritten"},
        {"allowed_tools": ("file.write",), "readable_resources": ("notes.txt",)},
    )

    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert workspace.read_bytes("notes.txt") == b"private notes"


def test_write_scope_does_not_authorise_a_read(workspace: PrivateWorkspace) -> None:
    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    broker = ToolBroker(registry)

    result = broker.dispatch(
        OPERATION_ID,
        "file.read",
        {"path": "notes.txt"},
        {"allowed_tools": ("file.read",), "writable_resources": ("notes.txt",)},
    )

    assert result.error_code == ToolErrorCode.UNAUTHORIZED


def test_listing_needs_read_scope_on_the_directory(workspace: PrivateWorkspace) -> None:
    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    broker = ToolBroker(registry)

    denied = broker.dispatch(
        OPERATION_ID, "file.list", {"path": "."}, {"allowed_tools": ("file.list",)}
    )
    allowed = broker.dispatch(
        OPERATION_ID,
        "file.list",
        {"path": "."},
        {"allowed_tools": ("file.list",), "readable_resources": (".",)},
    )

    assert denied.error_code == ToolErrorCode.UNAUTHORIZED
    assert allowed.ok is True


# ---------------------------------------------------------------------------
# python.run: one binding for the script, one for the destinations.
# ---------------------------------------------------------------------------


def _python_broker(
    workspace: PrivateWorkspace,
    *,
    artifacts: dict[str, bytes] | None = None,
) -> tuple[ToolBroker, _Executor]:
    registry = ToolRegistry()
    executor = _Executor(artifacts)
    register_python_tool(registry, workspace, executor)  # type: ignore[arg-type]
    return ToolBroker(registry), executor


def test_script_scope_does_not_authorise_artifact_writes(
    workspace: PrivateWorkspace,
) -> None:
    broker, executor = _python_broker(workspace)

    result = broker.dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "main.py", "artifact_paths": ["out.txt"]},
        {"allowed_tools": ("python.run",), "readable_resources": ("main.py",)},
    )

    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert executor.requests == []


def test_artifact_scope_does_not_authorise_reading_the_script(
    workspace: PrivateWorkspace,
) -> None:
    broker, executor = _python_broker(workspace)

    result = broker.dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "main.py", "artifact_paths": ["out.txt"]},
        {
            "allowed_tools": ("python.run",),
            "writable_resources": ("out.txt",),
        },
    )

    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert executor.requests == []


def test_both_scopes_allow_the_call(workspace: PrivateWorkspace) -> None:
    broker, executor = _python_broker(workspace)

    result = broker.dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "main.py", "artifact_paths": ["out.txt"]},
        {
            "allowed_tools": ("python.run",),
            "readable_resources": ("main.py",),
            "writable_resources": ("out.txt",),
        },
    )

    assert result.ok is True
    assert len(executor.requests) == 1


def test_no_artifact_destinations_needs_no_write_scope(
    workspace: PrivateWorkspace,
) -> None:
    broker, executor = _python_broker(workspace)

    result = broker.dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "main.py"},
        {"allowed_tools": ("python.run",), "readable_resources": ("main.py",)},
    )

    assert result.ok is True
    assert len(executor.requests) == 1


def test_live_grant_is_reloaded_before_artifact_publication(
    workspace: PrivateWorkspace,
) -> None:
    broker, _ = _python_broker(workspace, artifacts={"out.txt": b"new"})
    original = {
        "allowed_tools": ("python.run",),
        "readable_resources": ("main.py",),
        "writable_resources": ("out.txt",),
    }
    current = {"allowed_tools": ("python.run",), "readable_resources": ("main.py",)}

    result = broker.dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "main.py", "artifact_paths": ["out.txt"]},
        original,
        grant_source=lambda: current,
    )

    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert result.artifact_ids == ()
    assert not (workspace.root / "out.txt").exists()


def test_unreadable_live_grant_denies_publication(workspace: PrivateWorkspace) -> None:
    broker, _ = _python_broker(workspace, artifacts={"out.txt": b"new"})

    def unreadable() -> Any:
        raise RuntimeError("grant store unavailable")

    result = broker.dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "main.py", "artifact_paths": ["out.txt"]},
        {
            "allowed_tools": ("python.run",),
            "readable_resources": ("main.py",),
            "writable_resources": ("out.txt",),
        },
        grant_source=unreadable,
    )

    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert not (workspace.root / "out.txt").exists()


def test_shared_publication_lock_serializes_revocation_and_commit() -> None:
    registry = ToolRegistry()
    entered_handler = threading.Event()
    committed: list[bool] = []

    def commit() -> ToolResult:
        committed.append(True)
        return ToolResult(
            operation_id=OPERATION_ID,
            ok=True,
            exit_code=0,
            safe_summary="Published.",
        )

    def handler() -> PublicationCandidate:
        entered_handler.set()
        return PublicationCandidate(
            result=ToolResult(
                operation_id=OPERATION_ID,
                ok=True,
                exit_code=0,
                safe_summary="Candidate.",
            ),
            commit=commit,
        )

    registry.register(
        ToolDefinition(name="artifact.publish", description="Publish."),
        handler,
    )
    publication_lock = threading.RLock()
    broker = ToolBroker(registry, publication_lock=publication_lock)
    grant: dict[str, Any] = {"allowed_tools": ("artifact.publish",)}
    result: list[ToolResult] = []

    with publication_lock:
        worker = threading.Thread(
            target=lambda: result.append(
                broker.dispatch(
                    OPERATION_ID,
                    "artifact.publish",
                    {},
                    grant,
                    grant_source=lambda: grant,
                )
            )
        )
        worker.start()
        assert entered_handler.wait(timeout=2)
        grant["revocation_state"] = "revoked"

    worker.join(timeout=2)

    assert not worker.is_alive()
    assert result[0].error_code == ToolErrorCode.UNAUTHORIZED
    assert committed == []


def test_conflicting_duplicate_binding_is_a_registration_error() -> None:
    with pytest.raises(ToolRegistryError):
        ToolDefinition(
            name="doc.read",
            description="Read.",
            parameters={
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
            resource_parameter="path",
            resource_access="read",
            resources=(ResourceBinding(parameter="path", access="write"),),
        )


# ---------------------------------------------------------------------------
# Generation fence.
# ---------------------------------------------------------------------------

_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}


def _fenced_broker(
    counter: dict[str, int], calls: list[str], *, advance_by: int = 1
) -> ToolBroker:
    registry = ToolRegistry()

    def handler(**_: Any) -> str:
        calls.append("called")
        return "ok"

    def advance() -> bool:
        # Models a host generation bump while the availability probe runs.
        counter["value"] += advance_by
        return True

    registry.register(
        ToolDefinition(name="echo.value", description="Echo.", parameters=_SCHEMA),
        handler,
        availability_probe=advance,
    )
    return ToolBroker(registry)


def test_generation_advance_during_the_probe_is_refused() -> None:
    calls: list[str] = []
    counter = {"value": 1}
    broker = _fenced_broker(counter, calls)

    result = broker.dispatch(
        OPERATION_ID,
        "echo.value",
        {},
        {"allowed_tools": ("echo.value",)},
        generation=1,
        generation_source=lambda: counter["value"],
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.STALE_GENERATION
    assert calls == []


def test_stable_generation_still_runs() -> None:
    calls: list[str] = []
    counter = {"value": 7}
    broker = _fenced_broker(counter, calls, advance_by=0)

    result = broker.dispatch(
        OPERATION_ID,
        "echo.value",
        {},
        {"allowed_tools": ("echo.value",)},
        generation=7,
        generation_source=lambda: counter["value"],
    )

    assert result.ok is True
    assert calls == ["called"]


def test_unreadable_generation_source_denies() -> None:
    calls: list[str] = []
    broker = _fenced_broker({"value": 1}, calls)

    def broken() -> int:
        raise RuntimeError("host store offline")

    result = broker.dispatch(
        OPERATION_ID,
        "echo.value",
        {},
        {"allowed_tools": ("echo.value",)},
        generation=1,
        generation_source=broken,
    )

    assert result.error_code == ToolErrorCode.STALE_GENERATION
    assert calls == []


def test_boolean_generation_from_the_source_is_refused() -> None:
    calls: list[str] = []
    broker = _fenced_broker({"value": 1}, calls)

    result = broker.dispatch(
        OPERATION_ID,
        "echo.value",
        {},
        {"allowed_tools": ("echo.value",)},
        generation=1,
        generation_source=lambda: True,
    )

    assert result.error_code == ToolErrorCode.STALE_GENERATION
    assert calls == []
