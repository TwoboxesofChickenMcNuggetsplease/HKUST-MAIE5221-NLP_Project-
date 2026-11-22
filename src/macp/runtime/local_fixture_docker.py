"""Pin C's Docker CLI environment inside a separate trusted host process.

Only the adapter runs on the host: candidate Python and pytest execute solely
inside C's container. No shell, global environment mutation, daemon startup,
pull, retry, or host-code fallback is provided. Losing the helper never proves
container termination: such outcomes explicitly retain cleanup_ok=False.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from pydantic import Field, model_validator

from macp.contracts.domain import ContractModel, NonNegativeInt, VersionId
from macp.runtime.fixture_vault import (
    CALCULATOR_PATH,
    MAX_FILE_BYTES,
    PUBLIC_TEST_PATH,
    PUBLIC_TEST_SHA256,
)
from macp.sandbox.cancel import CancelToken, is_cancelled
from macp.sandbox.docker import (
    DockerAvailability,
    DockerExecutor,
    SandboxRequest,
    SandboxRunResult,
)
from macp.sandbox.policy import SandboxLimits

_ARGV = ("python", "-m", "pytest", "-q", PUBLIC_TEST_PATH)
_MAX_INPUT = 1024 * 1024
_MAX_RESPONSE = 128 * 1024
# C may reconcile rm/inspect twice (four bounded 30-second CLI calls).
# Leave a small startup/reader allowance without ever waiting indefinitely.
_HELPER_GRACE_SECONDS = 150
_BOOTSTRAP = (
    "import sys; sys.path.insert(0, sys.argv[1]); "
    "from macp.runtime.local_fixture_docker import _worker_main; "
    "raise SystemExit(_worker_main())"
)


class LocalFixtureDockerError(ValueError):
    """An invalid trusted configuration or a request outside the fixed exercise."""


class _Outcome(ContractModel):
    ok: bool
    exit_code: int | None
    stdout: Annotated[str, Field(max_length=4000)]
    stderr: Annotated[str, Field(max_length=4000)]
    timed_out: bool
    duration_ms: NonNegativeInt
    error_code: VersionId | None
    cleanup_ok: bool
    cancelled: bool = False

    @model_validator(mode="after")
    def consistent(self) -> _Outcome:
        if self.ok and (self.exit_code != 0 or self.timed_out or self.error_code is not None):
            raise ValueError("Inconsistent captured outcome.")
        return self

    def result(self) -> SandboxRunResult:
        return SandboxRunResult(**self.model_dump())


def _failure(
    code: str,
    started: float,
    *,
    timed_out: bool = False,
    cleanup_ok: bool = False,
    cancelled: bool = False,
) -> SandboxRunResult:
    return SandboxRunResult(
        ok=False, exit_code=None, stdout="", stderr="", timed_out=timed_out,
        duration_ms=max(0, int((time.monotonic() - started) * 1000)),
        error_code=code, cleanup_ok=cleanup_ok, cancelled=cancelled,
    )


def _stop_helper(process: subprocess.Popen[bytes]) -> None:
    """Ask the helper to stop, preferring a signal it can clean up after.

    SIGTERM lets the helper cancel its own executor and report whether the
    container was removed; a hard kill leaves that unknown, which the caller
    then reports as an unconfirmed cleanup rather than a clean cancellation.
    """

    try:
        if (
            os.name != "nt"
            and hasattr(signal, "SIGTERM")
            and hasattr(process, "send_signal")
        ):
            process.send_signal(signal.SIGTERM)
        elif hasattr(process, "terminate"):
            process.terminate()
    except (OSError, ValueError):
        pass


def _cancelled_outcome(
    started: float,
    process: subprocess.Popen[bytes],
    output,
    nonce: str,
) -> SandboxRunResult:
    """Use the helper's own receipt when it stopped cleanly, else be honest."""

    if process.returncode == 0:
        output.seek(0)
        raw = output.read(_MAX_RESPONSE + 1)
        if 0 < len(raw) <= _MAX_RESPONSE:
            try:
                envelope = json.loads(raw)
                if (
                    isinstance(envelope, dict)
                    and set(envelope) == {"nonce", "result"}
                    and envelope["nonce"] == nonce
                ):
                    parsed = _Outcome.model_validate(envelope["result"])
                    if parsed.cancelled:
                        return parsed.result()
            except Exception:  # noqa: BLE001 - an unreadable receipt proves nothing
                raw = b""
    return replace(
        _failure("SANDBOX_CANCELLED", started, cleanup_ok=False), cancelled=True
    )


