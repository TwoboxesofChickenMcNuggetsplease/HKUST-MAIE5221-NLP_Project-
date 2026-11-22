"""``python.run`` with declared inputs, and where artifact ids come from.

Two requests from the week-3 review live here:

* a run must be able to carry the candidate's own files (a public test next to
  the script), not just the entry point — otherwise ``pytest`` finds no tests;
* the artifact id the tool returns has to be one the host can accept, so the
  minter is injectable rather than hard-coded to a content hash.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from macp.sandbox.docker import DockerAvailability, SandboxRequest, SandboxRunResult
from macp.tools.broker import ToolBroker
from macp.tools.python_tool import default_artifact_id, register_python_tool
from macp.tools.registry import ToolRegistry
from macp.tools.workspace import PrivateWorkspace

OPERATION_ID = "operation_" + "7" * 64
USABLE = DockerAvailability("test", "test", "1.0", True, "")

_ARTIFACT_GRAMMAR = re.compile(r"artifact_[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")


class _Executor:
    """Captures the request and reports success with fixed artifacts."""

    def __init__(
        self,
        artifacts: dict[str, bytes] | None = None,
        *,
        cancelled: bool = False,
        cleanup_ok: bool = True,
    ) -> None:
        self.artifacts = artifacts or {}
        self.requests: list[SandboxRequest] = []
        self.cancelled = cancelled
        self.cleanup_ok = cleanup_ok

    def availability(self) -> DockerAvailability:
        return USABLE

    def run(
        self, request: SandboxRequest, *, cancellation: object = None
    ) -> SandboxRunResult:
        self.requests.append(request)
        return SandboxRunResult(
            ok=True,
            exit_code=0,
            stdout="",
            stderr="",
            timed_out=False,
            duration_ms=1,
            artifacts=self.artifacts,
            cancelled=self.cancelled,
            cleanup_ok=self.cleanup_ok,
        )


def _workspace(tmp_path: Path) -> PrivateWorkspace:
    workspace = PrivateWorkspace(tmp_path)
    workspace.write_bytes("main.py", b"import sys\n")
    workspace.write_bytes("public_tests/test_main.py", b"def test_ok():\n    assert True\n")
    return workspace


def _dispatch(
    workspace: PrivateWorkspace,
    executor: _Executor,
    params: dict[str, Any],
    *,
    readable: tuple[str, ...],
    writable: tuple[str, ...] = (),
    minter: Any = None,
):
    registry = ToolRegistry()
    if minter is None:
        register_python_tool(registry, workspace, executor)
    else:
        register_python_tool(registry, workspace, executor, artifact_minter=minter)
    return ToolBroker(registry).dispatch(
        OPERATION_ID,
        "python.run",
        params,
        {
            "allowed_tools": ("python.run",),
            "readable_resources": readable,
            "writable_resources": writable,
        },
    )


def test_declared_inputs_are_staged_with_the_script(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    executor = _Executor()

    result = _dispatch(
        workspace,
        executor,
        {"path": "main.py", "input_paths": ["public_tests/test_main.py"]},
        readable=("main.py", "public_tests/test_main.py"),
    )

    assert result.ok is True
    assert executor.requests, "the executor was never called"
    assert set(executor.requests[0].files) == {"main.py", "public_tests/test_main.py"}
    assert executor.requests[0].files["public_tests/test_main.py"].startswith(b"def test_ok")


def test_the_single_script_contract_is_unchanged(tmp_path: Path) -> None:
    """Callers that name no inputs keep the week-2 behaviour exactly."""

    workspace = _workspace(tmp_path)
    executor = _Executor()

    result = _dispatch(workspace, executor, {"path": "main.py"}, readable=("main.py",))

    assert result.ok is True
    assert set(executor.requests[0].files) == {"main.py"}


def test_an_input_outside_the_grant_is_refused_before_execution(
    tmp_path: Path,
) -> None:
    workspace = _workspace(tmp_path)
    executor = _Executor()

    result = _dispatch(
        workspace,
        executor,
        {"path": "main.py", "input_paths": ["public_tests/test_main.py"]},
        readable=("main.py",),
    )

    assert result.ok is False
    assert result.error_code == "UNAUTHORIZED"
    assert executor.requests == []


def test_a_traversing_input_is_refused(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    executor = _Executor()

    result = _dispatch(
        workspace,
        executor,
        {"path": "main.py", "input_paths": ["../outside.py"]},
        readable=("main.py", "../outside.py"),
    )

    assert result.ok is False
    assert result.error_code in {"PATH_REJECTED", "UNAUTHORIZED"}
    assert executor.requests == []


def test_a_missing_input_is_a_typed_failure(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    executor = _Executor()

    result = _dispatch(
        workspace,
        executor,
        {"path": "main.py", "input_paths": ["missing.py"]},
        readable=("main.py", "missing.py"),
    )

    assert result.ok is False
    assert result.error_code == "WORKSPACE_ERROR"
    assert executor.requests == []


def test_the_same_input_twice_is_staged_once(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    executor = _Executor()

    result = _dispatch(
        workspace,
        executor,
        {
            "path": "main.py",
            # The same canonical name twice: the broker compares the
            # requested value literally, so an alias would be a different
            # resource and be refused (covered by the traversal case).
            "input_paths": ["public_tests/test_main.py", "public_tests/test_main.py"],
        },
        readable=("main.py", "public_tests/test_main.py"),
    )

    assert result.ok is True
    assert set(executor.requests[0].files) == {"main.py", "public_tests/test_main.py"}


def test_the_default_artifact_id_is_host_shaped() -> None:
    """A's ``ArtifactId`` is a UUID4-shaped string, not an arbitrary hash."""

    value = default_artifact_id(path="out.txt", sha256="a" * 64, size=3)

    assert _ARTIFACT_GRAMMAR.fullmatch(value) is not None
    # Stable across calls, so a re-run can be de-duplicated.
    assert value == default_artifact_id(path="out.txt", sha256="a" * 64, size=3)


def test_a_host_minter_decides_the_artifact_id(tmp_path: Path) -> None:
    """The id the tool returns is the one the host registered."""

    workspace = _workspace(tmp_path)
    registered = "artifact_" + "b" * 12 + "4" + "c" * 3 + "a" + "d" * 15
    executor = _Executor(artifacts={"out.txt": b"body"})

    result = _dispatch(
        workspace,
        executor,
        {"path": "main.py", "artifact_paths": ["out.txt"]},
        readable=("main.py",),
        writable=("out.txt",),
        minter=lambda **_: registered,
    )

    assert result.ok is True
    assert result.artifact_ids == (registered,)


@pytest.mark.parametrize("cleanup_ok", [True, False])
def test_a_cancelled_run_reports_whether_cleanup_was_confirmed(
    tmp_path: Path, cleanup_ok: bool
) -> None:
    """A stop does not prove the process tree is gone.

    Both outcomes must be distinguishable at the caller: a confirmed cleanup is
    a plain cancellation, an unconfirmed one is a cleanup failure the host can
    use to block replacement work.
    """

    workspace = _workspace(tmp_path)
    executor = _Executor(cancelled=True, cleanup_ok=cleanup_ok)

    result = _dispatch(workspace, executor, {"path": "main.py"}, readable=("main.py",))

    assert result.ok is False
    if cleanup_ok:
        assert result.error_code == "CANCELLED"
    else:
        assert result.error_code == "SANDBOX_CLEANUP_FAILED"
        assert "could not be confirmed removed" in (result.safe_summary or "")
