"""Focused regressions for the PR 17 follow-up authority boundaries."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from macp.contracts.domain import Grant, ScopeRequest
from macp.sandbox.docker import (
    DockerAvailability,
    SandboxRequest,
    SandboxRunResult,
)
from macp.tools.broker import ToolBroker, ToolErrorCode
from macp.tools.file_tools import register_file_tools
from macp.tools.python_tool import default_artifact_id, register_python_tool
from macp.tools.registry import ToolRegistry
from macp.tools.workspace import PrivateWorkspace, WorkspaceError

OPERATION_ID = "operation_" + "f" * 64
USABLE = DockerAvailability("test", "test", "1.0", True, "")


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


def _grant(*, readable: tuple[str, ...], writable: tuple[str, ...] = ()) -> Grant:
    scope = ScopeRequest(
        tool_capabilities=("file.read", "python.run"),
        readable_resources=readable,
        writable_resources=writable,
    )
    return Grant(
        grant_id=_id("grant"),
        issuer_id=_id("user"),
        subject_id=_id("agent"),
        project_id=_id("project"),
        run_id=_id("run"),
        tool_capabilities=scope.tool_capabilities,
        readable_resources=readable,
        writable_resources=writable,
        delegable_subset=scope,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),  # noqa: UP017
        policy_version="policy_v1",
    )


def test_typed_grant_resolves_workspace_path_to_host_resource_id(
    tmp_path: Path,
) -> None:
    workspace = PrivateWorkspace(tmp_path)
    workspace.write_bytes("main.py", b"print(1)\n")
    resource_id = workspace.resource_id("main.py")
    grant = _grant(readable=(resource_id,))

    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    result = ToolBroker(registry).dispatch(
        OPERATION_ID,
        "file.read",
        {"path": "main.py"},
        grant,
    )

    assert result.ok is True
    assert result.stdout == "print(1)\n"


class _Executor:
    def __init__(
        self,
        on_run: Any = None,
        artifacts: Mapping[str, bytes] | None = None,
    ) -> None:
        self.requests: list[SandboxRequest] = []
        self.on_run = on_run
        self.artifacts = artifacts if artifacts is not None else {"out.txt": b"new"}

    def availability(self, *, refresh: bool = False) -> DockerAvailability:
        return USABLE

    def run(
        self, request: SandboxRequest, *, cancellation: object = None
    ) -> SandboxRunResult:
        self.requests.append(request)
        if self.on_run is not None:
            self.on_run()
        return SandboxRunResult(
            ok=True,
            exit_code=0,
            stdout="done",
            stderr="",
            timed_out=False,
            duration_ms=1,
            artifacts=self.artifacts,
        )


def _python_call(
    workspace: PrivateWorkspace,
    executor: _Executor,
    *,
    grant: Any,
    **kwargs: Any,
):
    registry = ToolRegistry()
    register_python_tool(registry, workspace, executor)
    return ToolBroker(registry).dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "main.py", "artifact_paths": ["out.txt"]},
        grant,
        **kwargs,
    )


def test_python_stages_only_the_authorized_script(tmp_path: Path) -> None:
    workspace = PrivateWorkspace(tmp_path)
    workspace.write_bytes("main.py", b"print(1)\n")
    workspace.write_bytes("secret.txt", b"do not stage")
    executor = _Executor()
    grant = _grant(
        readable=(workspace.resource_id("main.py"),),
        writable=(workspace.resource_id("out.txt"),),
    )

    result = _python_call(workspace, executor, grant=grant)

    assert result.ok is True
    assert executor.requests[0].files == {"main.py": b"print(1)\n"}


def test_generation_change_during_execution_publishes_no_artifacts(
    tmp_path: Path,
) -> None:
    workspace = PrivateWorkspace(tmp_path)
    workspace.write_bytes("main.py", b"print(1)\n")
    generation = {"value": 1}
    executor = _Executor(lambda: generation.update(value=2))
    grant = {
        "allowed_tools": ("python.run",),
        "readable_resources": ("main.py",),
        "writable_resources": ("out.txt",),
    }

    result = _python_call(
        workspace,
        executor,
        grant=grant,
        generation=1,
        generation_source=lambda: generation["value"],
    )

    assert result.error_code == ToolErrorCode.STALE_GENERATION
    assert result.artifact_ids == ()
    assert not (tmp_path / "out.txt").exists()


def test_cancellation_during_execution_publishes_no_artifacts(tmp_path: Path) -> None:
    workspace = PrivateWorkspace(tmp_path)
    workspace.write_bytes("main.py", b"print(1)\n")
    cancelled = {"value": False}
    executor = _Executor(lambda: cancelled.update(value=True))
    grant = {
        "allowed_tools": ("python.run",),
        "readable_resources": ("main.py",),
        "writable_resources": ("out.txt",),
    }

    result = _python_call(
        workspace,
        executor,
        grant=grant,
        cancellation_source=lambda: cancelled["value"],
    )

    assert result.error_code == ToolErrorCode.CANCELLED
    assert result.artifact_ids == ()
    assert not (tmp_path / "out.txt").exists()


def test_python_rejects_executor_artifacts_outside_declared_paths(
    tmp_path: Path,
) -> None:
    workspace = PrivateWorkspace(tmp_path)
    workspace.write_bytes("main.py", b"print(1)\n")
    executor = _Executor(artifacts={"out.txt": b"new", "extra.txt": b"secret"})
    grant = _grant(
        readable=(workspace.resource_id("main.py"),),
        writable=(workspace.resource_id("out.txt"),),
    )

    result = _python_call(workspace, executor, grant=grant)

    assert result.error_code == "ARTIFACT_REJECTED"
    assert result.artifact_ids == ()
    assert not (tmp_path / "out.txt").exists()
    assert not (tmp_path / "extra.txt").exists()


def test_python_commits_the_snapshot_used_for_artifact_ids(tmp_path: Path) -> None:
    workspace = PrivateWorkspace(tmp_path)
    workspace.write_bytes("main.py", b"print(1)\n")
    artifacts = {"out.txt": b"original"}
    executor = _Executor(artifacts=artifacts)
    grant = _grant(
        readable=(workspace.resource_id("main.py"),),
        writable=(workspace.resource_id("out.txt"),),
    )
    write_batch = workspace.write_bytes_atomic_batch

    def mutate_then_write(contents: Mapping[str, bytes], **kwargs) -> None:
        artifacts["out.txt"] = b"changed after validation"
        write_batch(contents, **kwargs)

    workspace.write_bytes_atomic_batch = mutate_then_write  # type: ignore[method-assign]

    result = _python_call(workspace, executor, grant=grant)

    assert result.ok is True
    assert workspace.read_bytes("out.txt") == b"original"
    assert result.artifact_ids == (
        default_artifact_id(
            path="out.txt",
            sha256=hashlib.sha256(b"original").hexdigest(),
            size=len(b"original"),
        ),
    )


def test_workspace_batch_rejects_ancestor_destinations_before_mutation(
    tmp_path: Path,
) -> None:
    workspace = PrivateWorkspace(tmp_path)

    with pytest.raises(WorkspaceError, match="cannot contain one another"):
        workspace.write_bytes_atomic_batch({"a": b"file", "a/b": b"child"})

    assert not (tmp_path / "a").exists()


def test_workspace_batch_restores_originals_after_late_commit_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = PrivateWorkspace(tmp_path)
    workspace.write_bytes("a.txt", b"old-a")
    workspace.write_bytes("b.txt", b"old-b")
    real_replace = os.replace
    failed = False

    def fail_second_install(source: Any, destination: Any) -> None:
        nonlocal failed
        if (
            Path(destination).name == "b.txt"
            and Path(source).name.endswith(".macp")
            and not failed
        ):
            failed = True
            raise OSError("injected install failure")
        real_replace(source, destination)

    monkeypatch.setattr("macp.tools.workspace.os.replace", fail_second_install)

    with pytest.raises(WorkspaceError):
        workspace.write_bytes_atomic_batch({"a.txt": b"new-a", "b.txt": b"new-b"})

    assert workspace.read_bytes("a.txt") == b"old-a"
    assert workspace.read_bytes("b.txt") == b"old-b"
