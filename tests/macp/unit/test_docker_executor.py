"""Unit tests for the Docker executor that do not need a daemon.

They pin the parts that were wrong in a real-runtime review and must stay true
without Docker: the staging order (tmpfs only exists while the container runs),
collection before teardown, timeout classification, teardown reconciliation by
name, bounded reads that never buffer a whole artifact, the transfer channel
(``docker exec``, which sees the tmpfs; ``docker cp`` does not), and the fixed
flag set.
"""

from __future__ import annotations

import io
import shlex
import subprocess
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from macp.sandbox.docker import (
    _STAGE_SCRIPT,
    DockerAvailability,
    DockerExecutor,
    SandboxRequest,
    _ExecResult,
    _SandboxFailure,
    _SandboxTimeout,
    _staging_plan,
    probe_docker,
)
from macp.sandbox.policy import SandboxLimits

USABLE = DockerAvailability("test", "test", "1.0", True, "")
CONTAINER_NAME = "macp-" + "a" * 32


def _completed(args: list[str], code: int = 0, out: bytes = b"", err: bytes = b""):
    return subprocess.CompletedProcess(args, code, out, err)


class _Recorder:
    """Answers every docker call and records the order."""

    def __init__(
        self,
        *,
        exit_code: int = 0,
        timeout_on: str | None = None,
        capture_error: Exception | None = None,
        payload: bytes = b"",
        stdout: bytes = b"",
        stderr: bytes = b"",
        present: tuple[str, ...] | None = None,
        remove_code: int = 0,
        inspect: tuple[int, bytes] = (0, b""),
        stage_error: bytes | None = None,
    ) -> None:
        self.calls: list[str] = []
        self.exit_code = exit_code
        self.timeout_on = timeout_on
        self.capture_error = capture_error
        self.payload = payload
        self.stdout = stdout
        self.stderr = stderr
        self.present = present
        self.remove_code = remove_code
        self.inspect = inspect
        self.stage_error = stage_error
        self.stage_args: list[list[str]] = []
        self.stage_input: list[bytes] = []
        self.create_args: list[str] = []
        self.run_args: list[str] = []

    def docker(
        self,
        args: list[str],
        timeout: float,
        *,
        what: str,
        input_bytes: bytes | None = None,
    ):
        self.calls.append(what)
        if what == self.timeout_on:
            raise _SandboxTimeout(f"{what} timed out")
        if what == "create":
            self.create_args = args
            return _completed(args, 0)
        if what == "copy-in":
            self.stage_args.append(args)
            self.stage_input.append(input_bytes or b"")
            if self.stage_error is not None:
                return _completed(args, 1, b"", self.stage_error)
            return _completed(args, 0)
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

    def read_file(
        self,
        name: str,
        absolute_path: str,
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
    executor._read_file = recorder.read_file  # type: ignore[method-assign]

    def execute(name: str, request: SandboxRequest, *_: Any) -> _ExecResult:
        recorder.calls.append("run")
        recorder.run_args = ["exec", name, *request.command]
        if recorder.timeout_on == "run":
            cleanup_ok = executor._remove(name)
            return _ExecResult(
                None,
                recorder.stdout.decode("utf-8", errors="replace"),
                recorder.stderr.decode("utf-8", errors="replace"),
                timed_out=True,
                cleanup_ok=cleanup_ok,
            )
        return _ExecResult(
            recorder.exit_code,
            recorder.stdout.decode("utf-8", errors="replace"),
            recorder.stderr.decode("utf-8", errors="replace"),
        )

    executor._execute = execute  # type: ignore[method-assign]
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
    assert "--tmpfs=/tmp" in flags
    assert "--tmpfs=/run" not in flags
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


def test_staging_runs_after_start_and_before_foreground_exec() -> None:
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
    assert order.index("copy-in") < order.index("run")


def test_collection_runs_before_teardown() -> None:
    """Artifacts are exported while the idle container still holds tmpfs."""

    recorder = _Recorder()
    executor = _executor(recorder)

    executor.run(_request(artifact_paths=("out.txt",)))

    order = recorder.calls
    assert order.index("probe") < order.index("remove")
    assert order.index("run") < order.index("remove")


def test_lifecycle_order_is_complete() -> None:
    recorder = _Recorder()
    executor = _executor(recorder)

    executor.run(_request(files={"main.py": b"x"}))

    assert recorder.calls == [
        "create",
        "start",
        "copy-in",
        "run",  # foreground exec; its daemon status is authoritative
        "remove",
    ]


def test_idle_container_holds_tmpfs_and_foreground_exec_uses_argv() -> None:
    recorder = _Recorder()
    executor = _executor(recorder)
    command = ("python", "-c", "print('ok')")

    result = executor.run(_request(command=command))

    assert result.ok is True
    assert recorder.create_args[-2:] == ["sleep", "infinity"]
    assert recorder.run_args[0] == "exec"
    assert recorder.run_args[2:] == list(command)


def test_normal_exit_is_reported_with_the_real_status() -> None:
    recorder = _Recorder(exit_code=3)
    executor = _executor(recorder)

    result = executor.run(_request())

    assert result.ok is False
    assert result.exit_code == 3
    assert result.timed_out is False
    assert result.error_code is None
    assert "wait" not in recorder.calls


class _FakeExecProcess:
    def __init__(
        self,
        stdout: bytes,
        stderr: bytes,
        *,
        exit_code: int = 0,
        timeout: bool = False,
        events: list[str] | None = None,
    ) -> None:
        self.stdout = _CountingBytesIO(stdout)
        self.stderr = _CountingBytesIO(stderr)
        self.returncode: int | None = None if timeout else exit_code
        self.timeout = timeout
        self.events = events if events is not None else []
        self.wait_calls = 0

    def wait(self, timeout: float | None = None) -> int:
        self.wait_calls += 1
        # A job that never finishes: every poll observes the same thing. The
        # executor's budget, not the fake's patience, decides when it stops.
        if self.timeout:
            self.events.append("client-wait-timeout")
            raise subprocess.TimeoutExpired("docker exec", timeout)
        self.events.append("client-wait")
        return self.returncode or 0

    def poll(self) -> int | None:
        return self.returncode

    def kill(self) -> None:
        self.events.append("client-kill")
        self.returncode = -9
        # A killed client is no longer "still running": a later wait must
        # return, exactly as the real Popen does after SIGKILL.
        self.timeout = False


class _CountingBytesIO(io.BytesIO):
    def __init__(self, value: bytes) -> None:
        super().__init__(value)
        self.bytes_read = 0

    def read1(self, size: int = -1) -> bytes:
        chunk = super().read1(size)
        self.bytes_read += len(chunk)
        return chunk


class _FailingBytesIO(io.BytesIO):
    def read1(self, size: int = -1) -> bytes:
        raise RuntimeError("stream read failed")


def _future_deadline() -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=10)  # noqa: UP017


