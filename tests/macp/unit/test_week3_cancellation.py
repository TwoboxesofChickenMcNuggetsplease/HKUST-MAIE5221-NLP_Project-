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
from datetime import datetime, timezone
from typing import Any

import pytest

from macp.sandbox.cancel import (
    CancelToken,
    NullToken,
    cancellation_scope,
    current_token,
    is_cancelled,
)
from macp.sandbox.docker import DockerAvailability, DockerExecutor, SandboxRequest
from macp.sandbox.policy import SandboxLimits
from macp.tools.broker import ToolBroker, ToolErrorCode
from macp.tools.registry import ToolDefinition, ToolRegistry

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


def test_cancellation_during_the_handler_keeps_the_output() -> None:
    token = CancelToken()

    def handler(**_: Any) -> str:
        token.cancel()
        return "partial work"

    result = _broker(handler).dispatch(
        OPERATION_ID, "echo.value", {}, {"allowed_tools": ("echo.value",)},
        cancellation=token,
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.CANCELLED
    assert result.stdout == "partial work"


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


def test_deadline_overrun_downgrades_a_finished_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A handler that finishes after its budget is a timeout, not a success.

    The clock is stubbed rather than slept through: the broker evaluates the
    deadline on entry, before the handler, and once afterwards, so the third
    evaluation returning ``False`` reproduces "the handler overran" without a
    timing-dependent test.
    """

    import macp.tools.broker as broker_module

    overran = {"value": False}

    def fake_deadline_ok(_value: Any) -> bool:
        # Admission checks pass; every check after the handler sees an expired
        # budget. Keying on the handler avoids depending on how many admission
        # checks the broker happens to perform.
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

    assert result.ok is False
    assert result.error_code == ToolErrorCode.DEADLINE_EXCEEDED
    assert result.timed_out is True
    # The evidence survives the downgrade: the call did run.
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


def test_cancellation_preserves_truncated_output_evidence() -> None:
    """The downgrade must not re-truncate an already bounded stream.

    ``validated_copy`` keeps the recorded original length for fields it does
    not replace, so the marker still reports 100000 characters rather than the
    marker-bearing length. This is the week-2 evidence rule applied to the
    week-3 verdict change.
    """

    token = CancelToken()

    def handler(**_: Any) -> str:
        token.cancel()
        return "x" * 100_000

    result = _broker(handler).dispatch(
        OPERATION_ID, "echo.value", {}, {"allowed_tools": ("echo.value",)},
        cancellation=token,
    )

    assert result.ok is False
    assert result.error_code == ToolErrorCode.CANCELLED
    assert "of 100000 characters" in (result.stdout or "")
