"""Unit tests for the Docker executor that do not need a daemon.

They pin the parts that were wrong in a real-runtime review and must stay true
without Docker: the staging order (tmpfs only exists while the container runs),
collection before teardown, timeout classification, teardown reconciliation by
name, streaming reads that never buffer a whole archive, and the fixed flag set.
"""

from __future__ import annotations

import io
import shlex
import subprocess
import tarfile
from types import SimpleNamespace
from typing import Any

import pytest

from macp.sandbox.docker import (
    DockerAvailability,
    DockerExecutor,
    SandboxRequest,
    _SandboxFailure,
    _SandboxTimeout,
    _tar_stream,
    probe_docker,
)
from macp.sandbox.policy import SandboxLimits

USABLE = DockerAvailability("test", "test", "1.0", True, "")


def _completed(args: list[str], code: int = 0, out: bytes = b"", err: bytes = b""):
    return subprocess.CompletedProcess(args, code, out, err)


class _Recorder:
    """Answers every docker call and records the order."""

    def __init__(
        self,
        *,
        status: bytes = b"0",
        timeout_on: str | None = None,
        capture_error: Exception | None = None,
        payload: bytes = b"",
        present: tuple[str, ...] | None = None,
        remove_code: int = 0,
        inspect: tuple[int, bytes] = (0, b""),
    ) -> None:
        self.calls: list[str] = []
        self.status = status
        self.timeout_on = timeout_on
        self.capture_error = capture_error
        self.payload = payload
        self.present = present
        self.remove_code = remove_code
        self.inspect = inspect

    def docker(
        self,
        args: list[str],
        timeout: float,
        *,
        what: str,
        input_bytes: bytes | None = None,
        input_file: Any = None,
    ):
        self.calls.append(what)
        if what == self.timeout_on:
            raise _SandboxTimeout(f"{what} timed out")
        if what == "status":
            return _completed(args, 0, self.status)
        if what == "probe":
            # ``docker exec ... sh -c "test -f <path>"``: the path is the last
            # word of the shell command, not of the argv.
            path = shlex.split(args[-1])[-1]
            if self.present is None:
                return _completed(args, 0)
            return _completed(args, 0 if path in self.present else 1)
        if what == "remove":
            return _completed(args, self.remove_code, b"", b"rm failed")
        if what == "inspect":
            code, err = self.inspect
            return _completed(args, code, b"", err)
        return _completed(args, 0)

    def capture(
        self,
        args: list[str],
        timeout: float,
        *,
        max_bytes: int,
        truncate: bool,
        what: str,
    ) -> bytes:
        self.calls.append(what)
        if self.capture_error is not None:
            raise self.capture_error
        return self.payload[:max_bytes]


def _executor(
    recorder: _Recorder, limits: SandboxLimits | None = None
) -> DockerExecutor:
    executor = DockerExecutor("macp-sandbox:test", availability=USABLE, limits=limits)
    executor._docker = recorder.docker  # type: ignore[method-assign]
    executor._capture_member = recorder.capture  # type: ignore[method-assign]
    return executor


def _request(**overrides: Any) -> SandboxRequest:
    fields: dict[str, Any] = {"command": ("python", "-c", "print(1)")}
    fields.update(overrides)
    return SandboxRequest(**fields)


# ---------------------------------------------------------------------------
# Probe and construction.
# ---------------------------------------------------------------------------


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

    result = executor.run(_request())

    assert result.ok is False
    assert result.error_code == "SANDBOX_UNAVAILABLE"
    assert calls == []


@pytest.mark.parametrize(
    "image", ["--privileged", "-v", "image with space", "a" * 300, ""]
)
def test_unsafe_image_reference_is_rejected(image: str) -> None:
    with pytest.raises(ValueError):
        DockerExecutor(image)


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
    # The local log driver compresses by default and refuses to start when
    # compression is on with max-file=1.
    assert "--log-opt=compress=false" in flags

    assert "--privileged" not in flags
    assert "--volume" not in flags
    assert "-v " not in flags
    assert "docker.sock" not in flags


