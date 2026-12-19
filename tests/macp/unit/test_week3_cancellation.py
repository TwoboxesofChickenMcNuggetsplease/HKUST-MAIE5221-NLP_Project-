"""Week-3 cancellation: the token contract, the broker, and the container.

Cancellation is cooperative, so the tests check three separate things:

* the token cannot be read into a false "keep going" (fail closed);
* the broker refuses before any effect, and downgrades a call that was
  cancelled while it ran without discarding its output;
* the executor actually kills the container and still removes it.
"""

from __future__ import annotations

import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from macp.sandbox.cancel import (
    CancelToken,
    NullToken,
    cancellation_scope,
    current_token,
    is_cancelled,
)
from macp.sandbox.docker import (
    DockerAvailability,
    DockerExecutor,
    SandboxRequest,
    _SandboxCancelled,
)
from macp.sandbox.policy import SandboxLimits
from macp.tools.broker import PublicationCandidate, ToolBroker, ToolErrorCode
from macp.tools.file_tools import register_file_tools
from macp.tools.registry import ToolDefinition, ToolRegistry
from macp.tools.result import ToolResult
from macp.tools.workspace import PrivateWorkspace

OPERATION_ID = "operation_" + "d" * 64
USABLE = DockerAvailability("test", "test", "1.0", True, "")

_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}


def _broker(handler: Any) -> ToolBroker:
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(name="echo.value", description="Echo.", parameters=_SCHEMA),
        handler,
    )
    return ToolBroker(registry)


# ---------------------------------------------------------------------------
# Token contract.
# ---------------------------------------------------------------------------


def test_null_token_is_never_cancelled() -> None:
    assert is_cancelled(None) is False
    assert is_cancelled(NullToken()) is False


def test_cancel_token_is_monotonic() -> None:
    token = CancelToken()

    assert token.is_cancelled() is False
    token.cancel()
    token.cancel()

    assert token.is_cancelled() is True


def test_unreadable_token_counts_as_cancelled() -> None:
    class Exploding:
        def is_cancelled(self) -> bool:
            raise RuntimeError("adapter offline")

    class Missing:
        pass

    class Unboolable:
        def is_cancelled(self) -> Any:
            return object()

    assert is_cancelled(Exploding()) is True
    assert is_cancelled(Missing()) is True
    assert is_cancelled(Unboolable()) is True


def test_scope_restores_the_previous_token() -> None:
    outer = CancelToken()
    inner = CancelToken()

    with cancellation_scope(outer):
        assert current_token() is outer
        with cancellation_scope(inner):
            assert current_token() is inner
        assert current_token() is outer

    assert isinstance(current_token(), NullToken)


# ---------------------------------------------------------------------------
# Broker.
# ---------------------------------------------------------------------------


