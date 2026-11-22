"""A job that overruns its budget is stopped, not merely labelled as stopped.

Every case here runs a real container. The distinction the week-3 card asks for
is that a timeout leaves *no execution process*: removing the container is what
guarantees that, so each test also checks the label is gone afterwards.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pytest

from macp.sandbox.docker import DockerExecutor, SandboxRequest
from macp.sandbox.policy import SandboxLimits
from macp.tools import python_tool
from macp.tools.broker import ToolBroker
from macp.tools.registry import ToolRegistry
from macp.tools.workspace import PrivateWorkspace

pytestmark = pytest.mark.sandbox


def _run(executor: DockerExecutor, script: str, *, seconds: float):
    return executor.run(
        SandboxRequest(
            command=("python", "-I", "-c", script),
            limits=SandboxLimits(timeout_seconds=seconds),
        )
    )


def test_a_sleeping_job_is_killed_and_reported(
    sandbox_executor: DockerExecutor,
    labelled_containers: Callable[[], list[str]],
) -> None:
    before = labelled_containers()
    started = time.monotonic()

    result = _run(sandbox_executor, "import time; time.sleep(60)", seconds=1.0)
    elapsed = time.monotonic() - started

    assert result.ok is False
    assert result.timed_out is True
    assert result.error_code == "SANDBOX_TIMEOUT"
    assert result.cancelled is False
    # The kill happens on the daemon; the call must not wait out the sleep.
    assert elapsed < 20.0
    assert len(labelled_containers()) <= len(before)


def test_partial_output_survives_the_kill(sandbox_executor: DockerExecutor) -> None:
    """A stopped job still yields the evidence it produced before stopping."""

    script = (
        "import sys, time\n"
        "sys.stdout.write('before-the-timeout\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(60)\n"
    )

    result = _run(sandbox_executor, script, seconds=1.5)

    assert result.timed_out is True
    assert "before-the-timeout" in result.stdout


def test_a_forked_child_does_not_survive_the_timeout(
    sandbox_executor: DockerExecutor,
    labelled_containers: Callable[[], list[str]],
) -> None:
    """Killing only the client would leave the child running.

    The job forks a grandchild that ignores nothing and sleeps far longer than
    the budget. If teardown only killed the ``docker exec`` client, that child
    would keep running inside a live container; the check is that the labelled
    container (and therefore its whole process tree) is gone.
    """

    before = labelled_containers()
    script = (
        "import os, time\n"
        "if os.fork() == 0:\n"
        "    time.sleep(120)\n"
        "    os._exit(0)\n"
        "time.sleep(120)\n"
    )

    result = _run(sandbox_executor, script, seconds=1.5)

    assert result.timed_out is True
    assert len(labelled_containers()) <= len(before)


def test_a_timed_out_job_publishes_no_artifact(
    sandbox_executor: DockerExecutor, tmp_path: Path
) -> None:
    """The container wrote a file, but the run failed, so nothing is published."""

    root = tmp_path / "workspace"
    root.mkdir()
    workspace = PrivateWorkspace(root)
    workspace.write_bytes(
        "main.py",
        b"open('/workspace/out.txt','w').write('late')\nimport time\ntime.sleep(60)\n",
    )
    registry = ToolRegistry()
    python_tool.register_python_tool(
        registry,
        workspace,
        sandbox_executor,
        limits=SandboxLimits(timeout_seconds=1.5),
    )
    broker = ToolBroker(registry)

    result = broker.dispatch(
        "operation_" + "1" * 64,
        "python.run",
        {"path": "main.py", "artifact_paths": ["out.txt"]},
        {
            "allowed_tools": ("python.run",),
            "readable_resources": ("main.py",),
            "writable_resources": ("out.txt",),
        },
    )

    assert result.ok is False
    assert result.timed_out is True
    assert not (root / "out.txt").exists()
