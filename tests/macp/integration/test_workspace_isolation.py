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

import pytest

from macp.sandbox.docker import (
    DockerExecutor,
    SandboxRequest,
    SandboxRunResult,
    probe_docker,
)
from macp.sandbox.policy import SandboxLimits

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
