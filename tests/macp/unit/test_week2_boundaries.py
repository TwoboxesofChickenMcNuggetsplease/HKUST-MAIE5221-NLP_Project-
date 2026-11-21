"""Week-2 boundary regressions found in self-review before hand-over.

Each case names the failure it prevents. They are grouped by the layer they
attack: sandbox lifecycle, stream collection, artifact export, workspace I/O,
and the broker's execution fence.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from macp.sandbox.docker import (
    DockerAvailability,
    DockerExecutor,
    SandboxRequest,
    SandboxRunResult,
    _SandboxFailure,
)
from macp.sandbox.policy import SandboxLimits
from macp.tools.broker import ToolBroker, ToolErrorCode
from macp.tools.file_tools import register_file_tools
from macp.tools.python_tool import register_python_tool
from macp.tools.registry import ToolDefinition, ToolRegistry
from macp.tools.workspace import PrivateWorkspace, WorkspaceError, WorkspaceQuotaError

OPERATION_ID = "operation_" + "b" * 64

USABLE = DockerAvailability("test", "test", "1.0", True, "")


def _tar(names: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, content in names.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def _executor(monkeypatch: pytest.MonkeyPatch, calls: list[str]) -> DockerExecutor:
    """Executor whose every ``docker`` call is recorded and answered by ``calls``."""

    executor = DockerExecutor("macp-sandbox:test", availability=USABLE)

    def fake_docker(
        args: list[str],
        timeout: float,
        *,
        what: str,
        input_bytes: bytes | None = None,
        input_file: Any = None,
    ) -> subprocess.CompletedProcess[bytes]:
        calls.append(what)
        if what == "create":
            return subprocess.CompletedProcess(args, 1, b"", b"create exploded")
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(executor, "_docker", fake_docker)
    return executor


# ---------------------------------------------------------------------------
# Lifecycle: cleanup must reflect reality.
# ---------------------------------------------------------------------------


def test_failed_create_is_not_reported_as_a_cleanup_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``docker rm`` on a container that never existed must not be attempted.

    It returns non-zero, so the previous code reported ``cleanup_ok=False`` for
    every refused ``create`` and made a clean refusal look like a leak.
    """

    calls: list[str] = []
    executor = _executor(monkeypatch, calls)

    result = executor.run(SandboxRequest(command=("python", "-c", "print(1)")))

    assert result.error_code == "SANDBOX_CREATE_FAILED"
    assert result.cleanup_ok is True
    assert "remove" not in calls


def test_created_container_is_always_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    executor = DockerExecutor("macp-sandbox:test", availability=USABLE)

    def fake_docker(
        args: list[str],
        timeout: float,
        *,
        what: str,
        input_bytes: bytes | None = None,
        input_file: Any = None,
    ) -> subprocess.CompletedProcess[bytes]:
        calls.append(what)
        if what == "start":
            return subprocess.CompletedProcess(args, 1, b"", b"start exploded")
        if what == "wait":
            return subprocess.CompletedProcess(args, 0, b"0\n", b"")
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(executor, "_docker", fake_docker)

    result = executor.run(SandboxRequest(command=("python", "-c", "print(1)")))

    assert result.error_code == "SANDBOX_START_FAILED"
    assert "remove" in calls
    assert result.cleanup_ok is True


# ---------------------------------------------------------------------------
# Streams: oversized output is truncated, never dropped.
# ---------------------------------------------------------------------------


def test_large_stream_is_truncated_instead_of_discarded() -> None:
    """A 9 MiB stream used to fail the artifact limit and become empty output."""

    payload = b"a" * (9 * 1024 * 1024)
    archive = _tar({"/tmp/.macp.out": payload})

    content = DockerExecutor._extract_single(
        archive, "/tmp/.macp.out", max_bytes=16064, truncate=True
    )

    assert len(content) == 16064


def test_oversized_artifact_is_still_rejected() -> None:
    payload = b"a" * (9 * 1024 * 1024)
    archive = _tar({"report.bin": payload})

    with pytest.raises(_SandboxFailure):
        DockerExecutor._extract_single(archive, "report.bin")


def test_collected_streams_are_bounded_by_the_output_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executor = DockerExecutor("macp-sandbox:test", availability=USABLE)
    archive = _tar({"/tmp/.macp.out": b"x" * 100_000})

    def fake_docker(
        args: list[str],
        timeout: float,
        *,
        what: str,
        input_bytes: bytes | None = None,
        input_file: Any = None,
    ) -> subprocess.CompletedProcess[bytes]:
        if what == "stream" and args[-2].endswith(".macp.out"):
            return subprocess.CompletedProcess(args, 0, archive, b"")
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(executor, "_docker", fake_docker)
    limits = SandboxLimits()
    deadline = datetime.now(timezone.utc) + timedelta(seconds=5)  # noqa: UP017

    stdout, stderr = executor._collect_streams("macp-0123456789ab", limits, deadline)

    assert len(stdout) == limits.max_output_chars
    assert stderr == ""