def _endpoint(value: str) -> str:
    if (
        not isinstance(value, str) or not 1 <= len(value) <= 512
        or any(ord(char) < 33 or ord(char) > 126 for char in value)
        or any(char in value for char in "?#%\\")
    ):
        raise LocalFixtureDockerError("local_fixture_endpoint_invalid")
    unix = value.startswith("unix:///") and not value.startswith("unix:////")
    pipe = re.fullmatch(r"npipe:////\./pipe/[A-Za-z0-9_.-]+", value, re.IGNORECASE) is not None
    if not (unix or pipe) or any(part in {".", ".."} for part in value.split("/")[3:] if not pipe):
        raise LocalFixtureDockerError("local_fixture_endpoint_invalid")
    return value


def _child_environment(endpoint: str) -> dict[str, str]:
    # Docker documents DOCKER_CONTEXT as overriding DOCKER_HOST. Removing all
    # Docker overrides also removes inherited TLS/certificate/API selections.
    environment = {key: value for key, value in os.environ.items() if not key.upper().startswith("DOCKER_")}
    environment["DOCKER_HOST"] = _endpoint(endpoint)
    return environment


def _request_copy(request: SandboxRequest) -> SandboxRequest:
    if type(request) is not SandboxRequest or request.command != _ARGV or request.artifact_paths != ():
        raise LocalFixtureDockerError("local_fixture_request_denied")
    if len(request.files) != 2 or set(request.files) != {CALCULATOR_PATH, PUBLIC_TEST_PATH}:
        raise LocalFixtureDockerError("local_fixture_files_denied")
    files = {name: request.files[name] for name in (CALCULATOR_PATH, PUBLIC_TEST_PATH)}
    if any(type(content) is not bytes or not 1 <= len(content) <= MAX_FILE_BYTES for content in files.values()):
        raise LocalFixtureDockerError("local_fixture_file_bound")
    if hashlib.sha256(files[PUBLIC_TEST_PATH]).hexdigest() != PUBLIC_TEST_SHA256:
        raise LocalFixtureDockerError("local_fixture_public_test_hash")
    limits = request.limits or SandboxLimits(workspace_mb=16)
    if type(limits) is not SandboxLimits or not (
        0 < limits.cpu_cores <= 1 and 0 < limits.timeout_seconds <= 30
        and 1 <= limits.memory_mb <= 512 and 1 <= limits.pids_limit <= 128
        and 1 <= limits.workspace_mb <= 16 and 1 <= limits.max_output_chars <= 4000
        and limits.read_only_root is True and limits.network_enabled is False
        and limits.no_new_privileges is True
        and limits.run_as_uid == 65534 and limits.run_as_gid == 65534
        and sum(map(len, files.values())) <= limits.workspace_mb * 1024 * 1024
    ):
        raise LocalFixtureDockerError("local_fixture_limits_denied")
    # Revalidate even dataclass instances altered via object.__setattr__.
    limits = SandboxLimits(**asdict(limits))
    return SandboxRequest(command=_ARGV, files=files, limits=limits)


def _outcome(result: SandboxRunResult, max_chars: int = 4000) -> _Outcome:
    if type(result) is not SandboxRunResult or result.artifacts or result.missing_artifacts:
        raise LocalFixtureDockerError("local_fixture_result_denied")

    def clip(value):
        if not isinstance(value, str):
            raise LocalFixtureDockerError("local_fixture_result_denied")
        if len(value) <= max_chars:
            return value
        marker = "[truncated]"
        return value[: max(0, max_chars - len(marker))] + marker[:max_chars]

    return _Outcome(
        ok=result.ok, exit_code=result.exit_code, stdout=clip(result.stdout), stderr=clip(result.stderr),
        timed_out=result.timed_out, duration_ms=result.duration_ms,
        error_code=result.error_code, cleanup_ok=result.cleanup_ok,
        cancelled=result.cancelled,
    )


