"""Pin C's Docker CLI environment inside a separate trusted host process.

Only the adapter runs on the host: candidate Python and pytest execute solely
inside C's container. No shell, global environment mutation, daemon startup,
pull, retry, or host-code fallback is provided. On helper failure, the parent
can reconcile only the container reserved for that specific run.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Annotated, BinaryIO
from uuid import uuid4

from pydantic import Field, model_validator

from macp.contracts.domain import ContractModel, NonNegativeInt, VersionId
from macp.runtime.fixture_vault import (
    CALCULATOR_PATH,
    MAX_FILE_BYTES,
    PUBLIC_TEST_PATH,
    PUBLIC_TEST_SHA256,
)
from macp.sandbox.cancel import is_cancelled
from macp.sandbox.docker import (
    _TEARDOWN_SECONDS,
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
_HELPER_GRACE_SECONDS = 4 * _TEARDOWN_SECONDS + 30
_HELPER_POLL_SECONDS = 0.05
_BOOTSTRAP = (
    "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
    "from macp.runtime.local_fixture_docker import _worker_main; "
    "raise SystemExit(_worker_main(Path(sys.argv[2])))"
)


class LocalFixtureDockerError(ValueError):
    """An invalid trusted configuration or a request outside the fixed exercise."""


@dataclass(frozen=True, slots=True)
class _StopFile:
    path: Path

    def is_cancelled(self) -> bool:
        return self.path.exists()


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
        if self.ok and (
            self.exit_code != 0 or self.timed_out or self.cancelled or self.error_code is not None
        ):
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


def _read_receipt(output: BinaryIO, nonce: str, started: float) -> SandboxRunResult:
    output.seek(0)
    raw = output.read(_MAX_RESPONSE + 1)
    if len(raw) > _MAX_RESPONSE:
        return _failure("LOCAL_FIXTURE_RESPONSE_LIMIT", started)
    try:
        envelope = json.loads(raw)
        if (
            not isinstance(envelope, dict)
            or set(envelope) != {"nonce", "result"}
            or envelope["nonce"] != nonce
        ):
            return _failure("LOCAL_FIXTURE_RESPONSE_INVALID", started)
        return _Outcome.model_validate(envelope["result"]).result()
    except ValueError:
        return _failure("LOCAL_FIXTURE_RESPONSE_INVALID", started)


def _reap_helper(process: subprocess.Popen[bytes], waiter: threading.Thread | None) -> bool:
    """Stop an unresponsive helper without blocking on its input pipe."""
    exited = False
    try:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=2)
        exited = True
    except (OSError, subprocess.SubprocessError):
        pass
    if waiter is not None and waiter.is_alive():
        waiter.join(_HELPER_POLL_SECONDS)
    if process.stdin is not None and (waiter is None or not waiter.is_alive()):
        try:
            process.stdin.close()
        except (OSError, ValueError):
            pass
    return exited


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

    def _reconcile_container(self, name: str) -> bool:
        """Remove the exact owned ID after losing the helper's cleanup receipt.

        Absence by name alone is not proof on this path: the daemon might
        still be processing a create sent before the helper failed.
        """
        environment = _child_environment(self.endpoint)

        def docker(*args: str) -> subprocess.CompletedProcess[bytes] | None:
            try:
                return subprocess.run(
                    [str(self.docker_bin), *args], env=environment, shell=False,
                    capture_output=True, timeout=_TEARDOWN_SECONDS, check=False,
                )
            except (OSError, subprocess.SubprocessError):
                return None

        inspected = docker(
            "inspect", "--type", "container", "--format",
            '{{.Id}} {{.Image}} {{.Name}} {{index .Config.Labels "macp.sandbox"}}', name,
        )
        if inspected is None or inspected.returncode != 0:
            return False
        fields = inspected.stdout.split()
        if (
            len(fields) != 4 or re.fullmatch(rb"[0-9a-f]{64}", fields[0]) is None
            or fields[1:] != [self.image.encode("ascii"), f"/{name}".encode("ascii"), b"1"]
        ):
            return False
        container_id = fields[0].decode("ascii")
        removed = docker("rm", "-f", container_id)
        if removed is not None and removed.returncode == 0:
            return True
        remaining = docker("inspect", "--type", "container", container_id)
        return (
            remaining is not None and remaining.returncode != 0
            and f"no such container: {container_id}".encode("ascii") in remaining.stderr.lower()
        )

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
        if is_cancelled(cancellation):
            return _failure("SANDBOX_CANCELLED", started, cleanup_ok=True, cancelled=True)
        nonce = uuid4().hex
        payload = json.dumps({
            "nonce": nonce, "image_id": self.image, "endpoint": self.endpoint,
            "docker_bin": str(self.docker_bin), "availability": asdict(self._availability),
            "limits": asdict(request.limits),
            "files": {name: base64.b64encode(content).decode("ascii") for name, content in request.files.items()},
        }, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        if len(payload) > _MAX_INPUT:
            return _failure("LOCAL_FIXTURE_INPUT_LIMIT", started, cleanup_ok=True)
        limits = request.limits
        assert limits is not None  # _request_copy materialises the limits.
        timeout = limits.timeout_seconds + _HELPER_GRACE_SECONDS
        process: subprocess.Popen[bytes] | None = None
        waiter: threading.Thread | None = None
        cancelled = reaped = False
        try:
            # The stop file is private to the two host processes. Its path is
            # neither mounted nor passed into Docker. No OS signal is required.
            with (
                tempfile.TemporaryDirectory(prefix="macp-fixture-control-") as directory,
                tempfile.TemporaryFile(mode="w+b") as output,
            ):
                stop = Path(directory).resolve() / "stop"
                child = process = subprocess.Popen(
                    [sys.executable, "-I", "-c", _BOOTSTRAP,
                     str(Path(__file__).resolve().parents[2]), str(stop)],
                    stdin=subprocess.PIPE, stdout=output, stderr=subprocess.DEVNULL,
                    env=_child_environment(self.endpoint), shell=False, close_fds=True,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
                state: dict[str, str] = {}

                def wait_for_helper() -> None:
                    try:
                        child.communicate(input=payload, timeout=timeout)
                        state["finished"] = "yes"
                    except subprocess.TimeoutExpired:
                        state["finished"] = "timeout"
                    except Exception:  # noqa: BLE001 - reported as failed below
                        state["finished"] = "error"

                deadline = time.monotonic() + timeout
                waiter = threading.Thread(target=wait_for_helper, daemon=True)
                try:
                    waiter.start()
                    while waiter.is_alive():
                        if not cancelled and is_cancelled(cancellation):
                            cancelled = True
                            stop.touch(exist_ok=False)
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        waiter.join(min(remaining, _HELPER_POLL_SECONDS))
                    if waiter.is_alive() or state.get("finished") == "timeout":
                        result = _failure("LOCAL_FIXTURE_HELPER_TIMEOUT", started, timed_out=True)
                    elif state.get("finished") != "yes" or child.returncode != 0:
                        result = _failure("LOCAL_FIXTURE_HELPER_FAILED", started)
                    else:
                        result = _read_receipt(output, nonce, started)
                finally:
                    reaped = _reap_helper(child, waiter)
        except Exception:  # noqa: BLE001 - do not expose helper diagnostics or infer cleanup.
            result = _failure("LOCAL_FIXTURE_HELPER_FAILED", started)

        if process is not None and not result.cleanup_ok:
            removed = self._reconcile_container(f"macp-{nonce}")
            result = replace(result, cleanup_ok=reaped and removed)
        if cancelled or result.cancelled or is_cancelled(cancellation):
            # A late normal receipt can confirm removal, but not turn an
            # observed stop into a successful check.
            return replace(
                result, ok=False, timed_out=False, cancelled=True,
                error_code="SANDBOX_CANCELLED" if result.cleanup_ok else "SANDBOX_CLEANUP_FAILED",
            )
        return result


def _worker_main(stop: Path) -> int:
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
        result = _outcome(
            executor._run_named(request, name=f"macp-{nonce}", cancellation=_StopFile(stop)),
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
