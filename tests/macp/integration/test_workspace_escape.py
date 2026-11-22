"""Workspace escape denial, on the host and inside a real container.

Two directions are covered: a path that tries to leave the workspace through
the tool layer, and a job that tries to reach the host through the container.
Both must fail with a typed error that carries no host content.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from macp.sandbox.cancel import CancelToken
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


def test_a_symlink_out_of_the_workspace_is_refused(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text(_SECRET, encoding="utf-8")
    try:
        (workspace.root / "link.txt").symlink_to(outside)
    except (OSError, NotImplementedError) as exc:  # platform dependent
        # Windows without Developer Mode returns WinError 1314 here. Adding a
        # marker to a running test does not stop it, so the assertions below
        # would run against a link that was never created and report a
        # misleading WORKSPACE_ERROR. Skip the case outright.
        pytest.skip(f"symlinks unavailable: {exc}")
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
    labelled_containers: Callable[[], set[str]],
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
    assert labelled_containers() == before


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


def _inspect(name: str) -> dict:
    completed = subprocess.run(
        ["docker", "inspect", "--type", "container", name],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)[0]


def test_the_running_container_matches_the_declared_policy(
    sandbox_executor: DockerExecutor,
    labelled_containers: Callable[[], set[str]],
) -> None:
    """Inspect the live container instead of trusting the argv we passed.

    "Record the container policy actually enforced" is a claim about the
    daemon's state, so this reads it back from ``docker inspect`` while a job
    is running and then cancels the job.
    """

    token = CancelToken()
    holder: dict[str, object] = {}

    def run() -> None:
        holder["result"] = sandbox_executor.run(
            SandboxRequest(
                command=("python", "-I", "-c", "import time; time.sleep(60)"),
                limits=SandboxLimits(timeout_seconds=60),
            ),
            cancellation=token,
        )

    before = labelled_containers()
    worker = threading.Thread(target=run, daemon=True)
    worker.start()

    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            created = labelled_containers() - before
            if created:
                break
            time.sleep(0.2)
        assert len(created) == 1, "expected exactly one new sandbox container"
        container_id, = created
        info = _inspect(container_id)
        host = info["HostConfig"]
        assert host["ReadonlyRootfs"] is True
        assert host["NetworkMode"] == "none"
        assert info["Config"]["User"] == "65534:65534"
        assert host["Memory"] == 512 * 1024 * 1024
        assert host["MemorySwap"] == 512 * 1024 * 1024
        assert host["PidsLimit"] == 128
        assert host["CapDrop"] == ["ALL"]
        assert any("no-new-privileges" in option for option in host["SecurityOpt"])
        # Two tmpfs only: the workspace and the output buffer. There is no
        # in-container status file in this design, so no third control mount.
        assert set(host["Tmpfs"]) >= {"/workspace", "/tmp"}
        assert "/run" not in host["Tmpfs"]
        assert "size=64m" in host["Tmpfs"]["/workspace"]
        assert host["Tmpfs"]["/workspace"].startswith("rw")
    finally:
        token.cancel()
        worker.join(60)

    assert not worker.is_alive()
    result = holder["result"]
    assert getattr(result, "cancelled", False) is True
    assert getattr(result, "cleanup_ok", False) is True
    assert labelled_containers() == before


def test_another_agents_workspace_is_not_reachable(tmp_path: Path) -> None:
    """A tool bound to one workspace cannot read a sibling's files.

    The path is valid and the grant names it; the file simply lives in another
    workspace, so the answer must be "not here", never its content.
    """

    (tmp_path / "mine").mkdir()
    (tmp_path / "theirs").mkdir()
    mine = PrivateWorkspace(tmp_path / "mine")
    other = PrivateWorkspace(tmp_path / "theirs")
    other.write_bytes("secret.txt", b"another-agents-private-file")

    registry = ToolRegistry()
    register_file_tools(registry, mine)
    broker = ToolBroker(registry)

    result = broker.dispatch(
        "operation_" + "2" * 64,
        "file.read",
        {"path": "secret.txt"},
        {"allowed_tools": ("file.read",), "readable_resources": ("secret.txt",)},
    )

    assert result.ok is False
    assert result.error_code in {"WORKSPACE_ERROR", "PATH_REJECTED"}
    assert "another-agents-private-file" not in (result.stdout or "")
    assert "another-agents-private-file" not in (result.safe_summary or "")


def test_evaluator_private_fixtures_are_not_reachable(tmp_path: Path) -> None:
    """An absolute host path to a fixture is refused lexically, before any I/O."""

    workspace = _workspace(tmp_path)
    broker = _file_broker(workspace)
    fixture = str(Path.cwd() / "tests" / "data" / "benchmark" / "private_case.json")

    result = broker.dispatch(
        "operation_" + "3" * 64,
        "file.read",
        {"path": fixture},
        {"allowed_tools": ("file.read",), "readable_resources": (fixture,)},
    )

    assert result.ok is False
    assert result.error_code == "PATH_REJECTED"
    assert result.stdout in (None, "")
