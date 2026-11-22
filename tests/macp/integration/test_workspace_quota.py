"""Quota exhaustion, measured rather than assumed.

Two budgets exist and both must be enforced: the host workspace (bytes and file
count) and the container's writable tmpfs. The cases below exhaust each one and
check the typed failure, the untouched workspace, and the real usage counters.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from macp.sandbox.docker import DockerExecutor, SandboxRequest
from macp.sandbox.policy import SandboxLimits
from macp.tools.broker import ToolBroker
from macp.tools.file_tools import register_file_tools
from macp.tools.registry import ToolRegistry
from macp.tools.workspace import PrivateWorkspace

pytestmark = pytest.mark.sandbox


def _workspace(tmp_path: Path, **limits: int) -> PrivateWorkspace:
    root = tmp_path / "workspace"
    root.mkdir()
    return PrivateWorkspace(root, limits=SandboxLimits(**limits))


def _write(broker: ToolBroker, path: str, content: str) -> object:
    return broker.dispatch(
        "operation_" + "a" * 64,
        "file.write",
        {"path": path, "content": content},
        {"allowed_tools": ("file.write",), "writable_resources": (path,)},
    )


def test_the_byte_budget_is_enforced_and_reported(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path, workspace_mb=1)
    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    broker = ToolBroker(registry)

    first = _write(broker, "a.txt", "a" * 700_000)
    second = _write(broker, "b.txt", "b" * 700_000)

    assert first.ok is True
    assert second.ok is False
    assert second.error_code == "QUOTA_EXCEEDED"
    assert not (workspace.root / "b.txt").exists()
    # The counter reflects what is really on disk, not what was attempted.
    assert workspace.usage_bytes() == 700_000
    assert workspace.file_count() == 1


def test_the_file_count_budget_is_enforced(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path, max_workspace_files=3)
    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    broker = ToolBroker(registry)

    for index in range(3):
        assert _write(broker, f"f{index}.txt", "x").ok is True
    rejected = _write(broker, "overflow.txt", "x")

    assert rejected.ok is False
    assert rejected.error_code == "QUOTA_EXCEEDED"
    assert workspace.file_count() == 3
    assert not (workspace.root / "overflow.txt").exists()


def test_the_container_tmpfs_refuses_a_write_past_its_size(
    sandbox_executor: DockerExecutor,
) -> None:
    """The container's workspace is a sized tmpfs, so the kernel says no."""

    script = (
        "data = b'x' * (4 * 1024 * 1024)\n"
        "try:\n"
        "    open('/workspace/big.bin', 'wb').write(data)\n"
        "except OSError:\n"
        "    print('quota')\n"
        "else:\n"
        "    raise SystemExit(3)\n"
    )

    result = sandbox_executor.run(
        SandboxRequest(
            command=("python", "-I", "-c", script),
            limits=SandboxLimits(timeout_seconds=30, workspace_mb=1),
        )
    )

    assert result.ok is True
    assert "quota" in result.stdout


def test_a_rejected_export_leaves_the_workspace_untouched(tmp_path: Path) -> None:
    """Exceeding the export cap must not leave a partial artifact behind."""

    from macp.tools import python_tool

    workspace = _workspace(tmp_path, workspace_mb=16)
    workspace.write_bytes(
        "main.py", b"open('/workspace/big.bin','wb').write(b'x'*(9*1024*1024))\n"
    )
    registry = ToolRegistry()
    # A fake executor keeps this case about publication, not container speed.
    python_tool.register_python_tool(registry, workspace, _OversizedExecutor())
    broker = ToolBroker(registry)

    result = broker.dispatch(
        "operation_" + "b" * 64,
        "python.run",
        {"path": "main.py", "artifact_paths": ["big.bin"]},
        {
            "allowed_tools": ("python.run",),
            "readable_resources": ("main.py",),
            "writable_resources": ("big.bin",),
        },
    )

    assert result.ok is False
    assert result.error_code == "ARTIFACT_REJECTED"
    assert not (workspace.root / "big.bin").exists()


class _OversizedExecutor:
    """Returns an artifact larger than the per-file export cap."""

    def availability(self) -> object:
        from macp.sandbox.docker import DockerAvailability

        return DockerAvailability("test", "test", "1.0", True, "")

    def run(self, request: object, *, cancellation: object = None) -> object:
        from macp.sandbox.docker import SandboxRunResult

        return SandboxRunResult(
            ok=True,
            exit_code=0,
            stdout="",
            stderr="",
            timed_out=False,
            duration_ms=1,
            artifacts={"big.bin": b"x" * (9 * 1024 * 1024)},
        )