def test_deadline_is_enforced_rather_than_widened() -> None:
    """A passed deadline must fail, not grant every step a one-second floor."""

    executor = DockerExecutor("macp-sandbox:test", availability=USABLE)

    with pytest.raises(_SandboxFailure) as excinfo:
        executor._docker(["wait", "macp-0123456789ab"], 0.0, what="wait")

    assert excinfo.value.code == "SANDBOX_TIMEOUT"


# ---------------------------------------------------------------------------
# Artifact export and image reference validation.
# ---------------------------------------------------------------------------


def test_missing_artifacts_are_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executor = DockerExecutor("macp-sandbox:test", availability=USABLE)

    def fake_docker(
        args: list[str],
        timeout: float,
        *,
        what: str,
        input_bytes: bytes | None = None,
        input_file: Any = None,
    ) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(args, 1, b"", b"no such file")

    monkeypatch.setattr(executor, "_docker", fake_docker)
    limits = SandboxLimits()
    deadline = datetime.now(timezone.utc) + timedelta(seconds=5)  # noqa: UP017

    exported, missing = executor._export(
        "macp-0123456789ab", ("result.txt",), limits, deadline
    )

    assert exported == {}
    assert missing == ("result.txt",)


@pytest.mark.parametrize(
    "image",
    ["--privileged", "-v", "image with space", "a" * 300, ""],
)
def test_unsafe_image_reference_is_rejected(image: str) -> None:
    with pytest.raises(ValueError):
        DockerExecutor(image)


def test_normal_image_reference_is_accepted() -> None:
    executor = DockerExecutor("registry.example/macp-sandbox@sha256:" + "a" * 64)

    assert executor.image.startswith("registry.example/")


# ---------------------------------------------------------------------------
# Workspace I/O: bounded, descriptor-based, no silent skipping.
# ---------------------------------------------------------------------------


def test_read_is_bounded_and_can_truncate(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    workspace = PrivateWorkspace(root)
    workspace.write_bytes("big.txt", b"z" * 20_000)

    assert workspace.read_bytes("big.txt", max_bytes=100, truncate=True) == b"z" * 100
    with pytest.raises(WorkspaceQuotaError):
        workspace.read_bytes("big.txt", max_bytes=100)


def test_filesystem_root_is_rejected() -> None:
    with pytest.raises(WorkspaceError):
        PrivateWorkspace(Path(Path.cwd().anchor))


def test_symlink_read_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"secret")
    (root / "link.txt").symlink_to(outside)
    workspace = PrivateWorkspace(root)

    with pytest.raises(Exception) as excinfo:
        workspace.read_bytes("link.txt")

    assert "symbolic" in str(excinfo.value).lower() or "escape" in str(excinfo.value).lower()


@pytest.mark.skipif(sys.platform == "win32", reason="mkfifo is POSIX only")
def test_fifo_write_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    os.mkfifo(root / "pipe")
    workspace = PrivateWorkspace(root)

    # Either the non-blocking open is refused (ENXIO, no reader) or the
    # descriptor is not a regular file. Both are refusals, never a hang.
    with pytest.raises(WorkspaceError) as excinfo:
        workspace.write_bytes("pipe", b"x")

    assert "regular file" in str(excinfo.value) or "opened" in str(excinfo.value)


def test_snapshot_fails_when_the_tree_exceeds_the_quota(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    workspace = PrivateWorkspace(root, limits=SandboxLimits(workspace_mb=1))
    workspace.write_bytes("a.txt", b"a" * 600_000)
    workspace.write_bytes("b.txt", b"b" * 600_000)

    with pytest.raises(WorkspaceError):
        workspace.snapshot()


# ---------------------------------------------------------------------------
# File tool and python tool boundaries.
# ---------------------------------------------------------------------------


def test_file_write_rejects_a_lone_surrogate(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    workspace = PrivateWorkspace(root)
    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    broker = ToolBroker(registry)

    result = broker.dispatch(
        OPERATION_ID,
        "file.write",
        {"path": "note.txt", "content": chr(0xD800)},
        {"allowed_tools": ("file.write",)},
    )

    assert result.ok is False
    assert result.error_code == "INVALID_CONTENT"
    assert not (root / "note.txt").exists()


@dataclass
class _FakeExecutor:
    result: SandboxRunResult
    requests: list[SandboxRequest] = field(default_factory=list)

    def availability(self, *, refresh: bool = False) -> DockerAvailability:
        return USABLE

    def run(self, request: SandboxRequest) -> SandboxRunResult:
        self.requests.append(request)
        return self.result


def _ok_result(**overrides: Any) -> SandboxRunResult:
    fields: dict[str, Any] = {
        "ok": True,
        "exit_code": 0,
        "stdout": "",
        "stderr": "",
        "timed_out": False,
        "duration_ms": 1,
    }
    fields.update(overrides)
    return SandboxRunResult(**fields)


def _python_broker(
    workspace: PrivateWorkspace, result: SandboxRunResult
) -> tuple[ToolBroker, _FakeExecutor]:
    registry = ToolRegistry()
    executor = _FakeExecutor(result)
    register_python_tool(registry, workspace, executor)  # type: ignore[arg-type]
    return ToolBroker(registry), executor


def test_rejected_artifact_does_not_leave_a_partial_write(tmp_path: Path) -> None:
    """One bad path must be refused before any artifact is written."""

    root = tmp_path / "ws"
    root.mkdir()
    workspace = PrivateWorkspace(root)
    workspace.write_bytes("main.py", b"print('x')\n")
    result = _ok_result(artifacts={"good.txt": b"ok", "../escape.txt": b"bad"})
    broker, _ = _python_broker(workspace, result)

    dispatched = broker.dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "main.py", "artifact_paths": ["good.txt", "../escape.txt"]},
        {"allowed_tools": ("python.run",)},
    )

    assert dispatched.error_code == "ARTIFACT_REJECTED"
    assert not (root / "good.txt").exists()


