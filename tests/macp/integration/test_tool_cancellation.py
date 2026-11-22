"""Cancellation must stop the actual tool, not just change a label.

The card is explicit: "cancellation must stop actual tools, not merely change a
task-card label". These cases therefore run a real container, cancel it from
another thread, and check both the verdict and the machine state afterwards.
"""

from __future__ import annotations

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
from macp.tools.registry import ToolRegistry
from macp.tools.workspace import PrivateWorkspace

pytestmark = pytest.mark.sandbox


def _cancel_after(token: CancelToken, delay: float) -> threading.Thread:
    thread = threading.Thread(target=lambda: (time.sleep(delay), token.cancel()))
    thread.daemon = True
    thread.start()
    return thread


def test_cancellation_stops_a_running_container(
    sandbox_executor: DockerExecutor,
    labelled_containers: Callable[[], list[str]],
) -> None:
    before = labelled_containers()
    token = CancelToken()
    canceller = _cancel_after(token, 0.8)
    started = time.monotonic()

    result = sandbox_executor.run(
        SandboxRequest(
            command=("python", "-I", "-c", "import time; time.sleep(120)"),
            limits=SandboxLimits(timeout_seconds=60),
        ),
        cancellation=token,
    )
    elapsed = time.monotonic() - started
    canceller.join(5.0)

    assert result.cancelled is True
    assert result.ok is False
    assert result.error_code == "SANDBOX_CANCELLED"
    assert result.timed_out is False
    # Well before both the job's own sleep and its 60-second budget.
    assert elapsed < 20.0
    assert len(labelled_containers()) <= len(before)


def test_a_cancelled_job_keeps_its_partial_output(
    sandbox_executor: DockerExecutor,
) -> None:
    token = CancelToken()
    canceller = _cancel_after(token, 0.8)
    script = (
        "import sys, time\n"
        "sys.stdout.write('started\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(120)\n"
    )

    result = sandbox_executor.run(
        SandboxRequest(
            command=("python", "-I", "-c", script),
            limits=SandboxLimits(timeout_seconds=60),
        ),
        cancellation=token,
    )
    canceller.join(5.0)

    assert result.cancelled is True
    assert "started" in result.stdout


def test_a_token_cancelled_before_dispatch_creates_no_container(
    sandbox_executor: DockerExecutor,
    labelled_containers: Callable[[], list[str]],
    tmp_path: Path,
) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    workspace = PrivateWorkspace(root)
    workspace.write_bytes("main.py", b"print('never')\n")
    registry = ToolRegistry()
    python_tool.register_python_tool(registry, workspace, sandbox_executor)
    broker = ToolBroker(registry)

    token = CancelToken()
    token.cancel()
    before = labelled_containers()

    result = broker.dispatch(
        "operation_" + "2" * 64,
        "python.run",
        {"path": "main.py"},
        {"allowed_tools": ("python.run",), "readable_resources": ("main.py",)},
        cancellation=token,
    )

    assert result.ok is False
    assert result.error_code == "CANCELLED"
    assert result.stdout in (None, "")
    assert len(labelled_containers()) == len(before)


def test_cancelling_a_run_publishes_no_artifact(
    sandbox_executor: DockerExecutor,
    labelled_containers: Callable[[], list[str]],
    tmp_path: Path,
) -> None:
    """The job writes its output early; the interruption must discard it.

    Publishing here would mean a cancelled operation still changed the
    workspace — the exact "stale snapshot committed after a stop" failure the
    card asks to prevent.
    """

    root = tmp_path / "workspace"
    root.mkdir()
    workspace = PrivateWorkspace(root)
    workspace.write_bytes(
        "main.py",
        b"open('/workspace/out.txt','w').write('early')\n"
        b"import time\ntime.sleep(120)\n",
    )
    registry = ToolRegistry()
    python_tool.register_python_tool(registry, workspace, sandbox_executor)
    broker = ToolBroker(registry)

    token = CancelToken()
    canceller = _cancel_after(token, 1.0)
    before = labelled_containers()
    started = time.monotonic()

    result = broker.dispatch(
        "operation_" + "3" * 64,
        "python.run",
        {"path": "main.py", "artifact_paths": ["out.txt"]},
        {
            "allowed_tools": ("python.run",),
            "readable_resources": ("main.py",),
            "writable_resources": ("out.txt",),
        },
        cancellation=token,
        deadline_at=None,
    )
    elapsed = time.monotonic() - started
    canceller.join(5.0)

    assert result.ok is False
    assert result.error_code == "CANCELLED"
    assert not (root / "out.txt").exists()
    assert elapsed < 30.0
    assert len(labelled_containers()) <= len(before)
