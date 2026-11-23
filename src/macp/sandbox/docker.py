"""Isolated Docker execution for MACP tool handlers.

This module is the only place that starts a container. It is deliberately
narrow: a fixed image, a fixed flag set derived from
:class:`~macp.sandbox.policy.SandboxLimits`, and a command vector supplied by a
trusted adapter — never a shell string, never a host bind mount, never the
Docker socket.

Lifecycle for one job:

1. probe the daemon; if it is unusable, refuse (never fall back to the host);
2. ``docker create`` a named, unprivileged idle container with a read-only root
   and tmpfs mounts for the workspace and user scratch space;
3. ``docker start`` and stream the input tree into ``/workspace`` through
   ``docker exec`` (stdin);
4. run the command as a foreground ``docker exec`` while bounded host readers
   drain stdout and stderr; the daemon's exec status is authoritative;
5. on timeout, force-remove the container immediately before diagnostics;
6. on normal completion, the host has already captured bounded streams; read
   declared artifacts while the idle container keeps the tmpfs mounted, then
   remove and reconcile by name.

Why files move through ``docker exec`` and never ``docker cp``: ``docker cp``
resolves a container path against the container's root filesystem on the daemon
side, so a ``tmpfs`` mount is invisible to it. Copying out of ``/workspace``
then fails with "no such file" even though the job can see the file, and copying
in silently lands on the read-only root filesystem and dies on an ``lsetxattr``.
``docker exec`` runs inside the container's mount namespace, so both directions
observe exactly the tmpfs the job observes.

The same reasoning applies in reverse at the end: reading ``/workspace`` after
the container exits returns nothing, so artifact export happens before
teardown. The workload never writes a status control file; its foreground exec
status comes directly from Docker. On timeout, the container is removed before
final stream capture, while bounded output already drained from the host pipes
is retained.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any

from macp.sandbox.cancel import is_cancelled
from macp.sandbox.policy import (
    SandboxLimits,
    SandboxSecurityError,
    validate_relative_path,
)

__all__ = [
    "DockerAvailability",
    "DockerExecutor",
    "SandboxRequest",
    "SandboxRunResult",
    "probe_docker",
]

#: Container names are generated here, never supplied by a model. The pattern
#: is also used to validate before any ``docker`` call.
_CONTAINER_NAME = re.compile(r"macp-[0-9a-f]{32}")

#: An image reference is appended to ``docker create`` as one argv element. A
#: value starting with ``-`` would be parsed as a flag instead of an image, so
#: the shape is validated here rather than trusted from configuration.
_IMAGE_REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@+-]{0,254}")

#: Staging runs *inside* the container: only ``docker exec`` shares the mount
#: namespace where the workspace tmpfs exists. The destination arrives as a
#: positional parameter, so a file name is never interpolated into the script.
#: ``umask 077`` reproduces the 0600/0700 modes the tar archive used to carry.
_STAGE_SCRIPT = 'umask 077; mkdir -p -- "$1" && cat > "$2"'

#: Budget for reading artifacts after the job has finished. Stream capture
#: runs concurrently with foreground execution under bounded host buffers.
_POST_RUN_SECONDS = 15.0

#: How often the run loop asks the cancellation token whether to stop. Short
#: enough to be responsive, long enough that a 30-second job is not a busy loop.
_CANCEL_POLL_SECONDS = 0.1

#: How much of one exported file is read per ``read`` call. Bounds the memory a
#: single loop iteration can allocate for an artifact that turns out to be huge.
_READ_CHUNK = 64 * 1024

#: How long a single ``docker`` invocation may take while tearing down.
_TEARDOWN_SECONDS = 30.0

_MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
_MAX_ARTIFACT_COUNT = 32

#: Largest stderr text kept from a failed ``docker`` call.
_MAX_DIAGNOSTIC_BYTES = 4096


@dataclass(frozen=True, slots=True)
class DockerAvailability:
    """Result of probing the Docker client and daemon.

    ``usable`` is true only when a client and a server both answered. A client
    without a daemon is the dangerous case: it looks installed but cannot run
    anything, so callers must refuse rather than execute on the host.
    """

    client_version: str | None
    server_version: str | None
    api_version: str | None
    usable: bool
    reason: str = ""


@dataclass(frozen=True, slots=True)
class SandboxRequest:
    """One isolated job.

    Attributes:
        command: Argv executed inside the container. The first element must be
            an interpreter present in the image; no shell is involved.
        files: Workspace-relative path to file content. Paths are validated
            before the tar stream is built.
        limits: Resource envelope for this job, also used to derive the Docker
            flags. ``None`` inherits the executor's configured envelope.
        artifact_paths: Workspace-relative files to export before teardown.
            Each is re-validated and size-checked on export.
    """

    command: tuple[str, ...]
    files: Mapping[str, bytes] = field(default_factory=dict)
    limits: SandboxLimits | None = None
    artifact_paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SandboxRunResult:
    """Outcome of one container run.

    ``error_code`` is ``None`` only when the container ran to completion.
    ``stdout`` and ``stderr`` are decoded with replacement and already bounded.

    ``timed_out`` is set for every timeout, including one that happens during
    ``create``, ``copy``, or ``start``: a timeout is evidence, not an internal
    detail, and losing it would make a hung daemon look like a crash.
    """

    ok: bool
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    duration_ms: int
    artifacts: Mapping[str, bytes] = field(default_factory=dict)
    error_code: str | None = None
    cleanup_ok: bool = True
    missing_artifacts: tuple[str, ...] = ()
    cancelled: bool = False


class _SandboxFailure(Exception):
    """Internal: a typed failure the executor converts to a result.

    ``message`` is always text. A client's raw stderr is bytes, and letting it
    through produced a result whose ``stderr`` field was bytes — valid for a
    reader, fatal for anything that serialises the result.
    """

    def __init__(self, code: str, message: str) -> None:
        if isinstance(message, bytes):  # defensive: callers pass decoded text
            message = message.decode("utf-8", errors="replace")
        self.code = code
        self.message = message
        super().__init__(message)


class _SandboxCancelled(_SandboxFailure):
    """Internal: the caller cancelled the job before it finished."""

    def __init__(self, message: str = "The job was cancelled.") -> None:
        super().__init__("SANDBOX_CANCELLED", message)


class _SandboxTimeout(_SandboxFailure):
    """Internal: any step exceeded the job deadline."""

    def __init__(self, message: str = "The job deadline was exceeded.") -> None:
        super().__init__("SANDBOX_TIMEOUT", message)


@dataclass(frozen=True, slots=True)
class _ExecResult:
    """Bounded output and trusted status from one foreground Docker exec."""

    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool = False
    cancelled: bool = False
    cleanup_ok: bool | None = None


def _client_version(docker_bin: str, timeout: float) -> str | None:
    """Return the CLI version even when the daemon is unreachable.

    ``docker --version`` is a client-only call, so it is the only reliable way
    to distinguish "client missing" from "daemon down" in the acceptance
    record.
    """

    try:
        completed = subprocess.run(
            [docker_bin, "--version"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if completed.returncode != 0:
        return None
    match = re.search(r"version\s+([0-9][^\s,]*)", completed.stdout or "")
    return match.group(1) if match else None


def probe_docker(
    *, docker_bin: str = "docker", timeout_seconds: float = 5.0
) -> DockerAvailability:
    """Probe the client and daemon without starting a container.

    Returns an unusable record for a missing client, a hung daemon, a non-zero
    exit, or unparseable output. The client version is reported even when the
    daemon is down, so a review can tell the two failures apart. Never raises:
    the caller turns this into a refusal.
    """

    client_version = _client_version(docker_bin, timeout_seconds)
    if client_version is None:
        return DockerAvailability(None, None, None, False, "docker client not found")

    try:
        completed = subprocess.run(
            [docker_bin, "version", "--format", "{{json .}}"],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return DockerAvailability(
            client_version, None, None, False, "docker version timed out"
        )
    except OSError as exc:
        return DockerAvailability(
            client_version, None, None, False, f"docker unavailable: {exc}"
        )

    if completed.returncode != 0:
        reason = (completed.stderr or "").strip()[:300] or "docker daemon unavailable"
        return DockerAvailability(client_version, None, None, False, reason)

    try:
        payload = json.loads(completed.stdout)
    except (json.JSONDecodeError, TypeError):
        return DockerAvailability(
            client_version, None, None, False, "unparseable docker version"
        )

    client = payload.get("Client") or {}
    server = payload.get("Server") or {}
    reported_client = client.get("Version") or client_version
    server_version = server.get("Version")
    api_version = client.get("ApiVersion") or server.get("ApiVersion")
    if not server_version:
        return DockerAvailability(
            reported_client, None, api_version, False, "incomplete version"
        )
    return DockerAvailability(reported_client, server_version, api_version, True, "")


def _validate_relative(path: str) -> str:
    """Return a safe workspace-relative path or raise ``_SandboxFailure``.

    The rule is the one the file tools already apply
    (:func:`~macp.sandbox.policy.validate_relative_path`). A separate, stricter
    rule here rejected files the workspace itself had accepted — a plain file
    with a space in its name was enough to make every snapshot fail.
    """

    try:
        validate_relative_path(path)
    except SandboxSecurityError as exc:
        raise _SandboxFailure(
            "INVALID_PATH", f"Unsafe workspace path: {path!r}"
        ) from exc
    return path


def _diagnostic(stderr: bytes | None, fallback: str) -> str:
    """Turn a client's raw stderr into a bounded, printable reason.

    ``CompletedProcess.stderr`` is bytes while every result field is text, so
    the decode happens once, here, instead of at each call site. Without it a
    failure message reached the caller as bytes and could not be serialised.
    """

    if stderr:
        text = stderr.decode("utf-8", errors="replace").strip()
        if text:
            return text[:500]
    return fallback


def _staging_plan(files: Mapping[str, bytes]) -> list[tuple[str, bytes]]:
    """Validate the whole input tree before any of it is written.

    Validating inside the copy loop would leave a partial workspace behind when
    the last of five names is unsafe. The plan is built first so that either the
    entire input is acceptable or nothing is staged — the same all-or-nothing
    property the single-archive copy had.
    """

    plan: list[tuple[str, bytes]] = []
    for relative in files:
        safe = _validate_relative(relative)
        content = files[relative]
        if not isinstance(content, (bytes, bytearray)):
            raise _SandboxFailure(
                "INVALID_INPUT", f"Content for {safe!r} is not bytes."
            )
        plan.append((safe, bytes(content)))
    return plan


class DockerExecutor:
    """Runs one isolated job per call and always tears the container down.

    Args:
        image: Digest-pinned image reference. It is supplied by the runtime
            configuration, never by a model or tool argument.
        docker_bin: Docker client path.
        limits: Default resource envelope; a request may narrow it.
        availability: Injected probe result, mainly for tests.
    """

    def __init__(
        self,
        image: str,
        *,
        docker_bin: str = "docker",
        limits: SandboxLimits | None = None,
        availability: DockerAvailability | None = None,
    ) -> None:
        if not isinstance(image, str) or not image.strip():
            raise ValueError("A sandbox image reference is required.")
        if _IMAGE_REFERENCE.fullmatch(image) is None:
            raise ValueError("The sandbox image reference is not a valid name.")
        self._image = image
        self._docker_bin = docker_bin
        self._limits = limits or SandboxLimits()
        self._availability = availability

    @property
    def image(self) -> str:
        """The configured image reference."""

        return self._image

    def availability(self, *, refresh: bool = False) -> DockerAvailability:
        """Return the cached probe, refreshing on request."""

        if self._availability is None or refresh:
            self._availability = probe_docker(docker_bin=self._docker_bin)
        return self._availability

    def run(
        self,
        request: SandboxRequest,
        *,
        cancellation: Any = None,
    ) -> SandboxRunResult:
        """Execute one job, or refuse when the sandbox is unusable.

        Args:
            request: The argv, input files, limits, and declared artifacts.
            cancellation: Optional token polled while the container runs. A
                cancelled job is killed, its partial output is still collected,
                and the result carries ``cancelled=True``. Teardown must be
                confirmed by ``cleanup_ok`` before admitting replacement work.
        """
        return self._run_named(
            request, name=f"macp-{uuid.uuid4().hex}", cancellation=cancellation
        )

    def _run_named(
        self, request: SandboxRequest, *, name: str, cancellation: Any = None
    ) -> SandboxRunResult:
        """Run with an identity reserved by a trusted supervising host."""
        if _CONTAINER_NAME.fullmatch(name) is None:
            raise ValueError("Invalid reserved sandbox container name.")
        started = time.perf_counter()
        availability = self.availability()
        if not availability.usable:
            return SandboxRunResult(
                ok=False,
                exit_code=None,
                stdout="",
                stderr="",
                timed_out=False,
                duration_ms=self._elapsed_ms(started),
                error_code="SANDBOX_UNAVAILABLE",
            )

        # Stop before creating anything: a cancelled request must not leave a
        # container, a staged input, or an artifact behind.
        if is_cancelled(cancellation):
            return SandboxRunResult(
                ok=False,
                exit_code=None,
                stdout="",
                stderr="",
                timed_out=False,
                duration_ms=self._elapsed_ms(started),
                error_code="SANDBOX_CANCELLED",
                cancelled=True,
            )

        limits = request.limits if request.limits is not None else self._limits
        deadline = datetime.now(timezone.utc) + timedelta(  # noqa: UP017
            seconds=limits.timeout_seconds
        )
        artifacts: dict[str, bytes] = {}
        missing: tuple[str, ...] = ()
        result: SandboxRunResult | None = None
        create_attempted = create_timed_out = False
        cleaned = True
        cleanup_completed = False

        try:
            if not request.command:
                raise _SandboxFailure("INVALID_COMMAND", "Empty command vector.")
            for content in request.files.values():
                if not isinstance(content, (bytes, bytearray)):
                    raise _SandboxFailure(
                        "INVALID_INPUT", "Input file content must be bytes."
                    )
            total_input = sum(len(content) for content in request.files.values())
            if total_input > limits.workspace_mb * 1024 * 1024:
                raise _SandboxFailure(
                    "INVALID_INPUT", "Input files exceed the workspace quota."
                )

            create_attempted = True
            try:
                self._create(name, limits)
            except _SandboxTimeout:
                create_timed_out = True
                raise
            if is_cancelled(cancellation):
                raise _SandboxCancelled()
            # The tmpfs mounts only exist while the container runs, so staging
            # must happen after start. The idle process keeps the mounts alive.
            self._start(name, limits, deadline)
            if is_cancelled(cancellation):
                raise _SandboxCancelled()
            if request.files:
                self._stage(name, request, limits, deadline, cancellation)
            execution = self._execute(name, request, limits, deadline, cancellation)
            stdout = execution.stdout
            stderr = execution.stderr
            error_code: str | None = None
            timed_out = execution.timed_out
            cancelled = execution.cancelled
            exit_code = execution.exit_code
            if cancelled:
                error_code = "SANDBOX_CANCELLED"
                cleaned = execution.cleanup_ok is True
                cleanup_completed = True
            elif timed_out:
                error_code = "SANDBOX_TIMEOUT"
                cleaned = execution.cleanup_ok is True
                cleanup_completed = True
            elif exit_code == 0:
                post_deadline = datetime.now(timezone.utc) + timedelta(  # noqa: UP017
                    seconds=_POST_RUN_SECONDS
                )
                if is_cancelled(cancellation):
                    # A stop that arrives after the process exited still wins:
                    # the host asked for no result, so none is collected.
                    cancelled = True
                    error_code = "SANDBOX_CANCELLED"
                else:
                    try:
                        artifacts, missing = self._export(
                            name,
                            request.artifact_paths,
                            limits,
                            post_deadline,
                            cancellation,
                        )
                    except _SandboxCancelled:
                        # Winners discard the whole batch: a partial export is
                        # not a result the caller asked to keep.
                        cancelled = True
                        error_code = "SANDBOX_CANCELLED"
                        artifacts, missing = {}, ()
                    except _SandboxFailure as exc:
                        error_code = exc.code
                        stderr = stderr or exc.message
                        timed_out = isinstance(exc, _SandboxTimeout)
                    except Exception:  # noqa: BLE001 - output failures stay in-band
                        error_code = "SANDBOX_TRANSFER_FAILED"
                        stderr = stderr or "The output collector failed."
            if timed_out or error_code is not None or exit_code != 0:
                artifacts = {}
                missing = ()

            result = SandboxRunResult(
                ok=(
                    not timed_out
                    and not cancelled
                    and error_code is None
                    and exit_code == 0
                ),
                exit_code=None if timed_out else exit_code,
                stdout=stdout,
                stderr=stderr,
                timed_out=timed_out,
                duration_ms=self._elapsed_ms(started),
                artifacts=artifacts,
                error_code=error_code,
                missing_artifacts=missing,
                cancelled=cancelled,
            )
        except _SandboxFailure as exc:
            result = SandboxRunResult(
                ok=False,
                exit_code=None,
                stdout="",
                stderr=exc.message,
                timed_out=isinstance(exc, _SandboxTimeout),
                duration_ms=self._elapsed_ms(started),
                error_code=exc.code,
                cancelled=isinstance(exc, _SandboxCancelled),
            )
        except Exception:  # noqa: BLE001 - executor must not escape
            result = SandboxRunResult(
                ok=False,
                exit_code=None,
                stdout="",
                stderr="",
                timed_out=False,
                duration_ms=self._elapsed_ms(started),
                error_code="SANDBOX_ERROR",
            )
        finally:
            # A create that timed out may still have produced a container, so
            # reconcile teardown by the generated name after every attempt.
            if create_timed_out:
                cleaned = self._remove(name, absence_confirms=False)
            elif create_attempted and (not cleanup_completed or not cleaned):
                cleaned = self._remove(name)

        if result is None:  # defensive; every branch above assigns
            result = SandboxRunResult(
                ok=False,
                exit_code=None,
                stdout="",
                stderr="",
                timed_out=False,
                duration_ms=self._elapsed_ms(started),
                error_code="SANDBOX_ERROR",
            )
        if not cleaned:
            result = replace(result, cleanup_ok=False)
        return result

    # -- lifecycle ---------------------------------------------------------

    def _create(self, name: str, limits: SandboxLimits) -> None:
        args = ["create", "--name", name]
        args.extend(self._resource_flags(limits))
        args.append(self._image)
        # Keep the tmpfs mounts alive between staging and foreground execution.
        args.extend(["sleep", "infinity"])
        completed = self._docker(args, limits.timeout_seconds, what="create")
        if completed.returncode != 0:
            raise _SandboxFailure(
                "SANDBOX_CREATE_FAILED",
                _diagnostic(completed.stderr, "docker create failed"),
            )

    def _resource_flags(self, limits: SandboxLimits) -> list[str]:
        """Build the fixed isolation flag set.

        The caller cannot add flags. Every value comes from ``limits`` or the
        constants below, so a tool argument cannot request ``--privileged``, a
        host mount, or a network namespace.

        ``compress=false`` is required: the ``local`` log driver compresses by
        default, and Docker refuses to start a container when compression is
        enabled together with ``max-file=1``.
        """

        flags = [
            "--read-only",
            "--init",
            "--label=macp.sandbox=1",
            f"--cpus={limits.cpu_cores}",
            f"--memory={limits.memory_mb}m",
            f"--memory-swap={limits.memory_mb}m",
            f"--pids-limit={limits.pids_limit}",
            "--cap-drop=ALL",
            f"--user={limits.run_as_uid}:{limits.run_as_gid}",
            "--workdir=/workspace",
            "--log-driver=local",
            "--log-opt=max-size=1m",
            "--log-opt=max-file=1",
            "--log-opt=compress=false",
        ]
        if not limits.network_enabled:
            flags.append("--network=none")
        if limits.no_new_privileges:
            flags.append("--security-opt=no-new-privileges")
        flags.append(
            "--tmpfs=/workspace:rw,size="
            f"{limits.workspace_mb}m,mode=0700,"
            f"uid={limits.run_as_uid},gid={limits.run_as_gid},"
            "nosuid,nodev,noexec"
        )
        flags.append("--tmpfs=/tmp:rw,size=16m,mode=1777,nosuid,nodev,noexec")
        return flags

    def _start(self, name: str, limits: SandboxLimits, deadline: datetime) -> None:
        completed = self._docker(
            ["start", name], self._remaining(deadline, limits), what="start"
        )
        if completed.returncode != 0:
            raise _SandboxFailure(
                "SANDBOX_START_FAILED",
                _diagnostic(completed.stderr, "docker start failed"),
            )

    def _stage(
        self,
        name: str,
        request: SandboxRequest,
        limits: SandboxLimits,
        deadline: datetime,
        cancellation: Any = None,
    ) -> None:
        """Write the input tree into the mounted workspace.

        One ``docker exec`` per file: the container's own ``sh`` creates the
        parent directory and reads the content from stdin. The path is passed as
        a positional parameter, never spliced into the script, so a file name
        cannot add a shell command.
        """

        for safe, content in _staging_plan(request.files):
            # One cancellation point per file: a stop during a large copy must
            # not be followed by another exec.
            if is_cancelled(cancellation):
                raise _SandboxCancelled()
            directory = safe.rpartition("/")[0]
            parent = f"/workspace/{directory}" if directory else "/workspace"
            completed = self._docker(
                [
                    "exec",
                    "-i",
                    name,
                    "sh",
                    "-c",
                    _STAGE_SCRIPT,
                    "sh",
                    parent,
                    f"/workspace/{safe}",
                ],
                self._remaining(deadline, limits),
                what="copy-in",
                input_bytes=content,
            )
            if completed.returncode != 0:
                raise _SandboxFailure(
                    "SANDBOX_COPY_FAILED",
                    _diagnostic(completed.stderr, "staging the input failed"),
                )

    def _execute(
        self,
        name: str,
        request: SandboxRequest,
        limits: SandboxLimits,
        deadline: datetime,
        cancellation: Any = None,
    ) -> _ExecResult:
        """Run a foreground exec while keeping both output pipes drained.

        The readers retain at most the same per-stream cap used by the former
        tmpfs collector, but continue draining after that cap so a chatty job
        cannot block on a full host pipe. On timeout or cancellation, daemon
        removal happens before waiting for the Docker CLI or joining either
        reader: removing the container is what stops the job's process tree,
        and killing only the client would leave it running.
        """

        timeout = self._remaining(deadline, limits)
        if timeout <= 0:
            raise _SandboxTimeout("The job deadline passed before the run step.")
        # Last point before a process exists: a cancel that arrives during
        # staging must not start the job at all.
        if is_cancelled(cancellation):
            raise _SandboxCancelled()
        # The run may not outlive its own envelope, even when the caller passed
        # a more generous absolute deadline. The local budget is then measured
        # on a monotonic clock: a wall-clock correction (NTP, a manual change)
        # must not lengthen a job's remaining time. The absolute deadline still
        # governs admission above, where a host deadline is the right input.
        budget_deadline = time.monotonic() + timeout
        try:
            process = subprocess.Popen(
                [self._docker_bin, "exec", name, *request.command],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            raise _SandboxFailure(
                "SANDBOX_EXEC_FAILED", "The sandbox command could not be started."
            ) from exc

        stdout_pipe = process.stdout
        stderr_pipe = process.stderr
        if stdout_pipe is None or stderr_pipe is None:  # pragma: no cover
            process.kill()
            process.wait()
            raise _SandboxFailure(
                "SANDBOX_EXEC_FAILED", "The sandbox output pipes are unavailable."
            )

        byte_cap = min(limits.max_output_chars * 4 + 64, _MAX_ARTIFACT_BYTES)
        stdout_bytes = bytearray()
        stderr_bytes = bytearray()
        read_errors: list[bool] = []
        readers = (
            threading.Thread(
                target=self._drain_output,
                args=(stdout_pipe, stdout_bytes, byte_cap, read_errors),
                daemon=True,
            ),
            threading.Thread(
                target=self._drain_output,
                args=(stderr_pipe, stderr_bytes, byte_cap, read_errors),
                daemon=True,
            ),
        )
        for reader in readers:
            reader.start()

        timed_out = False
        cancelled = False
        cleanup_ok: bool | None = None
        exit_code: int | None = None
        try:
            # Poll rather than block for the whole job: a cancel must be
            # observed within roughly one poll interval, and the deadline has
            # to be re-evaluated the same way.
            while True:
                if is_cancelled(cancellation):
                    cancelled = True
                    break
                remaining = budget_deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                try:
                    exit_code = process.wait(
                        timeout=min(_CANCEL_POLL_SECONDS, remaining)
                    )
                    break
                except subprocess.TimeoutExpired:
                    continue
            if cancelled or timed_out:
                # Remove the container first: that kills the job's process
                # tree, including anything it forked. The client is then
                # killed so this call cannot hang on the daemon.
                cleanup_ok = self._remove(name)
                if process.poll() is None:
                    process.kill()
                process.wait()
                exit_code = None
        finally:
            for reader in readers:
                reader.join()
            stdout_pipe.close()
            stderr_pipe.close()

        if read_errors and not timed_out and not cancelled:
            raise _SandboxFailure(
                "SANDBOX_TRANSFER_FAILED", "The sandbox output stream broke."
            )
        cap = limits.max_output_chars
        return _ExecResult(
            exit_code=exit_code,
            stdout=stdout_bytes.decode("utf-8", errors="replace")[:cap],
            stderr=stderr_bytes.decode("utf-8", errors="replace")[:cap],
            timed_out=timed_out,
            cancelled=cancelled,
            cleanup_ok=cleanup_ok,
        )

    @staticmethod
    def _drain_output(
        pipe: Any,
        retained: bytearray,
        byte_cap: int,
        read_errors: list[bool],
    ) -> None:
        """Drain one pipe fully while retaining only its bounded prefix."""

        try:
            read = getattr(pipe, "read1", pipe.read)
            while True:
                chunk = read(_READ_CHUNK)
                if not chunk:
                    return
                remaining = byte_cap - len(retained)
                if remaining > 0:
                    retained.extend(chunk[:remaining])
        except Exception:  # noqa: BLE001 - report any broken stream to the caller
            read_errors.append(True)

    def _export(
        self,
        name: str,
        paths: tuple[str, ...],
        limits: SandboxLimits,
        deadline: datetime,
        cancellation: Any = None,
    ) -> tuple[dict[str, bytes], tuple[str, ...]]:
        """Export declared artifacts, reporting the ones that were not found.

        Cancellation is observed before every file and before the batch is
        returned; a stop that wins raises :class:`_SandboxCancelled` so the
        caller discards the exported bytes instead of reporting success.
        """

        if is_cancelled(cancellation):
            raise _SandboxCancelled()
        exported: dict[str, bytes] = {}
        missing: list[str] = []
        total_bytes = 0
        if len(paths) > _MAX_ARTIFACT_COUNT:
            raise _SandboxFailure(
                "ARTIFACT_REJECTED", "Too many artifact paths requested."
            )
        quota = limits.workspace_mb * 1024 * 1024
        for relative in paths:
            if is_cancelled(cancellation):
                raise _SandboxCancelled()
            safe = _validate_relative(relative)
            inside = f"/workspace/{safe}"
            if not self._exists(name, inside, limits, deadline):
                missing.append(safe)
                continue
            content = self._read_file(
                name,
                inside,
                self._remaining(deadline, limits),
                max_bytes=_MAX_ARTIFACT_BYTES,
                truncate=False,
                what="export",
            )
            total_bytes += len(content)
            if total_bytes > quota:
                raise _SandboxFailure(
                    "ARTIFACT_REJECTED",
                    "Exported artifacts exceed the workspace quota.",
                )
            exported[safe] = content
        if is_cancelled(cancellation):
            raise _SandboxCancelled()
        return exported, tuple(missing)

    def _exists(
        self,
        name: str,
        absolute_path: str,
        limits: SandboxLimits,
        deadline: datetime,
    ) -> bool:
        """Whether a path exists inside the running container."""

        completed = self._docker(
            ["exec", name, "sh", "-c", f"test -f {shlex.quote(absolute_path)}"],
            self._remaining(deadline, limits),
            what="probe",
        )
        if completed.returncode == 0:
            return True
        if completed.returncode == 1:
            return False
        raise _SandboxFailure(
            "SANDBOX_TRANSFER_FAILED",
            "The container could not be queried for an output file.",
        )

    def _read_file(
        self,
        name: str,
        absolute_path: str,
        timeout: float,
        *,
        max_bytes: int,
        truncate: bool,
        what: str,
    ) -> bytes:
        """Copy one file out of the running container, keeping ``max_bytes``.

        ``docker exec cat`` is used rather than ``docker cp``: the copy helper
        resolves a container path against the container root filesystem, where a
        tmpfs mount never appears, so it reported a file the job had just
        written as missing. ``exec`` runs in the container's mount namespace and
        therefore sees the same tmpfs the job sees.

        The read is bounded: at most ``max_bytes`` plus a one-byte probe is ever
        held, so an oversized artifact costs a bounded amount of memory.
        Overflow truncates a stream and rejects an artifact.
        """

        if timeout <= 0:
            raise _SandboxTimeout(f"The job deadline passed before the {what} step.")
        process = subprocess.Popen(
            [self._docker_bin, "exec", name, "cat", absolute_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        # A stalled daemon must not block the host forever. The timer kills the
        # client; the read then ends at whatever had already arrived.
        watchdog = threading.Timer(max(0.05, min(timeout, 24 * 3600)), process.kill)
        watchdog.daemon = True
        watchdog.start()
        diagnostic = b""
        overflow = False
        data = b""
        try:
            data, overflow = self._read_limited(process, max_bytes)
        finally:
            watchdog.cancel()
            if process.poll() is None:
                process.kill()
            if process.stderr is not None:
                try:
                    diagnostic = process.stderr.read(_MAX_DIAGNOSTIC_BYTES)
                except OSError:
                    diagnostic = b""
            process.wait()
            if process.stdout is not None:
                process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()

        if overflow:
            if not truncate:
                raise _SandboxFailure(
                    "ARTIFACT_REJECTED",
                    "An exported artifact exceeds the size limit.",
                )
            # Deliberate truncation: the client was killed on purpose, so a
            # non-zero status here says nothing about the transfer.
            return data
        if process.returncode != 0:
            # Partial bytes from a failed read are not the file's content; they
            # must never be reported as a successful export.
            raise _SandboxFailure(
                "SANDBOX_TRANSFER_FAILED",
                _diagnostic(diagnostic, "docker exec cat failed"),
            )
        return data

    @staticmethod
    def _read_limited(
        process: subprocess.Popen[bytes], max_bytes: int
    ) -> tuple[bytes, bool]:
        """Read at most ``max_bytes`` and report whether more was available.

        Reading exactly ``max_bytes`` is not overflow, so one extra byte is read
        to tell "the file is exactly the limit" from "the file is larger".
        """

        stream = process.stdout
        if stream is None:  # pragma: no cover - Popen always provides it here
            raise _SandboxFailure(
                "SANDBOX_TRANSFER_FAILED", "The copied stream is unavailable."
            )
        chunks: list[bytes] = []
        remaining = max_bytes
        try:
            while remaining > 0:
                chunk = stream.read(min(_READ_CHUNK, remaining))
                if not chunk:
                    return b"".join(chunks), False
                chunks.append(chunk)
                remaining -= len(chunk)
            extra = stream.read(1)
        except OSError as exc:
            raise _SandboxFailure(
                "SANDBOX_TRANSFER_FAILED", "The copied stream broke."
            ) from exc
        return b"".join(chunks), bool(extra)

    def _remove(self, name: str, *, absence_confirms: bool = True) -> bool:
        """Remove the container, reconciled by the name we assigned.

        When a create request timed out, the daemon may still be handling it.
        A failed removal followed by absence is not proof in that case.
        """

        if _CONTAINER_NAME.fullmatch(name) is None:
            return False
        try:
            completed = self._docker(
                ["rm", "-f", name], _TEARDOWN_SECONDS, what="remove"
            )
        except Exception:  # noqa: BLE001 - cleanup must not mask the result
            return False
        if completed.returncode == 0:
            return True
        return absence_confirms and self._container_state(name) is False

    def _container_state(self, name: str) -> bool | None:
        """Whether a container with this name exists.

        ``True`` exists, ``False`` absent, ``None`` unknown. Only the daemon's
        explicit "No such container" answer counts as absent; anything else is
        ambiguous, and ambiguity must not be reported as a clean cleanup.
        """

        try:
            completed = self._docker(
                ["inspect", "--type", "container", name],
                _TEARDOWN_SECONDS,
                what="inspect",
            )
        except Exception:  # noqa: BLE001 - cannot tell, so do not claim success
            return None
        if completed.returncode == 0:
            return True
        message = (completed.stderr or b"").decode("utf-8", errors="replace").lower()
        if any(line.endswith(f"no such container: {name}") for line in message.splitlines()):
            return False
        return None

    # -- helpers -----------------------------------------------------------

    def _docker(
        self,
        args: list[str],
        timeout: float,
        *,
        what: str,
        input_bytes: bytes | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        """Run one docker subcommand with a bounded timeout.

        A non-positive budget means the deadline has already passed, and a
        client timeout is reported as ``SANDBOX_TIMEOUT`` rather than a generic
        error: the caller needs to tell "the step hung" from "the step failed".
        """

        if timeout <= 0:
            raise _SandboxTimeout(f"The job deadline passed before the {what} step.")
        effective = min(timeout, 24 * 3600)
        kwargs: dict[str, Any] = {}
        if input_bytes is not None:
            kwargs["input"] = input_bytes
        try:
            return subprocess.run(
                [self._docker_bin, *args],
                capture_output=True,
                timeout=effective,
                check=False,
                **kwargs,
            )
        except subprocess.TimeoutExpired as exc:
            raise _SandboxTimeout(
                f"The {what} step exceeded the job deadline."
            ) from exc

    @staticmethod
    def _remaining(deadline: datetime, limits: SandboxLimits) -> float:
        remaining = (deadline - datetime.now(timezone.utc)).total_seconds()  # noqa: UP017
        return min(remaining, limits.timeout_seconds)

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        return max(0, int((time.perf_counter() - started) * 1000))