def test_foreground_exec_drains_both_streams_and_keeps_bounded_prefixes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limits = SandboxLimits(timeout_seconds=5, max_output_chars=8)
    stdout = b"a" * 1_000_000
    stderr = b"error-detail"
    process = _FakeExecProcess(stdout, stderr, exit_code=3)
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def fake_popen(args: list[str], **kwargs: Any) -> _FakeExecProcess:
        calls.append((args, kwargs))
        return process

    monkeypatch.setattr("macp.sandbox.docker.subprocess.Popen", fake_popen)
    executor = DockerExecutor("macp-sandbox:test", availability=USABLE, limits=limits)
    command = ("python", "-c", "print('safe')")

    result = executor._execute(
        "macp-0123456789ab",
        _request(command=command),
        limits,
        _future_deadline(),
    )

    assert result.exit_code == 3
    assert result.stdout == "a" * 8
    assert result.stderr == "error-de"
    assert process.stdout.bytes_read == len(stdout)
    assert process.stderr.bytes_read == len(stderr)
    assert calls[0][0] == ["docker", "exec", "macp-0123456789ab", *command]
    assert calls[0][1]["stdout"] is subprocess.PIPE
    assert calls[0][1]["stderr"] is subprocess.PIPE


def test_foreground_exec_removes_container_before_client_cleanup_on_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    process = _FakeExecProcess(
        b"partial output", b"partial error", timeout=True, events=events
    )

    def fake_popen(*args: Any, **kwargs: Any) -> _FakeExecProcess:
        return process

    monkeypatch.setattr("macp.sandbox.docker.subprocess.Popen", fake_popen)
    executor = DockerExecutor("macp-sandbox:test", availability=USABLE)

    def remove(name: str) -> bool:
        events.append("daemon-remove")
        return False

    executor._remove = remove  # type: ignore[method-assign]
    result = executor._execute(
        "macp-0123456789ab",
        _request(),
        SandboxLimits(timeout_seconds=0.05),
        _future_deadline(),
    )

    assert result.timed_out is True
    assert result.exit_code is None
    assert result.cleanup_ok is False
    assert result.stdout == "partial output"
    assert result.stderr == "partial error"
    assert events.index("daemon-remove") < events.index("client-kill")


