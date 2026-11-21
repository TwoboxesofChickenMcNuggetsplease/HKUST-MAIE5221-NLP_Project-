"""Isolated Docker execution for MACP tool handlers.

This module is the only place that starts a container. It is deliberately
narrow: a fixed image, a fixed flag set derived from
:class:`~macp.sandbox.policy.SandboxLimits`, and a command vector supplied by a
trusted adapter — never a shell string, never a host bind mount, never the
Docker socket.

Lifecycle for one job:

1. probe the daemon; if it is unusable, refuse (never fall back to the host);
2. ``docker create`` a named container with a read-only root and two tmpfs
   mounts;
3. ``docker start`` — the tmpfs mounts exist only while the container runs, so
   nothing can be staged before this point;
4. stream the input tree into ``/workspace`` with ``docker cp``;
5. release the gate so the command starts;
6. wait for the command's status file with a deadline, then kill on timeout;
7. read both streams and the declared artifacts **while the container is still
   running**, because the tmpfs disappears with it;
8. release the gate again so the entry process can exit, then remove the
   container and reconcile the removal by name.

Why the gate exists: ``docker cp`` into a stopped container writes to the
container filesystem, which is read-only here, and the writable ``tmpfs`` is
not mounted until the container starts. Copying before ``start`` therefore
fails with "container rootfs is marked read-only". The entry process waits for
``/tmp/.macp.ready`` before running the command, which gives the host a window
to stage files into a mounted ``/workspace``.

The same reasoning applies in reverse at the end: reading ``/tmp`` or
``/workspace`` after the container exits returns nothing, so collection happens
before teardown. The exit status travels through ``/tmp/.macp.status`` because
the container is still alive when it is produced.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import Any, BinaryIO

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
_CONTAINER_NAME = re.compile(r"macp-[0-9a-f]{12}")

#: An image reference is appended to ``docker create`` as one argv element. A
#: value starting with ``-`` would be parsed as a flag instead of an image, so
#: the shape is validated here rather than trusted from configuration.
_IMAGE_REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@+-]{0,254}")

#: Gate protocol paths. They live in ``/tmp`` (a tmpfs) so the staged workspace
#: never contains a control file the program could see.
_READY = "/tmp/.macp.ready"
_DONE = "/tmp/.macp.done"
_STATUS = "/tmp/.macp.status"
_STDOUT = "/tmp/.macp.out"
_STDERR = "/tmp/.macp.err"

#: Entry process. It waits for the staging window, runs the command with the two
#: streams captured separately, records the exit status, and then holds the
#: container open until the host has collected everything.
_GATE_SCRIPT = (
    "set -u; "
    f"while [ ! -e {_READY} ]; do sleep 0.05; done; "
    f"rm -f {_READY}; "
    f'"$@" >{_STDOUT} 2>{_STDERR}; '
    "status=$?; "
    f'printf "%s" "$status" >{_STATUS}; '
    f"while [ ! -e {_DONE} ]; do sleep 0.05; done; "
    'exit "$status"'
)

#: Budget for reading streams and artifacts after the job has finished. This is
#: deliberately separate from the job deadline: a job that hit its timeout must
#: still yield its partial output.
_POST_RUN_SECONDS = 15.0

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


class _SandboxFailure(Exception):
    """Internal: a typed failure the executor converts to a result."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


class _SandboxTimeout(_SandboxFailure):
    """Internal: any step exceeded the job deadline."""

    def __init__(self, message: str = "The job deadline was exceeded.") -> None:
        super().__init__("SANDBOX_TIMEOUT", message)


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