def test_cancelled_before_dispatch_never_runs_the_handler() -> None:
    calls: list[str] = []

    def handler(**_: Any) -> str:
        calls.append("called")
        return "ok"

    token = CancelToken()
    token.cancel()

    result = _broker(handler).dispatch(
        OPERATION_ID, "echo.value", {}, {"allowed_tools": ("echo.value",)},
        cancellation=token,
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.CANCELLED
    assert calls == []


def test_broken_token_denies_execution() -> None:
    calls: list[str] = []

    class Exploding:
        def is_cancelled(self) -> bool:
            raise RuntimeError("adapter offline")

    def handler(**_: Any) -> str:
        calls.append("called")
        return "ok"

    result = _broker(handler).dispatch(
        OPERATION_ID, "echo.value", {}, {"allowed_tools": ("echo.value",)},
        cancellation=Exploding(),
    )

    assert result.error_code == ToolErrorCode.CANCELLED
    assert calls == []


def test_a_finished_call_is_not_relabelled_by_a_late_stop() -> None:
    """A stop that did not win before the effect must not rewrite the verdict.

    The handler completed; the token is set while its return value is still in
    flight. Reporting CANCELLED here would claim work did not happen when it
    did.
    """

    token = CancelToken()

    def handler(**_: Any) -> str:
        token.cancel()
        return "work that happened"

    result = _broker(handler).dispatch(
        OPERATION_ID, "echo.value", {}, {"allowed_tools": ("echo.value",)},
        cancellation=token,
    )

    assert result.ok is True
    assert result.error_code is None
    assert result.stdout == "work that happened"


def test_a_stop_before_publication_leaves_no_bytes_and_no_ids(tmp_path) -> None:
    """The winning stop is the one seen under the publication lock."""

    token = CancelToken()
    written: list[bytes] = []

    def handler(**_: Any) -> PublicationCandidate:
        # The handler produced a result, then the host asked it to stop.
        token.cancel()
        outcome = ToolResult(operation_id=OPERATION_ID, ok=True, exit_code=0)

        def commit() -> ToolResult:
            written.append(b"published")
            return outcome

        return PublicationCandidate(result=outcome, commit=commit)

    result = _broker(handler).dispatch(
        OPERATION_ID, "echo.value", {}, {"allowed_tools": ("echo.value",)},
        cancellation=token,
    )

    assert written == []
    assert result.ok is False
    assert result.error_code == ToolErrorCode.CANCELLED
    assert result.artifact_ids == ()


def test_a_stop_after_commit_does_not_undo_the_publication() -> None:
    """Both orderings must have exactly one outcome, and this is the other."""

    token = CancelToken()
    written: list[bytes] = []

    def handler(**_: Any) -> PublicationCandidate:
        outcome = ToolResult(operation_id=OPERATION_ID, ok=True, exit_code=0)

        def commit() -> ToolResult:
            written.append(b"published")
            token.cancel()
            return outcome

        return PublicationCandidate(result=outcome, commit=commit)

    result = _broker(handler).dispatch(
        OPERATION_ID, "echo.value", {}, {"allowed_tools": ("echo.value",)},
        cancellation=token,
    )

    assert written == [b"published"]
    assert result.ok is True
    assert result.error_code is None


def test_handler_can_read_the_current_token() -> None:
    seen: list[bool] = []
    token = CancelToken()

    def handler(**_: Any) -> str:
        active = current_token()
        seen.append(is_cancelled(active))
        return "ok"

    _broker(handler).dispatch(
        OPERATION_ID, "echo.value", {}, {"allowed_tools": ("echo.value",)},
        cancellation=token,
    )

    assert seen == [False]


def test_null_token_is_installed_when_none_is_supplied() -> None:
    seen: list[bool] = []

    def handler(**_: Any) -> str:
        seen.append(isinstance(current_token(), NullToken))
        return "ok"

    _broker(handler).dispatch(
        OPERATION_ID, "echo.value", {}, {"allowed_tools": ("echo.value",)}
    )

    assert seen == [True]


def test_a_late_but_finished_call_is_not_relabelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A call that completed keeps its outcome; lateness is not a rewrite.

    The deadline governs admission. Once the handler has run, turning a real
    result into DEADLINE_EXCEEDED would tell the caller that a side effect did
    not happen when it did — the same class of lie as relabelling a publication.
    """

    import macp.tools.broker as broker_module

    overran = {"value": False}

    def fake_deadline_ok(_value: Any) -> bool:
        return not overran["value"]

    monkeypatch.setattr(broker_module, "_deadline_ok", fake_deadline_ok)

    def handler(**_: Any) -> str:
        overran["value"] = True
        return "late work"

    result = _broker(handler).dispatch(
        OPERATION_ID,
        "echo.value",
        {},
        {"allowed_tools": ("echo.value",)},
        deadline_at=datetime.now(timezone.utc),  # noqa: UP017
    )

    assert result.ok is True
    assert result.error_code is None
    assert result.timed_out is False
    assert result.stdout == "late work"


# ---------------------------------------------------------------------------
# Executor: the job is a real child process, so "stopped" can be checked.
# ---------------------------------------------------------------------------


class _Docker:
    """Answers the lifecycle subcommands and records them."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(
        self,
        args: list[str],
        timeout: float,
        *,
        what: str,
        input_bytes: bytes | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        self.calls.append(what)
        return subprocess.CompletedProcess(args, 0, b"", b"")


def _executor(docker: _Docker, limits: SandboxLimits | None = None) -> DockerExecutor:
    executor = DockerExecutor("macp-sandbox:test", availability=USABLE, limits=limits)
    executor._docker = docker  # type: ignore[method-assign]
    return executor


@pytest.fixture()
def local_exec(monkeypatch: pytest.MonkeyPatch) -> list[subprocess.Popen[bytes]]:
    """Run ``docker exec NAME <argv>`` as a local process.

    Only the launch is replaced. Cancellation and timeout are therefore tested
    against a real child process: if the executor failed to stop it, the test
    would find it alive instead of trusting a flag.
    """

    spawned: list[subprocess.Popen[bytes]] = []
    # Capture the real class first: the patch below replaces the attribute on
    # the shared ``subprocess`` module, so an unqualified call would recurse.
    real_popen = subprocess.Popen

    def fake_popen(args: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        process = real_popen(args[3:], **kwargs)
        spawned.append(process)
        return process

    monkeypatch.setattr("macp.sandbox.docker.subprocess.Popen", fake_popen)
    return spawned


def _sleep_job(seconds: int = 30) -> tuple[str, ...]:
    return ("python", "-c", f"import time; time.sleep({seconds})")


def test_cancelled_before_create_touches_nothing() -> None:
    docker = _Docker()
    token = CancelToken()
    token.cancel()

    result = _executor(docker).run(
        SandboxRequest(command=_sleep_job()), cancellation=token
    )

    assert result.ok is False
    assert result.cancelled is True
    assert result.error_code == "SANDBOX_CANCELLED"
    assert docker.calls == []


def test_cancellation_during_create_removes_without_starting() -> None:
    docker = _Docker()
    executor = _executor(docker)
    token = CancelToken()
    create = executor._create

    def create_then_stop(name, limits):
        create(name, limits)
        token.cancel()

    executor._create = create_then_stop  # type: ignore[method-assign]
    result = executor.run(SandboxRequest(command=_sleep_job()), cancellation=token)

    assert result.cancelled and result.cleanup_ok
    assert docker.calls == ["create", "remove"]


def test_cancellation_stops_the_job_and_removes_the_container(
    local_exec: list[subprocess.Popen[bytes]],
) -> None:
    docker = _Docker()
    token = CancelToken()
    executor = _executor(docker)

    def cancel_soon() -> None:
        time.sleep(0.3)
        token.cancel()

    canceller = threading.Thread(target=cancel_soon, daemon=True)
    canceller.start()
    started = time.monotonic()

    result = executor.run(SandboxRequest(command=_sleep_job()), cancellation=token)
    elapsed = time.monotonic() - started
    canceller.join(2.0)

    assert result.cancelled is True
    assert result.error_code == "SANDBOX_CANCELLED"
    assert result.timed_out is False
    assert "remove" in docker.calls
    assert elapsed < 10.0
    # No execution process survives: the child was killed, not merely flagged.
    assert local_exec and local_exec[0].poll() is not None


def test_timeout_stops_the_job_and_removes_the_container(
    local_exec: list[subprocess.Popen[bytes]],
) -> None:
    docker = _Docker()
    executor = _executor(docker, SandboxLimits(timeout_seconds=0.4))

    result = executor.run(SandboxRequest(command=_sleep_job()))

    assert result.timed_out is True
    assert result.cancelled is False
    assert result.error_code == "SANDBOX_TIMEOUT"
    assert "remove" in docker.calls
    assert local_exec and local_exec[0].poll() is not None


def test_normal_exit_is_not_reported_as_stopped(
    local_exec: list[subprocess.Popen[bytes]],
) -> None:
    docker = _Docker()

    result = _executor(docker).run(
        SandboxRequest(command=("python", "-c", "print('done')"))
    )

    assert result.ok is True
    assert result.timed_out is False
    assert result.cancelled is False
    assert result.exit_code == 0
    assert "remove" in docker.calls


def test_request_limits_override_the_executor_envelope(
    local_exec: list[subprocess.Popen[bytes]],
) -> None:
    """A tighter per-request budget wins over the executor default."""

    docker = _Docker()
    executor = _executor(docker, SandboxLimits(timeout_seconds=30.0))

    result = executor.run(
        SandboxRequest(
            command=_sleep_job(), limits=SandboxLimits(timeout_seconds=0.4)
        )
    )

    assert result.timed_out is True
    assert "remove" in docker.calls


def test_request_without_limits_inherits_the_executor_envelope(
    local_exec: list[subprocess.Popen[bytes]],
) -> None:
    """Leaving ``limits`` unset must not silently restore library defaults."""

    docker = _Docker()
    executor = _executor(docker, SandboxLimits(timeout_seconds=0.4))

    result = executor.run(SandboxRequest(command=_sleep_job()))

    assert result.timed_out is True
    assert "remove" in docker.calls


def test_cancelled_output_prefix_is_kept(
    local_exec: list[subprocess.Popen[bytes]],
) -> None:
    """Stopping a job must not discard what it already printed."""

    docker = _Docker()
    token = CancelToken()
    executor = _executor(
        docker, SandboxLimits(timeout_seconds=30, max_output_chars=100)
    )
    script = "import sys, time; sys.stdout.write('a'*5000); sys.stdout.flush(); time.sleep(30)"

    def cancel_soon() -> None:
        time.sleep(0.4)
        token.cancel()

    canceller = threading.Thread(target=cancel_soon, daemon=True)
    canceller.start()
    result = executor.run(
        SandboxRequest(command=("python", "-c", script)), cancellation=token
    )
    canceller.join(2.0)

    assert result.cancelled is True
    assert result.stdout.startswith("a")
    assert len(result.stdout) <= 100


def test_a_refused_publication_returns_no_artifact_ids() -> None:
    """A stop that wins at publication must not leave references behind.

    Artifact ids are the handle a host uses to accept work; returning them for
    a call reported as cancelled would let a stopped result be accepted.
    """

    token = CancelToken()

    def handler(**_: Any) -> PublicationCandidate:
        token.cancel()
        outcome = ToolResult(
            operation_id=OPERATION_ID,
            ok=True,
            exit_code=0,
            artifact_ids=("artifact_" + "a" * 32,),
        )

        def commit() -> ToolResult:
            return outcome

        return PublicationCandidate(result=outcome, commit=commit)

    result = _broker(handler).dispatch(
        OPERATION_ID,
        "echo.value",
        {},
        {"allowed_tools": ("echo.value",)},
        cancellation=token,
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.CANCELLED
    assert result.artifact_ids == ()


def test_a_stop_during_the_quota_check_writes_nothing(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop during quota accounting must also prevent parent creation."""

    workspace = PrivateWorkspace(tmp_path, limits=SandboxLimits(workspace_mb=1))
    catalog = ToolRegistry()
    register_file_tools(catalog, workspace)
    broker = ToolBroker(catalog)
    token = CancelToken()

    original = workspace.reserve

    def reserve_then_cancel(relative: str, size: int) -> None:
        original(relative, size)
        token.cancel()

    monkeypatch.setattr(workspace, "reserve", reserve_then_cancel)

    result = broker.dispatch(
        OPERATION_ID,
        "file.write",
        {"path": "out/a.txt", "content": "x"},
        {"allowed_tools": ("file.write",), "writable_resources": ("out/a.txt",)},
        cancellation=token,
    )

    assert result.ok is False
    assert result.error_code == "CANCELLED"
    assert not (tmp_path / "out").exists()


def test_a_stop_after_quota_accounting_preserves_the_existing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = PrivateWorkspace(tmp_path)
    workspace.write_bytes("a.txt", b"original")
    catalog = ToolRegistry()
    register_file_tools(catalog, workspace)
    token = CancelToken()
    mkdir = Path.mkdir

    def prepare_parent(path, *args, **kwargs):
        mkdir(path, *args, **kwargs)
        if path == workspace.root:
            token.cancel()

    monkeypatch.setattr(Path, "mkdir", prepare_parent)
    result = ToolBroker(catalog).dispatch(
        OPERATION_ID,
        "file.write",
        {"path": "a.txt", "content": "replacement"},
        {"allowed_tools": ("file.write",), "writable_resources": ("a.txt",)},
        cancellation=token,
    )

    assert result.error_code == ToolErrorCode.CANCELLED
    assert workspace.read_bytes("a.txt") == b"original"


def test_a_stop_during_staging_starts_no_process(
    local_exec: list[subprocess.Popen[bytes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The client is spawned only after a final token check."""

    docker = _Docker()
    token = CancelToken()
    executor = _executor(docker)

    def stage_and_cancel(*args: Any, **kwargs: Any) -> None:
        token.cancel()

    monkeypatch.setattr(executor, "_stage", stage_and_cancel)

    result = executor.run(
        SandboxRequest(command=("python", "-c", "print(1)"), files={"a.py": b"x"}),
        cancellation=token,
    )

    assert result.cancelled is True
    assert local_exec == [], "the job was spawned after the stop"
    assert "remove" in docker.calls


@pytest.mark.parametrize("paths", [("a.txt",), ("a.txt", "b.txt")])
def test_export_discards_the_batch_when_a_stop_wins(
    paths: tuple[str, ...],
) -> None:
    """A partial export is not a result the caller asked to keep."""

    token = CancelToken()
    executor = DockerExecutor("macp-sandbox:test", availability=USABLE)

    executor._exists = lambda *args: True  # type: ignore[method-assign]

    def read_then_cancel(*args: Any, **kwargs: Any) -> bytes:
        token.cancel()
        return b"artifact"

    executor._read_file = read_then_cancel  # type: ignore[method-assign]

    with pytest.raises(_SandboxCancelled):
        executor._export(
            "macp-0123456789ab",
            paths,
            SandboxLimits(),
            datetime.now(timezone.utc) + timedelta(seconds=10),  # noqa: UP017
            token,
        )


def test_a_stop_between_staged_files_copies_no_more(
    local_exec: list[subprocess.Popen[bytes]],
) -> None:
    """The reviewer's window, one step later: the stop lands mid-staging.

    A job with two input files is being staged. The stop arrives after the
    first ``copy-in``, so the second must not be written and the job must never
    be spawned. The container still has to go: it exists, and it was started.
    """

    token = CancelToken()

    class CancellingDocker(_Docker):
        """Cancels the run as soon as the first input file has landed."""

        def __call__(self, args, timeout, *, what, input_bytes=None):
            completed = super().__call__(
                args, timeout, what=what, input_bytes=input_bytes
            )
            if what == "copy-in":
                token.cancel()
            return completed

    docker = CancellingDocker()
    executor = _executor(docker)

    result = executor.run(
        SandboxRequest(
            command=_sleep_job(30),
            files={"a.py": b"a", "b.py": b"b"},
        ),
        cancellation=token,
    )

    assert result.cancelled is True
    assert result.error_code == "SANDBOX_CANCELLED"
    assert docker.calls.count("copy-in") == 1, docker.calls
    assert local_exec == [], "the job was spawned after the stop"
    assert "remove" in docker.calls


def test_a_stop_during_export_removes_the_container(
    local_exec: list[subprocess.Popen[bytes]],
) -> None:
    """Discarding the batch is only half the promise.

    The export runs after the process exited, so no loop is polling any more.
    The stop is seen by ``_export`` itself; the run must then report cancelled,
    return no artifact, *and* leave no container behind.
    """

    token = CancelToken()
    docker = _Docker()
    executor = _executor(docker)
    executor._exists = lambda *args, **kwargs: True

    def read_then_cancel(relative, *args, **kwargs):
        token.cancel()
        return b"exported bytes"

    executor._read_file = read_then_cancel

    result = executor.run(
        SandboxRequest(
            command=("python", "-c", "print('done')"),
            artifact_paths=("out.txt", "report.txt"),
        ),
        cancellation=token,
    )

    assert result.ok is False
    assert result.cancelled is True
    assert result.error_code == "SANDBOX_CANCELLED"
    assert dict(result.artifacts) == {}
    assert "remove" in docker.calls


def test_the_execution_budget_is_measured_on_a_monotonic_clock(
    local_exec: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A wall-clock adjustment must not extend a running job's budget.

    The fake clock jumps a thousand seconds per reading while the wall clock
    does not move at all. If the loop measured the budget against ``datetime``,
    the job would keep waiting; with a monotonic budget it ends immediately.
    """

    docker = _Docker()
    executor = _executor(docker, SandboxLimits(timeout_seconds=30))
    ticks = {"now": 0.0}

    def jumping_clock() -> float:
        ticks["now"] += 1000.0
        return ticks["now"]

    monkeypatch.setattr("macp.sandbox.docker.time.monotonic", jumping_clock)

    result = executor.run(SandboxRequest(command=_sleep_job(30)))

    assert result.timed_out is True
    assert "remove" in docker.calls
    assert local_exec and local_exec[0].poll() is not None