@pytest.mark.parametrize("timeout", [False, True])
def test_stream_read_failure_keeps_the_run_outcome_classification(
    monkeypatch: pytest.MonkeyPatch, timeout: bool
) -> None:
    """A pipe failure is a transfer error unless the deadline already won."""

    process = _FakeExecProcess(b"", b"", timeout=timeout)
    process.stdout = _FailingBytesIO()

    def fake_popen(*args: Any, **kwargs: Any) -> _FakeExecProcess:
        return process

    monkeypatch.setattr("macp.sandbox.docker.subprocess.Popen", fake_popen)
    executor = DockerExecutor("macp-sandbox:test", availability=USABLE)
    executor._create = lambda *args: None  # type: ignore[method-assign]
    executor._start = lambda *args: None  # type: ignore[method-assign]
    executor._remove = lambda name: True  # type: ignore[method-assign]

    result = executor.run(
        _request(limits=SandboxLimits(timeout_seconds=0.05))
    )

    assert result.ok is False
    assert result.error_code == (
        "SANDBOX_TIMEOUT" if timeout else "SANDBOX_TRANSFER_FAILED"
    )
    assert result.timed_out is timeout


# ---------------------------------------------------------------------------
# Timeout classification.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("step", ["create", "copy-in", "start", "run"])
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
    result = _executor(recorder).run(_request())

    assert "remove" in recorder.calls and result.cleanup_ok


def test_a_timed_out_create_cannot_confirm_cleanup_from_absence() -> None:
    recorder = _Recorder(
        timeout_on="create", remove_code=1,
        inspect=(1, f"Error: No such container: {CONTAINER_NAME}".encode("ascii")),
    )
    result = _executor(recorder)._run_named(_request(), name=CONTAINER_NAME)

    assert result.timed_out and not result.cleanup_ok
    assert recorder.calls == ["create", "remove"]


def test_timeout_force_removes_container_before_any_artifact_diagnostics() -> None:
    """A timeout stops the full container without reading its tmpfs."""

    recorder = _Recorder(timeout_on="run")
    executor = _executor(recorder)
    result = executor.run(_request(artifact_paths=("out.txt",)))

    assert result.error_code == "SANDBOX_TIMEOUT"
    assert result.timed_out is True
    assert "remove" in recorder.calls
    assert recorder.calls.index("run") < recorder.calls.index("remove")
    assert "probe" not in recorder.calls


def test_timeout_result_is_not_replaced_by_output_collector_failure() -> None:
    recorder = _Recorder(timeout_on="run")
    executor = _executor(recorder)

    result = executor.run(_request(artifact_paths=("out.txt",)))

    assert result.error_code == "SANDBOX_TIMEOUT"
    assert result.timed_out is True
    assert result.artifacts == {}


def test_collection_failure_after_normal_completion_is_not_a_timeout() -> None:
    recorder = _Recorder()
    executor = _executor(recorder)
    executor._export = lambda *args, **kwargs: (_ for _ in ()).throw(  # type: ignore[method-assign]
        _SandboxFailure("SANDBOX_TRANSFER_FAILED", "export broke")
    )

    result = executor.run(_request(artifact_paths=("out.txt",)))

    assert result.error_code == "SANDBOX_TRANSFER_FAILED"
    assert result.timed_out is False
    assert result.ok is False


# ---------------------------------------------------------------------------
# Teardown reconciliation.
# ---------------------------------------------------------------------------