# ---------------------------------------------------------------------------
# Lifecycle order.
# ---------------------------------------------------------------------------


def test_staging_runs_after_start_and_before_the_gate() -> None:
    """The tmpfs is only mounted once the container runs.

    Copying before ``start`` wrote into the read-only container filesystem and
    failed with "container rootfs is marked read-only", so a normal job could
    never stage its input.
    """

    recorder = _Recorder()
    executor = _executor(recorder)

    result = executor.run(_request(files={"main.py": b"print(42)\n"}))

    order = recorder.calls
    assert result.ok is True
    assert order.index("start") < order.index("copy-in")
    assert order.index("copy-in") < order.index("gate")
    assert order.index("gate") < order.index("wait")


def test_collection_runs_before_teardown() -> None:
    """Both tmpfs mounts disappear when the container stops.

    Reading after ``docker wait`` returned nothing, yet the job was reported as
    a success with empty output.
    """

    recorder = _Recorder()
    executor = _executor(recorder)

    executor.run(_request())

    order = recorder.calls
    assert order.index("probe") < order.index("remove")
    assert order.index("status") < order.index("remove")


def test_lifecycle_order_is_complete() -> None:
    recorder = _Recorder()
    executor = _executor(recorder)

    executor.run(_request(files={"main.py": b"x"}))

    assert recorder.calls == [
        "create",
        "start",
        "copy-in",
        "gate",  # release the command
        "wait",  # until the status file appears
        "status",
        "probe",  # stdout exists
        "stream",
        "probe",  # stderr exists
        "stream",
        "gate",  # release the entry process
        "remove",
    ]


def test_normal_exit_is_reported_with_the_real_status() -> None:
    recorder = _Recorder(status=b"3")
    executor = _executor(recorder)

    result = executor.run(_request())

    assert result.ok is False
    assert result.exit_code == 3
    assert result.timed_out is False
    assert result.error_code is None


# ---------------------------------------------------------------------------
# Timeout classification.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("step", ["create", "copy-in", "start", "wait"])
def test_a_timeout_in_any_step_is_reported_as_a_timeout(step: str) -> None:
    recorder = _Recorder(timeout_on=step)
    executor = _executor(recorder)

    result = executor.run(_request(files={"main.py": b"x"}))

    assert result.ok is False
    assert result.error_code == "SANDBOX_TIMEOUT"
    assert result.timed_out is True


def test_a_timed_out_create_still_reconciles_by_name() -> None:
    """The daemon may have created the container before the client gave up."""

    recorder = _Recorder(timeout_on="create")
    executor = _executor(recorder)

    executor.run(_request())

    assert "remove" in recorder.calls


# ---------------------------------------------------------------------------
# Teardown reconciliation.
# ---------------------------------------------------------------------------


def test_absent_container_is_a_clean_cleanup() -> None:
    recorder = _Recorder(
        remove_code=1, inspect=(1, b"Error: No such container: macp-0123456789ab")
    )
    executor = _executor(recorder)

    result = executor.run(_request())

    assert result.cleanup_ok is True


def test_unknown_container_state_is_not_a_clean_cleanup() -> None:
    recorder = _Recorder(remove_code=1, inspect=(1, b"Cannot connect to the daemon"))
    executor = _executor(recorder)

    result = executor.run(_request())

    assert result.cleanup_ok is False


def test_cleanup_refuses_a_foreign_container_name() -> None:
    executor = DockerExecutor("macp-sandbox:test")

    assert executor._remove("some-other-container") is False


# ---------------------------------------------------------------------------
# Transfer failures versus empty output.
# ---------------------------------------------------------------------------


def test_transfer_failure_is_not_reported_as_empty_output() -> None:
    recorder = _Recorder(
        capture_error=_SandboxFailure("SANDBOX_TRANSFER_FAILED", "copy broke")
    )
    executor = _executor(recorder)

    result = executor.run(_request())

    assert result.ok is False
    assert result.error_code == "SANDBOX_TRANSFER_FAILED"


