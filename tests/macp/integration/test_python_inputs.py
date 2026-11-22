"""``python.run`` with declared inputs, against a real container.

This is the case D reported: a workspace holds the candidate and its public
tests, but only the entry script was staged, so ``pytest`` found no test file and
returned 4 — not one test ran. The first case below reproduces that failure; the
second shows the declared-input path fixing it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from macp.sandbox.docker import DockerExecutor
from macp.tools.broker import ToolBroker
from macp.tools.python_tool import register_python_tool
from macp.tools.registry import ToolRegistry
from macp.tools.workspace import PrivateWorkspace

pytestmark = pytest.mark.sandbox

_RUNNER = b"import sys\n\nimport pytest\n\nsys.exit(pytest.main(sys.argv[1:]))\n"
_TEST = b"def test_smoke():\n    assert 1 + 1 == 2\n"


def _workspace(tmp_path: Path) -> PrivateWorkspace:
    root = tmp_path / "workspace"
    root.mkdir()
    workspace = PrivateWorkspace(root)
    workspace.write_bytes("run_tests.py", _RUNNER)
    workspace.write_bytes("public_tests/test_smoke.py", _TEST)
    return workspace


def _run(
    workspace: PrivateWorkspace,
    executor: DockerExecutor,
    *,
    with_inputs: bool,
):
    registry = ToolRegistry()
    register_python_tool(registry, workspace, executor)
    broker = ToolBroker(registry)
    params = {
        "path": "run_tests.py",
        "args": ["-q", "public_tests/test_smoke.py"],
    }
    readable = ["run_tests.py"]
    if with_inputs:
        params["input_paths"] = ["public_tests/test_smoke.py"]
        readable.append("public_tests/test_smoke.py")
    return broker.dispatch(
        "operation_" + "8" * 64,
        "python.run",
        params,
        {"allowed_tools": ("python.run",), "readable_resources": tuple(readable)},
    )


def test_without_declared_inputs_pytest_finds_no_tests(
    sandbox_executor: DockerExecutor, tmp_path: Path
) -> None:
    """The reported failure, pinned: only the runner was staged."""

    workspace = _workspace(tmp_path)

    result = _run(workspace, sandbox_executor, with_inputs=False)

    assert result.ok is False
    assert result.exit_code == 4
    assert "not found" in (result.stdout or "").lower() or "not found" in (
        result.stderr or ""
    ).lower()


def test_declared_inputs_let_pytest_run(
    sandbox_executor: DockerExecutor, tmp_path: Path
) -> None:
    """Both files are in the container, so the test actually executes."""

    workspace = _workspace(tmp_path)

    result = _run(workspace, sandbox_executor, with_inputs=True)

    assert result.ok is True, result.stderr
    assert result.exit_code == 0
    assert "1 passed" in (result.stdout or "")