def test_absent_container_is_a_clean_cleanup() -> None:
    recorder = _Recorder(
        remove_code=1, inspect=(1, f"Error: No such container: {CONTAINER_NAME}".encode("ascii"))
    )
    executor = _executor(recorder)

    result = executor._run_named(_request(), name=CONTAINER_NAME)

    assert result.cleanup_ok is True


@pytest.mark.parametrize("message", [b"Cannot connect to the daemon", b"No such file or directory"])
def test_unknown_container_state_is_not_a_clean_cleanup(message: bytes) -> None:
    recorder = _Recorder(remove_code=1, inspect=(1, message))
    executor = _executor(recorder)

    result = executor.run(_request())

    assert result.cleanup_ok is False


def test_cleanup_refuses_a_foreign_container_name() -> None:
    executor = DockerExecutor("macp-sandbox:test")

    assert executor._remove("some-other-container") is False


# ---------------------------------------------------------------------------
# Transfer failures versus empty output.
# ---------------------------------------------------------------------------


def test_artifact_transfer_failure_is_not_reported_as_success() -> None:
    recorder = _Recorder(
        capture_error=_SandboxFailure("SANDBOX_TRANSFER_FAILED", "copy broke")
    )
    executor = _executor(recorder)

    result = executor.run(_request(artifact_paths=("out.txt",)))

    assert result.ok is False
    assert result.error_code == "SANDBOX_TRANSFER_FAILED"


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
# Transfer channel: docker exec, because docker cp cannot see a tmpfs.
# ---------------------------------------------------------------------------


def test_staging_uses_exec_and_never_docker_cp() -> None:
    """``docker cp`` resolves a path against the rootfs and misses the tmpfs.

    On a real daemon the copy landed on the read-only root filesystem, and the
    export reported "no such file" for a file the job had just written on the
    tmpfs. Every transfer therefore goes through ``docker exec``, which shares
    the mount namespace where the tmpfs lives.
    """

    recorder = _Recorder()
    executor = _executor(recorder)

    executor.run(_request(files={"main.py": b"print(42)\n"}))

    assert recorder.stage_args, "the input was never staged"
    args = recorder.stage_args[0]
    assert args[0] == "exec"
    assert args[1] == "-i"
    assert "cp" not in args


def test_staging_creates_the_parent_directory_inside_the_container() -> None:
    recorder = _Recorder()
    executor = _executor(recorder)

    executor.run(_request(files={"src/pkg/main.py": b"x"}))

    args = recorder.stage_args[0]
    assert args[-2] == "/workspace/src/pkg"
    assert args[-1] == "/workspace/src/pkg/main.py"


def test_staging_sends_the_bytes_on_stdin() -> None:
    recorder = _Recorder()
    executor = _executor(recorder)

    executor.run(_request(files={"main.py": b"\x00binary\xff"}))

    assert recorder.stage_input == [b"\x00binary\xff"]


def test_a_file_name_is_a_parameter_and_not_shell_text() -> None:
    """A name must never be spliced into the shell script.

    ``;`` and ``$(...)`` survive path validation — they are legal POSIX names —
    so the only thing that keeps them inert is arriving as an argv element.
    """

    recorder = _Recorder()
    executor = _executor(recorder)

    executor.run(_request(files={"a; $(id).txt": b"x"}))

    args = recorder.stage_args[0]
    assert args[5] == _STAGE_SCRIPT
    assert "$(id)" not in args[5]
    assert args[-1] == "/workspace/a; $(id).txt"


def test_staging_validates_every_name_before_writing_anything() -> None:
    """A bad name in the last slot must not leave the first file behind."""

    recorder = _Recorder()
    executor = _executor(recorder)

    result = executor.run(_request(files={"ok.txt": b"x", "../escape.txt": b"y"}))

    assert result.ok is False
    assert result.error_code == "INVALID_PATH"
    assert "copy-in" not in recorder.calls


def test_staging_failure_is_reported_with_the_container_message() -> None:
    recorder = _Recorder(stage_error=b"mkdir: cannot create directory")
    executor = _executor(recorder)

    result = executor.run(_request(files={"main.py": b"x"}))

    assert result.ok is False
    assert result.error_code == "SANDBOX_COPY_FAILED"
    assert "cannot create directory" in result.stderr


