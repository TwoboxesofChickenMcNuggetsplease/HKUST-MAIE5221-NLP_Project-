"""Deterministic integration tests for the week-2 tool broker path.

These run without Docker. They prove that file tools, the python tool's refusal
path, generation fencing, deadlines, and output bounds all behave through
``ToolBroker.dispatch`` rather than by calling handlers directly.

Real container isolation is covered separately in
``test_workspace_isolation.py`` behind the ``sandbox`` marker.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from macp.sandbox.docker import DockerAvailability, SandboxRequest, SandboxRunResult
from macp.tools.broker import ToolBroker, ToolErrorCode
from macp.tools.file_tools import register_file_tools
from macp.tools.python_tool import register_python_tool
from macp.tools.registry import ToolDefinition, ToolRegistry
from macp.tools.workspace import PrivateWorkspace

OPERATION_ID = "operation_" + "a" * 64


@dataclass
class FakeExecutor:
    """Duck-typed stand-in for ``DockerExecutor``."""

    result: SandboxRunResult
    usable: bool = True
    requests: list[SandboxRequest] = field(default_factory=list)

    def availability(self, *, refresh: bool = False) -> DockerAvailability:
        return DockerAvailability("test", "test", "1.0", self.usable, "")

    def run(
        self, request: SandboxRequest, *, cancellation: Any = None
    ) -> SandboxRunResult:
        self.requests.append(request)
        return self.result


def _ok_result(**overrides: Any) -> SandboxRunResult:
    fields: dict[str, Any] = {
        "ok": True,
        "exit_code": 0,
        "stdout": "",
        "stderr": "",
        "timed_out": False,
        "duration_ms": 1,
    }
    fields.update(overrides)
    return SandboxRunResult(**fields)


@pytest.fixture
def workspace(tmp_path: Path) -> PrivateWorkspace:
    root = tmp_path / "workspace"
    root.mkdir()
    return PrivateWorkspace(root)


@pytest.fixture
def wiring(workspace: PrivateWorkspace) -> tuple[ToolBroker, FakeExecutor]:
    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    executor = FakeExecutor(_ok_result())
    register_python_tool(registry, workspace, executor)
    return ToolBroker(registry), executor


#: Every workspace path these plumbing tests touch. The scope is listed
#: explicitly rather than wildcarded, so a broken scope check fails here too.
_ALL_PATHS = (
    ".",
    "a.txt",
    "b.txt",
    "main.py",
    "missing.txt",
    "notes/todo.txt",
    "out.txt",
    "x.txt",
)


def _grant(
    *tools: str,
    read: tuple[str, ...] = _ALL_PATHS,
    write: tuple[str, ...] = _ALL_PATHS,
) -> dict[str, Any]:
    return {
        "allowed_tools": tools,
        "readable_resources": read,
        "writable_resources": write,
    }


# ---------------------------------------------------------------------------
# File tools through the broker.
# ---------------------------------------------------------------------------


def test_authorised_write_then_read(wiring: tuple[ToolBroker, FakeExecutor]) -> None:
    broker, _ = wiring

    wrote = broker.dispatch(
        OPERATION_ID,
        "file.write",
        {"path": "notes/todo.txt", "content": "buy milk"},
        _grant("file.write"),
    )
    read = broker.dispatch(
        OPERATION_ID,
        "file.read",
        {"path": "notes/todo.txt"},
        _grant("file.read"),
    )

    assert wrote.ok is True
    assert read.ok is True
    assert read.stdout == "buy milk"


def test_file_tool_requires_grant(wiring: tuple[ToolBroker, FakeExecutor]) -> None:
    broker, _ = wiring

    result = broker.dispatch(
        OPERATION_ID, "file.read", {"path": "x.txt"}, _grant("file.write")
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED


def test_traversal_is_refused(wiring: tuple[ToolBroker, FakeExecutor]) -> None:
    """A traversal is refused before any read.

    The path is also outside the grant, so the refusal happens at the scope
    check; the handler-level rejection is covered separately below with a grant
    that (wrongly) permits the traversing path.
    """

    broker, _ = wiring

    result = broker.dispatch(
        OPERATION_ID, "file.read", {"path": "../secret.txt"}, _grant("file.read")
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.UNAUTHORIZED
    assert result.stdout is None


def test_traversal_is_still_rejected_by_the_handler(
    wiring: tuple[ToolBroker, FakeExecutor]
) -> None:
    """Containment holds even when the grant names the traversing path."""

    broker, _ = wiring

    result = broker.dispatch(
        OPERATION_ID,
        "file.read",
        {"path": "../secret.txt"},
        _grant("file.read", read=("../secret.txt",)),
    )

    assert result.ok is False
    assert result.error_code == "PATH_REJECTED"


def test_missing_file_is_a_typed_failure(
    wiring: tuple[ToolBroker, FakeExecutor]
) -> None:
    broker, _ = wiring

    result = broker.dispatch(
        OPERATION_ID, "file.read", {"path": "missing.txt"}, _grant("file.read")
    )

    assert result.ok is False
    assert result.error_code == "WORKSPACE_ERROR"


def test_list_returns_sorted_entries(
    wiring: tuple[ToolBroker, FakeExecutor]
) -> None:
    broker, _ = wiring
    broker.dispatch(
        OPERATION_ID,
        "file.write",
        {"path": "b.txt", "content": "b"},
        _grant("file.write"),
    )
    broker.dispatch(
        OPERATION_ID,
        "file.write",
        {"path": "a.txt", "content": "a"},
        _grant("file.write"),
    )

    result = broker.dispatch(
        OPERATION_ID, "file.list", {"path": "."}, _grant("file.list")
    )

    assert result.ok is True
    assert result.stdout == "a.txt\nb.txt"


def test_invalid_parameters_never_reach_the_handler(
    wiring: tuple[ToolBroker, FakeExecutor]
) -> None:
    broker, _ = wiring

    result = broker.dispatch(
        OPERATION_ID, "file.read", {"content": "x"}, _grant("file.read")
    )

    assert result.error_code == ToolErrorCode.INVALID_PARAMS


# ---------------------------------------------------------------------------
# python.run: refuse without Docker, and export artifacts with it.
# ---------------------------------------------------------------------------


def test_python_tool_refuses_without_docker(workspace: PrivateWorkspace) -> None:
    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    executor = FakeExecutor(_ok_result(), usable=False)
    register_python_tool(registry, workspace, executor)
    broker = ToolBroker(registry)
    workspace.write_bytes("main.py", b"print('x')\n")

    result = broker.dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "main.py"},
        _grant("python.run"),
    )

    assert result.ok is False
    # The broker refuses at the availability probe, before the handler runs;
    # the handler's own SANDBOX_UNAVAILABLE branch is defence in depth.
    assert result.error_code == ToolErrorCode.TOOL_UNAVAILABLE
    assert executor.requests == []


def test_python_tool_streams_snapshot_and_exports_artifacts(
    workspace: PrivateWorkspace,
) -> None:
    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    executor = FakeExecutor(
        _ok_result(
            stdout="done\n",
            stderr="warning\n",
            artifacts={"out.txt": b"artifact"},
        )
    )
    register_python_tool(registry, workspace, executor)
    broker = ToolBroker(registry)
    workspace.write_bytes("main.py", b"print('x')\n")

    result = broker.dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "main.py", "artifact_paths": ["out.txt"]},
        _grant("python.run"),
    )

    assert result.ok is True
    assert result.stdout == "done\n"
    assert result.stderr == "warning\n"
    assert len(result.artifact_ids) == 1
    assert workspace.read_bytes("out.txt") == b"artifact"
    request = executor.requests[0]
    assert "main.py" in request.files
    assert request.command[:4] == ("python", "-I", "-B", "/workspace/main.py")


def test_python_tool_rejects_a_traversal_script_path(
    workspace: PrivateWorkspace,
) -> None:
    registry = ToolRegistry()
    executor = FakeExecutor(_ok_result())
    register_python_tool(registry, workspace, executor)
    broker = ToolBroker(registry)

    result = broker.dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "../main.py"},
        _grant("python.run", read=("../main.py",)),
    )

    assert result.ok is False
    assert result.error_code == "PATH_REJECTED"
    assert executor.requests == []


def test_sandbox_output_is_bounded(workspace: PrivateWorkspace) -> None:
    registry = ToolRegistry()
    executor = FakeExecutor(_ok_result(stdout="x" * 100_000))
    register_python_tool(registry, workspace, executor)
    broker = ToolBroker(registry)
    workspace.write_bytes("main.py", b"print('x')\n")

    result = broker.dispatch(
        OPERATION_ID, "python.run", {"path": "main.py"}, _grant("python.run")
    )

    assert result.stdout is not None
    assert len(result.stdout) < 100_000
    assert "truncated: showing" in result.stdout


# ---------------------------------------------------------------------------
# Generation fence and deadline.
# ---------------------------------------------------------------------------


@pytest.fixture
def counted() -> tuple[ToolBroker, list[int]]:
    calls: list[int] = []
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="count.call",
            description="Count invocations.",
            parameters={"type": "object", "properties": {}},
        ),
        lambda **_: calls.append(1) or "ok",
    )
    return ToolBroker(registry), calls


def test_stale_generation_is_refused_before_effects(
    counted: tuple[ToolBroker, list[int]]
) -> None:
    broker, calls = counted

    result = broker.dispatch(
        OPERATION_ID,
        "count.call",
        {},
        _grant("count.call"),
        generation=1,
        expected_generation=2,
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.STALE_GENERATION
    assert calls == []


def test_missing_generation_is_stale(
    counted: tuple[ToolBroker, list[int]]
) -> None:
    broker, calls = counted

    result = broker.dispatch(
        OPERATION_ID,
        "count.call",
        {},
        _grant("count.call"),
        expected_generation=0,
    )

    assert result.error_code == ToolErrorCode.STALE_GENERATION
    assert calls == []


def test_current_generation_runs(
    counted: tuple[ToolBroker, list[int]]
) -> None:
    broker, calls = counted

    result = broker.dispatch(
        OPERATION_ID,
        "count.call",
        {},
        _grant("count.call"),
        generation=3,
        expected_generation=3,
    )

    assert result.ok is True
    assert calls == [1]


def test_expired_deadline_is_refused(
    counted: tuple[ToolBroker, list[int]]
) -> None:
    broker, calls = counted

    result = broker.dispatch(
        OPERATION_ID,
        "count.call",
        {},
        _grant("count.call"),
        deadline_at=datetime.now(timezone.utc) - timedelta(seconds=1),  # noqa: UP017
    )

    assert result.error_code == ToolErrorCode.DEADLINE_EXCEEDED
    assert calls == []


def test_naive_deadline_is_refused(
    counted: tuple[ToolBroker, list[int]]
) -> None:
    broker, calls = counted

    result = broker.dispatch(
        OPERATION_ID,
        "count.call",
        {},
        _grant("count.call"),
        deadline_at=datetime(2999, 1, 1),
    )

    assert result.error_code == ToolErrorCode.DEADLINE_EXCEEDED
    assert calls == []


def test_deadline_is_rechecked_after_the_probe() -> None:
    calls: list[int] = []
    registry = ToolRegistry()

    def slow_probe() -> bool:
        import time

        time.sleep(0.15)
        return True

    registry.register(
        ToolDefinition(
            name="count.call",
            description="Count invocations.",
            parameters={"type": "object", "properties": {}},
        ),
        lambda **_: calls.append(1) or "ok",
        availability_probe=slow_probe,
    )
    broker = ToolBroker(registry)

    result = broker.dispatch(
        OPERATION_ID,
        "count.call",
        {},
        _grant("count.call"),
        deadline_at=datetime.now(timezone.utc) + timedelta(milliseconds=50),  # noqa: UP017
    )

    assert result.error_code == ToolErrorCode.DEADLINE_EXCEEDED
    assert calls == []


# ---------------------------------------------------------------------------
# Input length caps keep oversized arguments out of the handler and the
# container command line.
# ---------------------------------------------------------------------------


def test_oversized_file_path_is_rejected(
    wiring: tuple[ToolBroker, FakeExecutor]
) -> None:
    broker, _ = wiring

    result = broker.dispatch(
        OPERATION_ID,
        "file.read",
        {"path": "a" * 4097},
        _grant("file.read"),
    )

    assert result.error_code == ToolErrorCode.INVALID_PARAMS


def test_oversized_script_path_is_rejected(
    workspace: PrivateWorkspace,
) -> None:
    registry = ToolRegistry()
    executor = FakeExecutor(_ok_result())
    register_python_tool(registry, workspace, executor)
    broker = ToolBroker(registry)

    result = broker.dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "a" * 257},
        _grant("python.run"),
    )

    assert result.error_code == ToolErrorCode.INVALID_PARAMS
    assert executor.requests == []


def test_oversized_argument_is_rejected(
    workspace: PrivateWorkspace,
) -> None:
    registry = ToolRegistry()
    executor = FakeExecutor(_ok_result())
    register_python_tool(registry, workspace, executor)
    broker = ToolBroker(registry)
    workspace.write_bytes("main.py", b"print('x')\n")

    result = broker.dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "main.py", "args": ["a" * 4097]},
        _grant("python.run"),
    )

    assert result.error_code == ToolErrorCode.INVALID_PARAMS
    assert executor.requests == []
