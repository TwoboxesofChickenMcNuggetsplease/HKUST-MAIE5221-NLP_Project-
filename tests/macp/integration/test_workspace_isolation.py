"""Real Docker isolation checks for the week-2 sandbox.

Every test here is marked ``sandbox`` and is excluded from the default pytest
run. When the daemon or the image is unavailable the module skips: an
unexecuted check is reported as not run, never as passing.

Build the image first:

    docker build -t macp-sandbox:week2 sandbox/

Then run:

    python -m pytest -q -m sandbox tests/macp/integration/test_workspace_isolation.py
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from macp.sandbox.docker import (
    DockerExecutor,
    SandboxRequest,
    SandboxRunResult,
    probe_docker,
)
from macp.sandbox.policy import SandboxLimits
from macp.tools.workspace import PrivateWorkspace

pytestmark = pytest.mark.sandbox

IMAGE = os.environ.get("MACP_SANDBOX_IMAGE", "macp-sandbox:week2")


@pytest.fixture(scope="module")
def executor() -> Iterator[DockerExecutor]:
    availability = probe_docker()
    if not availability.usable:
        pytest.skip(f"docker daemon unavailable: {availability.reason}")
    probe = subprocess.run(
        ["docker", "image", "inspect", IMAGE],
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        pytest.skip(f"sandbox image {IMAGE!r} is not built")
    yield DockerExecutor(IMAGE)


def _run(
    executor: DockerExecutor,
    script: str,
    *,
    timeout: float = 10.0,
    files: dict[str, bytes] | None = None,
    artifacts: tuple[str, ...] = (),
) -> SandboxRunResult:
    return executor.run(
        SandboxRequest(
            command=("python", "-I", "-c", script),
            files=files or {},
            limits=SandboxLimits(timeout_seconds=timeout),
            artifact_paths=artifacts,
        )
    )


def test_runs_as_the_unprivileged_identity(executor: DockerExecutor) -> None:
    result = _run(executor, "import os; print(os.getuid())")

    assert result.ok is True
    assert result.stdout.strip() == "65534"


def test_root_filesystem_is_read_only(executor: DockerExecutor) -> None:
    script = (
        "import pathlib\n"
        "try:\n"
        "    pathlib.Path('/etc/macp').write_text('x')\n"
        "except OSError:\n"
        "    print('denied')\n"
        "else:\n"
        "    raise SystemExit(3)\n"
    )

    result = _run(executor, script)

    assert result.ok is True
    assert "denied" in result.stdout


def test_network_is_disabled(executor: DockerExecutor) -> None:
    script = (
        "import socket\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 80), timeout=2)\n"
        "except OSError:\n"
        "    print('blocked')\n"
        "else:\n"
        "    raise SystemExit(3)\n"
    )

    result = _run(executor, script, timeout=10.0)

    assert result.ok is True
    assert "blocked" in result.stdout


def test_workspace_quota_is_enforced(executor: DockerExecutor) -> None:
    script = (
        "data = b'x' * (80 * 1024 * 1024)\n"
        "try:\n"
        "    open('/workspace/big', 'wb').write(data)\n"
        "except OSError:\n"
        "    print('quota')\n"
        "else:\n"
        "    raise SystemExit(3)\n"
    )

    result = _run(executor, script, timeout=20.0)

    assert result.ok is True
    assert "quota" in result.stdout


def test_timeout_kills_the_container(executor: DockerExecutor) -> None:
    result = _run(executor, "import time; time.sleep(30)", timeout=1.0)

    assert result.ok is False
    assert result.timed_out is True
    assert result.error_code == "SANDBOX_TIMEOUT"


def test_container_is_removed_after_the_run(executor: DockerExecutor) -> None:
    before = subprocess.run(
        ["docker", "ps", "-aq", "--filter", "label=macp.sandbox=1"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    _run(executor, "print('done')")
    after = subprocess.run(
        ["docker", "ps", "-aq", "--filter", "label=macp.sandbox=1"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()

    assert len(after) <= len(before)


def test_declared_artifact_is_exported(executor: DockerExecutor) -> None:
    script = "open('/workspace/out.txt', 'w').write('artifact')\nprint('ok')\n"

    result = _run(executor, script, artifacts=("out.txt",))

    assert result.ok is True
    assert result.artifacts.get("out.txt") == b"artifact"


def test_stdout_and_stderr_are_captured_separately(
    executor: DockerExecutor,
) -> None:
    script = (
        "import sys\n"
        "print('to-stdout')\n"
        "sys.stderr.write('to-stderr\\n')\n"
    )

    result = _run(executor, script)

    assert "to-stdout" in result.stdout
    assert "to-stderr" not in result.stdout
    assert "to-stderr" in result.stderr


def test_output_that_exhausts_the_buffer_still_reports_a_status(
    executor: DockerExecutor,
) -> None:
    """The status file must not live on the tmpfs the output fills.

    A 20 MiB flood fills the 16 MiB ``/tmp``. Before the control plane had its
    own mount, the status write failed too: the run came back as
    ``SANDBOX_WAIT_FAILED`` with empty output, which is indistinguishable from a
    daemon failure and throws away the evidence the job produced.
    """

    script = "import sys\nsys.stdout.write('a' * (20 * 1024 * 1024))\n"

    result = _run(executor, script, timeout=60.0)

    assert result.error_code != "SANDBOX_WAIT_FAILED"
    assert result.exit_code is not None
    assert result.ok is False
    assert result.stdout.startswith("a")
    assert len(result.stdout) <= 4000


# ---------------------------------------------------------------------------
# Broker to Docker acceptance: the path a real tool call takes.
# ---------------------------------------------------------------------------


def _labelled_containers() -> list[str]:
    completed = subprocess.run(
        ["docker", "ps", "-aq", "--filter", "label=macp.sandbox=1"],
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.stdout.split()


def test_broker_stages_a_script_and_exports_artifacts(
    executor: DockerExecutor, tmp_path: Path
) -> None:
    """The end-to-end case a real tool call takes.

    It stages an actual script file into the mounted tmpfs, checks that the two
    streams stay separate, verifies the exported artifact content, and confirms
    the container is gone afterwards.
    """

    from macp.tools import python_tool
    from macp.tools.broker import ToolBroker
    from macp.tools.registry import ToolRegistry

    root = tmp_path / "workspace"
    root.mkdir()
    workspace = PrivateWorkspace(root)
    workspace.write_bytes(
        "main.py",
        b"import sys\n"
        b"print('out-marker')\n"
        b"sys.stderr.write('err-marker\\n')\n"
        b"open('/workspace/out.txt', 'w').write('artifact-body')\n",
    )
    registry = ToolRegistry()
    python_tool.register_python_tool(registry, workspace, executor)
    broker = ToolBroker(registry)

    before = _labelled_containers()
    result = broker.dispatch(
        "operation_" + "a" * 64,
        "python.run",
        {"path": "main.py", "artifact_paths": ["out.txt"]},
        {
            "allowed_tools": ("python.run",),
            "readable_resources": ("main.py",),
            "writable_resources": ("out.txt",),
        },
    )
    after = _labelled_containers()

    assert result.ok is True, result.stderr
    assert "out-marker" in result.stdout
    assert "err-marker" not in result.stdout
    assert "err-marker" in result.stderr
    assert workspace.read_bytes("out.txt") == b"artifact-body"
    assert result.artifact_ids
    assert len(after) <= len(before)


def test_an_artifact_over_the_cap_is_rejected_and_not_written(
    executor: DockerExecutor, tmp_path: Path
) -> None:
    """The 8 MiB export cap holds against a real 9 MiB file.

    It also pins that a rejected export leaves nothing behind: the earlier
    behaviour wrote artifacts one at a time, so a late rejection kept the ones
    already published.
    """

    from macp.tools import python_tool
    from macp.tools.broker import ToolBroker
    from macp.tools.registry import ToolRegistry

    root = tmp_path / "workspace"
    root.mkdir()
    workspace = PrivateWorkspace(root)
    workspace.write_bytes(
        "main.py",
        b"open('/workspace/big.bin','wb').write(b'x'*(9*1024*1024))\n",
    )
    registry = ToolRegistry()
    python_tool.register_python_tool(registry, workspace, executor)
    broker = ToolBroker(registry)

    result = broker.dispatch(
        "operation_" + "c" * 64,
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
    assert not (root / "big.bin").exists()


def test_broker_timeout_reports_and_cleans_up(
    executor: DockerExecutor, tmp_path: Path
) -> None:
    """A timed-out job must report the timeout and leave no container."""

    from macp.tools import python_tool
    from macp.tools.broker import ToolBroker
    from macp.tools.registry import ToolRegistry

    root = tmp_path / "workspace"
    root.mkdir()
    workspace = PrivateWorkspace(root)
    workspace.write_bytes("main.py", b"import time\ntime.sleep(30)\n")
    registry = ToolRegistry()
    python_tool.register_python_tool(
        registry, workspace, executor, limits=SandboxLimits(timeout_seconds=2.0)
    )
    broker = ToolBroker(registry)

    before = _labelled_containers()
    result = broker.dispatch(
        "operation_" + "b" * 64,
        "python.run",
        {"path": "main.py"},
        {"allowed_tools": ("python.run",), "readable_resources": ("main.py",)},
    )
    after = _labelled_containers()

    assert result.ok is False
    assert result.timed_out is True
    assert result.error_code == "SANDBOX_TIMEOUT"
    assert len(after) <= len(before)