# ---------------------------------------------------------------------------
# Bounded reader: an oversized artifact must never be materialised.
# ---------------------------------------------------------------------------


class _FakeProcess:
    """Minimal ``Popen`` stand-in: the reader only touches these members."""

    def __init__(
        self, payload: bytes, *, status: int = 0, stderr: bytes = b""
    ) -> None:
        self.stdout: Any = io.BytesIO(payload)
        self.stderr: Any = io.BytesIO(stderr)
        self.returncode = status
        self.killed = False

    def poll(self) -> int:
        return self.returncode

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode


def _read(
    monkeypatch: pytest.MonkeyPatch,
    payload: bytes,
    *,
    max_bytes: int,
    truncate: bool,
    status: int = 0,
    stderr: bytes = b"",
) -> bytes:
    process = _FakeProcess(payload, status=status, stderr=stderr)
    monkeypatch.setattr(
        "macp.sandbox.docker.subprocess.Popen", lambda *args, **kwargs: process
    )
    executor = DockerExecutor("macp-sandbox:test")
    return executor._read_file(
        "macp-0123456789ab",
        "/workspace/out.bin",
        10.0,
        max_bytes=max_bytes,
        truncate=truncate,
        what="export",
    )


def test_reader_stops_at_the_requested_limit_for_a_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _read(monkeypatch, b"x" * 100_000, max_bytes=16_064, truncate=True)

    assert len(data) == 16_064


def test_reader_accepts_a_file_exactly_at_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exactly the limit is not overflow, so it must not be rejected."""

    data = _read(monkeypatch, b"y" * 10, max_bytes=10, truncate=False)

    assert data == b"y" * 10


def test_reader_rejects_an_oversized_artifact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(_SandboxFailure) as excinfo:
        _read(monkeypatch, b"x" * 11, max_bytes=10, truncate=False)

    assert excinfo.value.code == "ARTIFACT_REJECTED"


def test_reader_reports_a_failed_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(_SandboxFailure) as excinfo:
        _read(
            monkeypatch,
            b"",
            max_bytes=1024,
            truncate=False,
            status=1,
            stderr=b"cat: no such file",
        )

    assert excinfo.value.code == "SANDBOX_TRANSFER_FAILED"
    assert "no such file" in excinfo.value.message


def test_partial_bytes_of_a_failed_copy_are_not_reported_as_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Half a file must not look like a successful export."""

    with pytest.raises(_SandboxFailure) as excinfo:
        _read(monkeypatch, b"half", max_bytes=1024, truncate=False, status=1)

    assert excinfo.value.code == "SANDBOX_TRANSFER_FAILED"


def test_a_bytes_failure_message_is_decoded_before_it_reaches_the_result() -> None:
    """A client's stderr is bytes; every result field is text."""

    failure = _SandboxFailure("SANDBOX_COPY_FAILED", b"mkdir: denied")

    assert failure.message == "mkdir: denied"


def test_an_empty_file_reads_as_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _read(monkeypatch, b"", max_bytes=1024, truncate=False) == b""


# ---------------------------------------------------------------------------
# Staging plan: the workspace accepts the names the file tools accept.
# ---------------------------------------------------------------------------


def test_staging_plan_accepts_ordinary_file_names() -> None:
    """The staging rule must match what the workspace can contain.

    A stricter, separate rule rejected a name with a space and made every
    snapshot fail, even when running an unrelated script.
    """

    plan = _staging_plan({"my notes.txt": b"hello", "src/main.py": b"x"})

    assert [path for path, _ in plan] == ["my notes.txt", "src/main.py"]
    assert plan[0][1] == b"hello"


def test_staging_plan_rejects_traversal() -> None:
    with pytest.raises(_SandboxFailure) as excinfo:
        _staging_plan({"../escape.txt": b"x"})

    assert excinfo.value.code == "INVALID_PATH"


def test_staging_plan_rejects_non_bytes_content() -> None:
    with pytest.raises(_SandboxFailure) as excinfo:
        _staging_plan({"main.py": "text"})  # type: ignore[dict-item]

    assert excinfo.value.code == "INVALID_INPUT"
