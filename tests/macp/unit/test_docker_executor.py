"""Unit tests for the Docker executor that do not need a daemon.

They lock the parts that must be true even when Docker is absent: the refusal
path, the fixed flag set, and the tar builder's path checks. Runtime isolation
is covered by the ``sandbox`` suite.
"""

from __future__ import annotations

from typing import Any

import pytest

from macp.sandbox.docker import (
    DockerAvailability,
    DockerExecutor,
    SandboxRequest,
    _SandboxFailure,
    _tar_stream,
    probe_docker,
)
from macp.sandbox.policy import SandboxLimits


def _tar_files(files: dict[str, bytes]) -> bytes:
    """In-memory form of the executor's spooled archive, for assertions."""

    with _tar_stream(files) as stream:
        return stream.read()


def test_missing_client_is_unusable() -> None:
    availability = probe_docker(docker_bin="/nonexistent/docker")

    assert availability.usable is False
    assert "not found" in availability.reason


def test_unusable_daemon_refuses_without_invoking_docker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Any] = []

    def fake_run(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        raise AssertionError("docker must not be called when unavailable")

    monkeypatch.setattr("macp.sandbox.docker.subprocess.run", fake_run)
    executor = DockerExecutor(
        "macp-sandbox:test",
        availability=DockerAvailability(None, None, None, False, "offline"),
    )

    result = executor.run(SandboxRequest(command=("python", "-c", "print(1)")))

    assert result.ok is False
    assert result.error_code == "SANDBOX_UNAVAILABLE"
    assert calls == []


def test_isolation_flags_are_fixed_and_privilege_free() -> None:
    executor = DockerExecutor("macp-sandbox:test")
    flags = " ".join(executor._resource_flags(SandboxLimits()))

    assert "--read-only" in flags
    assert "--network=none" in flags
    assert "--pids-limit=128" in flags
    assert "--user=65534:65534" in flags
    assert "--cap-drop=ALL" in flags
    assert "--security-opt=no-new-privileges" in flags
    assert "--tmpfs=/workspace" in flags
    assert "size=64m" in flags
    assert "--label=macp.sandbox=1" in flags

    # The escape hatches must never appear.
    assert "--privileged" not in flags
    assert "--volume" not in flags
    assert "-v " not in flags
    assert "docker.sock" not in flags


def test_tar_rejects_traversal_paths() -> None:
    with pytest.raises(_SandboxFailure):
        _tar_files({"../escape.txt": b"x"})


def test_tar_rejects_absolute_paths() -> None:
    with pytest.raises(_SandboxFailure):
        _tar_files({"/etc/passwd": b"x"})


def test_tar_rejects_non_bytes_content() -> None:
    with pytest.raises(_SandboxFailure):
        _tar_files({"file.txt": "text"})  # type: ignore[dict-item]


def test_tar_accepts_a_normal_tree() -> None:
    archive = _tar_files({"notes/todo.txt": b"buy milk"})

    assert archive.startswith(b"notes/todo.txt") or b"notes/todo.txt" in archive


def test_cleanup_refuses_a_foreign_container_name() -> None:
    executor = DockerExecutor("macp-sandbox:test")

    assert executor._remove("some-other-container") is False