def _tar_stream(files: Mapping[str, bytes]) -> BinaryIO:
    """Build the input archive as a rewindable, disk-spilling stream.

    Paths are validated first; the archive contains only regular files with a
    fixed mode and the sandbox uid/gid, so a crafted name cannot create a
    device, symlink, or setuid entry.

    The archive is written to a :class:`tempfile.SpooledTemporaryFile` rather
    than a ``BytesIO``: keeping it in memory would hold a second copy of the
    whole quota-bounded input.
    """

    spool = tempfile.SpooledTemporaryFile(  # noqa: SIM115
        max_size=8 * 1024 * 1024, mode="w+b"
    )
    try:
        with tarfile.open(fileobj=spool, mode="w") as archive:
            validated = [(relative, files[relative]) for relative in files]
            paths = [_validate_relative(relative) for relative, _ in validated]

            # Emit parent directories explicitly, owned by the sandbox user.
            # Without these entries ``docker cp`` creates intermediate
            # directories as root with mode 0755, so a job could read its input
            # but could not write an artifact into a subdirectory.
            directories: set[str] = set()
            for path in paths:
                parts = path.split("/")[:-1]
                for index in range(1, len(parts) + 1):
                    directories.add("/".join(parts[:index]))
            for name in sorted(directories, key=lambda item: item.count("/")):
                entry = tarfile.TarInfo(name=name)
                entry.type = tarfile.DIRTYPE
                entry.mode = 0o700
                entry.uid = 65534
                entry.gid = 65534
                entry.mtime = 0
                archive.addfile(entry)

            for safe, content in zip(paths, (item[1] for item in validated)):
                if not isinstance(content, (bytes, bytearray)):
                    raise _SandboxFailure(
                        "INVALID_INPUT", f"Content for {safe!r} is not bytes."
                    )
                info = tarfile.TarInfo(name=safe)
                info.size = len(content)
                info.mode = 0o600
                info.uid = 65534
                info.gid = 65534
                info.mtime = 0
                archive.addfile(info, BytesIO(bytes(content)))
        spool.seek(0)
    except BaseException:
        spool.close()
        raise
    return spool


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

    def run(self, request: SandboxRequest) -> SandboxRunResult:
        """Execute one job, or refuse when the sandbox is unusable."""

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

        name = f"macp-{uuid.uuid4().hex[:12]}"
        limits = request.limits if request.limits is not None else self._limits
        deadline = datetime.now(timezone.utc) + timedelta(  # noqa: UP017
            seconds=limits.timeout_seconds
        )
        artifacts: dict[str, bytes] = {}
        missing: tuple[str, ...] = ()
        result: SandboxRunResult | None = None
        create_attempted = False
        cleaned = True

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
            self._create(name, request, limits)
            # The tmpfs mounts only exist while the container runs, so staging
            # must happen after start. The gate keeps the command waiting.
            self._start(name, limits, deadline)
            if request.files:
                self._stage(name, request, limits, deadline)
            self._mark(name, _READY, limits, deadline)

            timed_out = self._await_completion(name, limits, deadline)

            # Collection gets its own budget and happens before teardown: the
            # tmpfs is gone once the container stops.
            post_deadline = datetime.now(timezone.utc) + timedelta(  # noqa: UP017
                seconds=_POST_RUN_SECONDS
            )
            exit_code = (
                None if timed_out else self._exit_code(name, limits, post_deadline)
            )
            stdout, stderr = self._collect_streams(name, limits, post_deadline)
            if exit_code == 0 and not timed_out:
                artifacts, missing = self._export(
                    name, request.artifact_paths, limits, post_deadline
                )

            result = SandboxRunResult(
                ok=exit_code == 0 and not timed_out,
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                timed_out=timed_out,
                duration_ms=self._elapsed_ms(started),
                artifacts=artifacts,
                error_code="SANDBOX_TIMEOUT" if timed_out else None,
                missing_artifacts=missing,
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
            # Let the gate exit cleanly, then reconcile teardown by name. A
            # create that timed out may still have produced a container, so the
            # attempt — not its success — decides whether to clean up.
            if create_attempted:
                self._mark_quietly(name, _DONE)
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

    def _create(self, name: str, request: SandboxRequest, limits: SandboxLimits) -> None:
        args = ["create", "--name", name]
        args.extend(self._resource_flags(limits))
        args.append(self._image)
        # The gate waits for staging, then runs the argv with the two streams
        # captured separately. No shell string is built from tool input: the
        # command is passed as positional arguments after ``sh -c ... sh``.
        args.extend(["sh", "-c", _GATE_SCRIPT, "sh", *request.command])
        completed = self._docker(args, limits.timeout_seconds, what="create")
        if completed.returncode != 0:
            raise _SandboxFailure(
                "SANDBOX_CREATE_FAILED",
                (completed.stderr or "docker create failed").strip()[:500],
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
                (completed.stderr or "docker start failed").strip()[:500],
            )

    def _stage(
        self,
        name: str,
        request: SandboxRequest,
        limits: SandboxLimits,
        deadline: datetime,
    ) -> None:
        stream = _tar_stream(request.files)
        try:
            completed = self._docker(
                ["cp", "-", f"{name}:/workspace"],
                self._remaining(deadline, limits),
                what="copy-in",
                input_file=stream,
            )
        finally:
            stream.close()
        if completed.returncode != 0:
            raise _SandboxFailure(
                "SANDBOX_COPY_FAILED",
                (completed.stderr or "docker cp failed").strip()[:500],
            )

    def _mark(
        self, name: str, path: str, limits: SandboxLimits, deadline: datetime
    ) -> None:
        """Create a gate file inside the running container.

        ``: > path`` uses only shell builtins, so it works in any image that can
        run the gate script at all.
        """

        completed = self._docker(
            ["exec", name, "sh", "-c", f": > {shlex.quote(path)}"],
            self._remaining(deadline, limits),
            what="gate",
        )
        if completed.returncode != 0:
            raise _SandboxFailure(
                "SANDBOX_GATE_FAILED",
                (completed.stderr or "the container gate failed").strip()[:500],
            )

    def _mark_quietly(self, name: str, path: str) -> None:
        """Best-effort gate release used during teardown."""

        try:
            self._docker(
                ["exec", name, "sh", "-c", f": > {shlex.quote(path)}"],
                _TEARDOWN_SECONDS,
                what="gate",
            )
        except Exception:  # noqa: BLE001, S110 - teardown is best effort
            pass

    def _await_completion(
        self, name: str, limits: SandboxLimits, deadline: datetime
    ) -> bool:
        """Block until the command writes its status file.

        Returns ``True`` when the deadline passed first. A single blocking
        ``docker exec`` is used rather than polling: it returns as soon as the
        file appears, so a one-second job does not cost twenty round trips.
        """

        try:
            self._docker(
                [
                    "exec",
                    name,
                    "sh",
                    "-c",
                    f"while [ ! -f {shlex.quote(_STATUS)} ]; do sleep 0.1; done",
                ],
                self._remaining(deadline, limits),
                what="wait",
            )
        except _SandboxTimeout:
            return True
        return False

    def _exit_code(
        self, name: str, limits: SandboxLimits, deadline: datetime
    ) -> int | None:
        completed = self._docker(
            ["exec", name, "cat", _STATUS],
            self._remaining(deadline, limits),
            what="status",
        )
        if completed.returncode != 0:
            raise _SandboxFailure(
                "SANDBOX_WAIT_FAILED", "The job exit status could not be read."
            )
        try:
            return int((completed.stdout or b"").decode("ascii").strip())
        except (ValueError, UnicodeDecodeError) as exc:
            raise _SandboxFailure(
                "SANDBOX_WAIT_FAILED", "The job exit status was unparseable."
            ) from exc

    def _collect_streams(
        self, name: str, limits: SandboxLimits, deadline: datetime
    ) -> tuple[str, str]:
        """Read both captured streams while the container is still running.

        The read is bounded and streamed: only the bytes that will be kept are
        held in memory, not the whole ``docker cp`` archive.
        """

        limit = min(limits.max_output_chars * 4 + 64, _MAX_ARTIFACT_BYTES)
        stdout = self._read_one(name, _STDOUT, limits, deadline, limit, truncate=True)
        stderr = self._read_one(name, _STDERR, limits, deadline, limit, truncate=True)
        cap = limits.max_output_chars
        return (
            stdout.decode("utf-8", errors="replace")[:cap],
            stderr.decode("utf-8", errors="replace")[:cap],
        )

    def _read_one(
        self,
        name: str,
        absolute_path: str,
        limits: SandboxLimits,
        deadline: datetime,
        max_bytes: int,
        *,
        truncate: bool,
    ) -> bytes:
        """Copy one file out of the running container.

        A missing file is genuinely empty output. A file that exists but cannot
        be transferred is a failure: silently returning ``b""`` turned a broken
        copy into "the program printed nothing".
        """

        if not self._exists(name, absolute_path, limits, deadline):
            return b""
        return self._capture_member(
            ["cp", f"{name}:{absolute_path}", "-"],
            self._remaining(deadline, limits),
            max_bytes=max_bytes,
            truncate=truncate,
            what="stream",
        )

    def _export(
        self,
        name: str,
        paths: tuple[str, ...],
        limits: SandboxLimits,
        deadline: datetime,
    ) -> tuple[dict[str, bytes], tuple[str, ...]]:
        """Export declared artifacts, reporting the ones that were not found."""

        exported: dict[str, bytes] = {}
        missing: list[str] = []
        total_bytes = 0
        if len(paths) > _MAX_ARTIFACT_COUNT:
            raise _SandboxFailure(
                "ARTIFACT_REJECTED", "Too many artifact paths requested."
            )
        quota = limits.workspace_mb * 1024 * 1024
        for relative in paths:
            safe = _validate_relative(relative)
            inside = f"/workspace/{safe}"
            if not self._exists(name, inside, limits, deadline):
                missing.append(safe)
                continue
            content = self._capture_member(
                ["cp", f"{name}:{inside}", "-"],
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

    def _capture_member(
        self,
        args: list[str],
        timeout: float,
        *,
        max_bytes: int,
        truncate: bool,
        what: str,
    ) -> bytes:
        """Copy one ``docker cp`` tar stream, keeping at most ``max_bytes``.

        The archive is read as a stream, so a large artifact is never buffered
        in full. When the member is larger than the allowance, the read stops:
        truncated for a stream, rejected for an artifact.
        """

        if timeout <= 0:
            raise _SandboxTimeout(f"The job deadline passed before the {what} step.")
        process = subprocess.Popen(
            [self._docker_bin, *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        # A stalled daemon must not block the host forever. The timer kills the
        # client; the resulting short read is reported as a transfer failure.
        watchdog = threading.Timer(max(0.05, min(timeout, 24 * 3600)), process.kill)
        watchdog.daemon = True
        watchdog.start()
        diagnostic = b""
        try:
            data = self._read_member(process, max_bytes, truncate)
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

        if process.returncode != 0 and not data:
            raise _SandboxFailure(
                "SANDBOX_TRANSFER_FAILED",
                (diagnostic or b"docker cp failed")
                .decode("utf-8", errors="replace")[:500],
            )
        return data

    @staticmethod
    def _read_member(
        process: subprocess.Popen[bytes], max_bytes: int, truncate: bool
    ) -> bytes:
        """Extract the first regular file from a streaming tar."""

        stream = process.stdout
        if stream is None:  # pragma: no cover - Popen always provides it here
            raise _SandboxFailure(
                "SANDBOX_TRANSFER_FAILED", "The copied stream is unavailable."
            )
        try:
            with tarfile.open(fileobj=stream, mode="r|") as tar:
                member = tar.next()
                if member is None:
                    return b""
                if not member.isfile():
                    raise _SandboxFailure(
                        "SANDBOX_TRANSFER_FAILED",
                        "The container produced something that is not a file.",
                    )
                if member.size > max_bytes and not truncate:
                    raise _SandboxFailure(
                        "ARTIFACT_REJECTED",
                        "An exported artifact exceeds the size limit.",
                    )
                handle = tar.extractfile(member)
                if handle is None:
                    raise _SandboxFailure(
                        "SANDBOX_TRANSFER_FAILED", "The copied entry is unreadable."
                    )
                return handle.read(max_bytes)
        except tarfile.TarError as exc:
            raise _SandboxFailure(
                "SANDBOX_TRANSFER_FAILED", "The copied stream is not a valid archive."
            ) from exc

    def _remove(self, name: str) -> bool:
        """Remove the container, reconciled by the name we assigned.

        ``rm -f`` returning non-zero is not proof that nothing is left: the
        container may never have been created. The name is the identity, so the
        decision is made by asking whether that name still exists.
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
        return self._container_state(name) is False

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
        if "no such" in message:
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
        input_file: BinaryIO | None = None,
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
        if input_file is not None:
            kwargs["stdin"] = input_file
        elif input_bytes is not None:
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
