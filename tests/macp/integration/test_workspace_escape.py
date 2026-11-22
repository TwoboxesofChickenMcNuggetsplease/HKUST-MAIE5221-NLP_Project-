"""Workspace escape denial, on the host and inside a real container.

Two directions are covered: a path that tries to leave the workspace through
the tool layer, and a job that tries to reach the host through the container.
Both must fail with a typed error that carries no host content.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from macp.sandbox.docker import DockerExecutor, SandboxRequest
from macp.sandbox.policy import SandboxLimits
from macp.tools import python_tool
from macp.tools.broker import ToolBroker
from macp.tools.file_tools import register_file_tools
from macp.tools.registry import ToolRegistry
from macp.tools.workspace import PrivateWorkspace

pytestmark = pytest.mark.sandbox

_SECRET = "host-only-marker-value"


def _workspace(tmp_path: Path) -> PrivateWorkspace:
    root = tmp_path / "workspace"
    root.mkdir()
    return PrivateWorkspace(root)


def _file_broker(workspace: PrivateWorkspace) -> ToolBroker:
    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    return ToolBroker(registry)


def test_reading_outside_the_workspace_is_refused(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    (tmp_path / "secret.txt").write_text(_SECRET, encoding="utf-8")
    broker = _file_broker(workspace)

    result = broker.dispatch(
        "operation_" + "4" * 64,
        "file.read",
        {"path": "../secret.txt"},
        {
            "allowed_tools": ("file.read",),
            "readable_resources": ("../secret.txt",),
        },
    )

    assert result.ok is False
    assert result.error_code == "PATH_REJECTED"
    # A denial must not echo what it refused to read.
    assert _SECRET not in (result.stderr or "")
    assert _SECRET not in (result.safe_summary or "")


def test_writing_outside_the_workspace_is_refused(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    broker = _file_broker(workspace)

    result = broker.dispatch(
        "operation_" + "5" * 64,
        "file.write",
        {"path": "../escaped.txt", "content": "x"},
        {
            "allowed_tools": ("file.write",),
            "writable_resources": ("../escaped.txt",),
        },
    )

    assert result.ok is False
    assert result.error_code == "PATH_REJECTED"
    assert not (tmp_path / "escaped.txt").exists()


def test_an_absolute_path_is_refused(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    broker = _file_broker(workspace)

    result = broker.dispatch(
        "operation_" + "6" * 64,
        "file.read",
        {"path": "/etc/passwd"},
        {"allowed_tools": ("file.read",), "readable_resources": ("/etc/passwd",)},
    )

    assert result.ok is False
    assert result.error_code == "PATH_REJECTED"


def test_a_symlink_out_of_the_workspace_is_refused(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    workspace = _workspace(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text(_SECRET, encoding="utf-8")
    try:
        (workspace.root / "link.txt").symlink_to(outside)
    except (OSError, NotImplementedError):  # pragma: no cover - platform dependent
        request.node.add_marker(pytest.mark.skip(reason="symlinks unavailable"))
    broker = _file_broker(workspace)

    result = broker.dispatch(
        "operation_" + "7" * 64,
        "file.read",
        {"path": "link.txt"},
        {"allowed_tools": ("file.read",), "readable_resources": ("link.txt",)},
    )

    assert result.ok is False
    assert result.error_code == "PATH_REJECTED"
    assert _SECRET not in (result.stdout or "")


def test_a_script_path_outside_the_workspace_never_reaches_docker(
    tmp_path: Path,
    sandbox_executor: DockerExecutor,
    labelled_containers: Callable[[], list[str]],
) -> None:
    workspace = _workspace(tmp_path)
    workspace.write_bytes("main.py", b"print(1)\n")
    registry = ToolRegistry()
    python_tool.register_python_tool(registry, workspace, sandbox_executor)
    broker = ToolBroker(registry)
    before = labelled_containers()

    result = broker.dispatch(
        "operation_" + "8" * 64,
        "python.run",
        {"path": "../main.py"},
        {"allowed_tools": ("python.run",), "readable_resources": ("../main.py",)},
    )

    assert result.ok is False
    assert result.error_code in {"PATH_REJECTED", "UNAUTHORIZED"}
    assert len(labelled_containers()) == len(before)


def test_the_container_cannot_see_the_host_workspace_parent(
    sandbox_executor: DockerExecutor, tmp_path: Path
) -> None:
    """``/workspace/..`` is the container root, not the host directory."""

    workspace = _workspace(tmp_path)
    (tmp_path / "host-marker.txt").write_text(_SECRET, encoding="utf-8")
    assert workspace.root == tmp_path / "workspace"
    script = (
        "import os\n"
        "print('marker', os.path.exists('/workspace/../host-marker.txt'))\n"
        "print('outside', sorted(os.listdir('/workspace/..'))[:5])\n"
    )

    result = sandbox_executor.run(
        SandboxRequest(
            command=("python", "-I", "-c", script),
            limits=SandboxLimits(timeout_seconds=20),
        )
    )

    assert result.ok is True
    assert "marker False" in result.stdout
    assert "host-marker.txt" not in result.stdout


def test_the_container_has_no_host_credentials(sandbox_executor: DockerExecutor) -> None:
    """No Docker socket, no client config, no injected secrets."""

    script = (
        "import os\n"
        "print('socket', os.path.exists('/var/run/docker.sock'))\n"
        "print('config', os.path.exists(os.path.expanduser('~/.docker/config.json')))\n"
        "print('passwd', os.path.exists('/root/.ssh'))\n"
        "leaky = [k for k in os.environ if 'TOKEN' in k.upper() or 'SECRET' in k.upper()]\n"
        "print('env', leaky)\n"
    )

    result = sandbox_executor.run(
        SandboxRequest(
            command=("python", "-I", "-c", script),
            limits=SandboxLimits(timeout_seconds=20),
        )
    )

    assert result.ok is True
    assert "socket False" in result.stdout
    assert "config False" in result.stdout
    assert "passwd False" in result.stdout
    assert "env []" in result.stdout


def test_malformed_arguments_are_typed_and_leak_nothing(tmp_path: Path) -> None:
    """A schema violation is a typed refusal, not a traceback with host paths."""

    workspace = _workspace(tmp_path)
    workspace.write_bytes("main.py", b"print(1)\n")
    registry = ToolRegistry()
    python_tool.register_python_tool(registry, workspace, _UnusableExecutor())
    broker = ToolBroker(registry)

    result = broker.dispatch(
        "operation_" + "9" * 64,
        "python.run",
        {"path": "main.py", "args": [123]},
        {"allowed_tools": ("python.run",), "readable_resources": ("main.py",)},
    )

    assert result.ok is False
    assert result.error_code == "INVALID_PARAMS"
    assert "Traceback" not in (result.stderr or "")
    assert str(tmp_path) not in (result.stderr or "")


class _UnusableExecutor:
    """Never reached: schema validation rejects the call first."""

    def availability(self) -> object:
        raise AssertionError("the handler must not run for invalid arguments")