def test_absent_stream_is_genuinely_empty() -> None:
    recorder = _Recorder(present=())
    executor = _executor(recorder)

    result = executor.run(_request())

    assert result.ok is True
    assert result.stdout == ""
    assert result.stderr == ""
    assert "stream" not in recorder.calls


def test_missing_artifact_is_reported_and_present_one_exported() -> None:
    recorder = _Recorder(
        present=("/tmp/.macp.out", "/tmp/.macp.err", "/workspace/out.txt")
    )
    recorder.payload = b"artifact"
    executor = _executor(recorder)

    result = executor.run(_request(artifact_paths=("out.txt", "missing.txt")))

    assert result.ok is True
    assert dict(result.artifacts) == {"out.txt": b"artifact"}
    assert result.missing_artifacts == ("missing.txt",)


def test_oversized_artifact_is_rejected() -> None:
    recorder = _Recorder(
        present=("/tmp/.macp.out", "/tmp/.macp.err", "/workspace/out.bin"),
        capture_error=_SandboxFailure("ARTIFACT_REJECTED", "too large"),
    )
    executor = _executor(recorder)

    result = executor.run(_request(artifact_paths=("out.bin",)))

    assert result.ok is False
    assert result.error_code == "ARTIFACT_REJECTED"


# ---------------------------------------------------------------------------
# Streaming reader: bounded, and tolerant of ordinary names.
# ---------------------------------------------------------------------------


def _archive(names: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, content in names.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def _process(payload: bytes) -> Any:
    return SimpleNamespace(stdout=io.BytesIO(payload))


def test_reader_returns_at_most_the_requested_bytes() -> None:
    payload = b"x" * 100_000
    archive = _archive({"/tmp/.macp.out": payload})

    data = DockerExecutor._read_member(_process(archive), 16_064, True)

    assert len(data) == 16_064


def test_reader_takes_the_first_member_only() -> None:
    archive = _archive({"first.txt": b"one", "second.txt": b"two"})

    data = DockerExecutor._read_member(_process(archive), 1024, False)

    assert data == b"one"


def test_reader_rejects_an_oversized_artifact_without_truncation() -> None:
    archive = _archive({"big.bin": b"x" * 100})

    with pytest.raises(_SandboxFailure) as excinfo:
        DockerExecutor._read_member(_process(archive), 10, False)

    assert excinfo.value.code == "ARTIFACT_REJECTED"


def test_reader_rejects_a_non_regular_member() -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo(name="link")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        archive.addfile(info)

    with pytest.raises(_SandboxFailure) as excinfo:
        DockerExecutor._read_member(_process(buffer.getvalue()), 1024, False)

    assert excinfo.value.code == "SANDBOX_TRANSFER_FAILED"


def test_reader_rejects_a_corrupt_stream() -> None:
    with pytest.raises(_SandboxFailure) as excinfo:
        DockerExecutor._read_member(_process(b"not a tar"), 1024, False)

    assert excinfo.value.code == "SANDBOX_TRANSFER_FAILED"


def test_snapshot_paths_accept_ordinary_file_names() -> None:
    """The staging rule must match what the workspace can contain.

    A stricter, separate rule rejected a name with a space and made every
    snapshot fail, even when running an unrelated script.
    """

    with _tar_stream(
        {"my notes.txt": b"hello", "src/main.py": b"x"}
    ) as stream, tarfile.open(fileobj=stream, mode="r:") as archive:
        members = archive.getmembers()

    names = [member.name for member in members]
    assert "my notes.txt" in names
    assert "src/main.py" in names
    # Parent directories are explicit and owned by the sandbox user, so a job
    # can write an artifact into a subdirectory.
    directory = next(member for member in members if member.name == "src")
    assert directory.isdir()
    assert directory.uid == 65534


def test_snapshot_paths_still_reject_traversal() -> None:
    with pytest.raises(_SandboxFailure):
        _tar_stream({"../escape.txt": b"x"})