def test_cleanup_failure_is_not_reported_as_success(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    workspace = PrivateWorkspace(root)
    workspace.write_bytes("main.py", b"print('x')\n")
    broker, _ = _python_broker(workspace, _ok_result(cleanup_ok=False))

    result = broker.dispatch(
        OPERATION_ID, "python.run", {"path": "main.py"}, {"allowed_tools": ("python.run",)}
    )

    assert result.ok is False
    assert result.error_code == "SANDBOX_CLEANUP_FAILED"


def test_missing_artifact_is_described(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    workspace = PrivateWorkspace(root)
    workspace.write_bytes("main.py", b"print('x')\n")
    broker, _ = _python_broker(
        workspace, _ok_result(missing_artifacts=("report.txt",))
    )

    result = broker.dispatch(
        OPERATION_ID,
        "python.run",
        {"path": "main.py", "artifact_paths": ["report.txt"]},
        {"allowed_tools": ("python.run",)},
    )

    assert result.ok is True
    assert "not produced" in result.safe_summary


# ---------------------------------------------------------------------------
# Broker execution fence.
# ---------------------------------------------------------------------------

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"resource_ids": {"type": "array", "items": {"type": "string"}}},
    "required": ["resource_ids"],
    "additionalProperties": False,
}


def _scoped_broker(calls: list[str]) -> ToolBroker:
    registry = ToolRegistry()

    def handler(**_: Any) -> str:
        calls.append("called")
        return "ok"

    registry.register(
        ToolDefinition(
            name="doc.read",
            description="Read resources.",
            parameters=_SCHEMA,
            resource_parameter="resource_ids",
            resource_access="read",
        ),
        handler,
    )
    return ToolBroker(registry)


class _SlowScopeGrant(dict):
    """Grant whose second resource-scope read outlives the deadline."""

    def __init__(self, pause: float) -> None:
        super().__init__(allowed_tools=("doc.read",), readable_resources=("res_a",))
        self._pause = pause
        self._reads = 0

    @property
    def reads(self) -> int:
        return self._reads

    def __getitem__(self, key: str) -> Any:
        if key == "readable_resources":
            self._reads += 1
            # The first read happens before the availability probe; only the
            # second one runs after the pre-handler fence has passed.
            if self._reads == 2:
                time.sleep(self._pause)
        return super().__getitem__(key)


def test_deadline_is_rechecked_after_the_final_scope_read() -> None:
    calls: list[str] = []
    broker = _scoped_broker(calls)
    grant = _SlowScopeGrant(pause=0.7)
    deadline = datetime.now(timezone.utc) + timedelta(  # noqa: UP017
        milliseconds=300
    )

    result = broker.dispatch(
        OPERATION_ID,
        "doc.read",
        {"resource_ids": ["res_a"]},
        grant,
        deadline_at=deadline,
    )

    assert grant.reads == 2
    assert result.ok is False
    assert result.error_code == ToolErrorCode.DEADLINE_EXCEEDED
    assert calls == []


def test_boolean_generation_is_refused() -> None:
    calls: list[str] = []
    broker = _scoped_broker(calls)

    result = broker.dispatch(
        OPERATION_ID,
        "doc.read",
        {"resource_ids": ["res_a"]},
        {"allowed_tools": ("doc.read",), "readable_resources": ("res_a",)},
        generation=True,  # type: ignore[arg-type]
        expected_generation=1,
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.STALE_GENERATION
    assert calls == []


def test_negative_generation_is_refused() -> None:
    calls: list[str] = []
    broker = _scoped_broker(calls)

    result = broker.dispatch(
        OPERATION_ID,
        "doc.read",
        {"resource_ids": ["res_a"]},
        {"allowed_tools": ("doc.read",), "readable_resources": ("res_a",)},
        generation=-1,
        expected_generation=-1,
    )

    assert result.error_code == ToolErrorCode.STALE_GENERATION
    assert calls == []


def test_matching_generation_still_runs() -> None:
    calls: list[str] = []
    broker = _scoped_broker(calls)

    result = broker.dispatch(
        OPERATION_ID,
        "doc.read",
        {"resource_ids": ["res_a"]},
        {"allowed_tools": ("doc.read",), "readable_resources": ("res_a",)},
        generation=3,
        expected_generation=3,
    )

    assert result.ok is True
    assert calls == ["called"]