@dataclass(frozen=True, init=False)
class LocalFixtureDocker:
    """Immutable endpoint/image/executable selected by the owner's preflight.

    ``availability`` is that preflight's observation, not a fresh engine probe.
    A fresh child process receives a fixed DOCKER_HOST for every run, so changing
    the parent's environment or Docker's default context cannot retarget C's CLI.
    """

    image: str
    endpoint: str
    docker_bin: Path
    _availability: DockerAvailability

    def __init__(self, image_id: str, endpoint: str, *, docker_bin: Path, availability: DockerAvailability) -> None:
        if not isinstance(image_id, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) is None:
            raise LocalFixtureDockerError("local_fixture_image_not_pinned")
        path = Path(docker_bin)
        if not path.is_absolute() or not path.is_file():
            raise LocalFixtureDockerError("local_fixture_cli_unavailable")
        path = path.resolve(strict=True)
        if type(availability) is not DockerAvailability or type(availability.usable) is not bool:
            raise LocalFixtureDockerError("local_fixture_availability_invalid")
        for value in (availability.client_version, availability.server_version, availability.api_version, availability.reason):
            if value is not None and (not isinstance(value, str) or len(value) > 512):
                raise LocalFixtureDockerError("local_fixture_availability_invalid")
        object.__setattr__(self, "image", image_id)
        object.__setattr__(self, "endpoint", _endpoint(endpoint))
        object.__setattr__(self, "docker_bin", path)
        object.__setattr__(self, "_availability", availability)

    def availability(self) -> DockerAvailability:
        return self._availability

    def run(
        self, request: SandboxRequest, *, cancellation: object = None
    ) -> SandboxRunResult:
        started = time.monotonic()
        try:
            request = _request_copy(request)
        except Exception:  # noqa: BLE001 - refuse before spawning any helper.
            return _failure("LOCAL_FIXTURE_REQUEST_DENIED", started, cleanup_ok=True)
        if not self._availability.usable:
            return _failure("SANDBOX_UNAVAILABLE", started, cleanup_ok=True)
        nonce = uuid4().hex
        payload = json.dumps({
            "nonce": nonce, "image_id": self.image, "endpoint": self.endpoint,
            "docker_bin": str(self.docker_bin), "availability": asdict(self._availability),
            "limits": asdict(request.limits),
            "files": {name: base64.b64encode(content).decode("ascii") for name, content in request.files.items()},
        }, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        if len(payload) > _MAX_INPUT:
            return _failure("LOCAL_FIXTURE_INPUT_LIMIT", started, cleanup_ok=True)
        process = None
        try:
            # Only trusted adapter code writes here; C captures container streams
            # separately. A fixed-length read avoids buffering a malformed reply.
            with tempfile.TemporaryFile(mode="w+b") as output:
                process = subprocess.Popen(
                    [sys.executable, "-I", "-c", _BOOTSTRAP, str(Path(__file__).resolve().parents[2])],
                    stdin=subprocess.PIPE, stdout=output, stderr=subprocess.DEVNULL,
                    env=_child_environment(self.endpoint), shell=False, close_fds=True,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
                # ``communicate`` sends the payload and waits; it runs in a
                # thread so this one can keep polling for a stop. A stop then
                # signals the helper, which cancels its own executor and
                # reports whether the container was removed.
                state: dict[str, str] = {}

                def wait_for_helper() -> None:
                    try:
                        process.communicate(
                            input=payload,
                            timeout=request.limits.timeout_seconds
                            + _HELPER_GRACE_SECONDS,
                        )
                        state["finished"] = "yes"
                    except subprocess.TimeoutExpired:
                        state["finished"] = "timeout"
                    except Exception:  # noqa: BLE001 - reported as failed below
                        state["finished"] = "error"

                waiter = threading.Thread(target=wait_for_helper, daemon=True)
                waiter.start()
                cancelled = False
                while waiter.is_alive():
                    if is_cancelled(cancellation):
                        cancelled = True
                        _stop_helper(process)
                        break
                    waiter.join(0.05)
                if cancelled:
                    # Give the helper time to write its receipt; if it cannot,
                    # the cleanup stays unconfirmed rather than assumed.
                    waiter.join(5)
                    return _cancelled_outcome(started, process, output, nonce)
                if state.get("finished") == "timeout":
                    _stop_helper(process)
                    return _failure(
                        "LOCAL_FIXTURE_HELPER_TIMEOUT", started, timed_out=True
                    )
                if state.get("finished") == "error":
                    return _failure("LOCAL_FIXTURE_HELPER_FAILED", started)
                if process.returncode != 0:
                    return _failure("LOCAL_FIXTURE_HELPER_FAILED", started)
                output.seek(0)
                raw = output.read(_MAX_RESPONSE + 1)
                if len(raw) > _MAX_RESPONSE:
                    return _failure("LOCAL_FIXTURE_RESPONSE_LIMIT", started)
                envelope = json.loads(raw)
                if set(envelope) != {"nonce", "result"} or envelope["nonce"] != nonce:
                    return _failure("LOCAL_FIXTURE_RESPONSE_INVALID", started)
                return _Outcome.model_validate(envelope["result"]).result()
        except Exception:  # noqa: BLE001 - do not expose helper diagnostics or infer cleanup.
            return _failure("LOCAL_FIXTURE_HELPER_FAILED", started)
        finally:
            if process is not None:
                try:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=2)
                except (OSError, subprocess.SubprocessError):
                    pass  # Killing this helper is not evidence of container cleanup.
                if process.stdin is not None:
                    try:
                        process.stdin.close()
                    except (OSError, ValueError):
                        pass  # A failed pipe close must not mask an unknown outcome.


def _worker_main() -> int:
    """Private fixed bootstrap; stdout is one bounded JSON receipt, not a CLI."""
    started, nonce = time.monotonic(), ""
    result = _failure("LOCAL_FIXTURE_HELPER_FAILED", started)
    try:
        raw = sys.stdin.buffer.read(_MAX_INPUT + 1)
        if len(raw) > _MAX_INPUT:
            raise LocalFixtureDockerError("helper_input_limit")
        payload = json.loads(raw)
        if set(payload) != {"nonce", "image_id", "endpoint", "docker_bin", "availability", "limits", "files"}:
            raise LocalFixtureDockerError("helper_input_shape")
        nonce = payload["nonce"]
        if not isinstance(nonce, str) or re.fullmatch(r"[0-9a-f]{32}", nonce) is None:
            raise LocalFixtureDockerError("helper_nonce")
        configured = LocalFixtureDocker(
            payload["image_id"], payload["endpoint"], docker_bin=Path(payload["docker_bin"]),
            availability=DockerAvailability(**payload["availability"]),
        )
        if os.environ.get("DOCKER_HOST") != configured.endpoint or any(
            key.upper().startswith("DOCKER_") and key != "DOCKER_HOST" for key in os.environ
        ):
            raise LocalFixtureDockerError("helper_endpoint_not_fixed")
        request = _request_copy(SandboxRequest(
            command=_ARGV,
            files={name: base64.b64decode(content, validate=True) for name, content in payload["files"].items()},
            limits=SandboxLimits(**payload["limits"]),
        ))
        # This is the only execution call: C performs all staging, pytest,
        # stdout/status capture and removal in the required container boundary.
        executor = DockerExecutor(
            configured.image, docker_bin=str(configured.docker_bin), availability=configured.availability(),
        )
        # A stop reaches this process as SIGTERM (see ``_stop_helper``). The
        # handler only sets a flag; the executor polls it and removes the
        # container, so the receipt can still report confirmed teardown.
        token = CancelToken()
        if os.name != "nt" and hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, lambda *_: token.cancel())
        result = _outcome(
            executor.run(request, cancellation=token),
            request.limits.max_output_chars,
        ).result()
    except Exception:  # noqa: BLE001 - an ambiguous helper outcome never confirms teardown.
        result = _failure("LOCAL_FIXTURE_HELPER_FAILED", started)
    reply = json.dumps({"nonce": nonce, "result": _outcome(result).model_dump(mode="json")}, separators=(",", ":")).encode("ascii")
    if len(reply) > _MAX_RESPONSE:
        return 1
    sys.stdout.buffer.write(reply)
    sys.stdout.buffer.flush()
    return 0
