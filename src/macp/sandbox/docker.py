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
3. stream the input tree into ``/workspace`` with ``docker cp``;
4. start, wait with a deadline, then kill on timeout;
5. read bounded logs;
6. export declared artifacts by re-validating each relative path and size;
7. remove the container in ``finally`` — the tmpfs disappears with it.

Any failure before step 4 returns a typed result and leaves no container.
Anything that raises internally is converted to a result; the broker above
still wraps this in its own boundary.
"""

from __future__ import annotations

import json
import re
import subprocess
import tarfile
import tempfile
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import BinaryIO

from macp.sandbox.policy import SandboxLimits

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

#: Artifact paths are workspace-relative POSIX paths. Rejecting ``..``,
#: absolute paths, and control characters here protects the export step even if
#: the container produced something unexpected.
_SAFE_RELATIVE = re.compile(r"[A-Za-z0-9._-][A-Za-z0-9._/-]{0,255}")

#: An image reference is appended to ``docker create`` as one argv element. A
#: value starting with ``-`` would be parsed as a flag instead of an image, so
#: the shape is validated here rather than trusted from configuration.
_IMAGE_REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@+-]{0,254}")

#: Budget for reading streams and artifacts after the job has finished. This is
#: deliberately separate from the job deadline: a job that hit its timeout must
#: still yield its partial output instead of losing the evidence to a second
#: deadline failure.
_POST_RUN_SECONDS = 15.0

_MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
_MAX_ARTIFACT_COUNT = 32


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
        limits: Resource envelope, also used to derive the Docker flags.
        artifact_paths: Workspace-relative files to export before teardown.
            Each is re-validated and size-checked on export.
    """

    command: tuple[str, ...]
    files: Mapping[str, bytes] = field(default_factory=dict)
    limits: SandboxLimits = field(default_factory=SandboxLimits)
    artifact_paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SandboxRunResult:
    """Outcome of one container run.

    ``error_code`` is ``None`` only when the container ran to completion.
    ``stdout`` and ``stderr`` are decoded with replacement and already bounded
    by the log driver; the broker applies the final per-field cap.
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
    return DockerAvailability(
        reported_client, server_version, api_version, True, ""
    )


def _validate_relative(path: str) -> str:
    """Return a safe workspace-relative path or raise ``_SandboxFailure``."""

    if not isinstance(path, str) or not path:
        raise _SandboxFailure("INVALID_ARTIFACT_PATH", "Empty artifact path.")
    if path != path.strip() or path.startswith("/") or "\\" in path or ":" in path:
        raise _SandboxFailure("INVALID_ARTIFACT_PATH", f"Unsafe path: {path!r}")
    if any(ord(char) < 32 or ord(char) == 127 for char in path):
        raise _SandboxFailure("INVALID_ARTIFACT_PATH", "Control character in path.")
    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise _SandboxFailure("INVALID_ARTIFACT_PATH", f"Non-canonical path: {path!r}")
    if _SAFE_RELATIVE.fullmatch(path) is None:
        raise _SandboxFailure("INVALID_ARTIFACT_PATH", f"Unsupported path: {path!r}")
    return path


def _tar_stream(files: Mapping[str, bytes]) -> BinaryIO:
    """Build the input archive as a rewindable, disk-spilling stream.

    Paths are validated first; the archive contains only regular files with a
    fixed mode and the sandbox uid/gid, so a crafted name cannot create a
    device, symlink, or setuid entry.

    The archive is written to a :class:`tempfile.SpooledTemporaryFile` rather
    than a ``BytesIO``: keeping it in memory would hold a second copy of the
    whole quota-bounded input. Beyond the spool threshold it lands in a
    temporary file that is unlinked on close.
    """

    # Returned to the caller, not scoped to this function, so a context
    # manager is the wrong tool; the caller closes it in a ``finally``.
    spool = tempfile.SpooledTemporaryFile(  # noqa: SIM115
        max_size=8 * 1024 * 1024, mode="w+b"
    )
    try:
        with tarfile.open(fileobj=spool, mode="w") as archive:
            for relative, content in files.items():
                safe = _validate_relative(relative)
                if not isinstance(content, (bytes, bytearray)):
                    raise _SandboxFailure(
                        "INVALID_ARTIFACT_PATH",
                        f"Content for {safe!r} is not bytes.",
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
        limits: Default resource envelope; a request may carry its own.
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
            # A value starting with "-" would be parsed by ``docker create`` as
            # a flag, so the reference must look like a name, never like an
            # option.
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
        limits = request.limits
        deadline = datetime.now(timezone.utc) + timedelta(  # noqa: UP017
            seconds=limits.timeout_seconds
        )
        artifacts: dict[str, bytes] = {}
        missing: tuple[str, ...] = ()
        result: SandboxRunResult | None = None
        created = False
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
            self._create(name, request, limits)
            created = True
            if request.files:
                self._copy_in(name, request, limits, deadline)
            self._start(name, limits, deadline)
            exit_code, timed_out = self._wait(name, limits, deadline)
            # Collection gets its own budget: a job that hit its deadline must
            # still yield the partial output it produced.
            post_deadline = datetime.now(timezone.utc) + timedelta(  # noqa: UP017
                seconds=_POST_RUN_SECONDS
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
                timed_out=False,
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
            # Only attempt teardown when a container was actually created.
            # ``docker rm`` on a name that was never created returns non-zero,
            # which would otherwise report a cleanup failure for every refused
            # or failed ``create``.
            if created:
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
        # Capture the two streams separately and bound them by the /tmp tmpfs
        # size. The script is a fixed constant; the tool command is passed as
        # argv and never interpolated, so no shell injection is possible.
        args.extend(
            [
                "sh",
                "-c",
                'exec "$@" >/tmp/.macp.out 2>/tmp/.macp.err',
                "sh",
                *request.command,
            ]
        )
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

    def _copy_in(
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

    def _start(self, name: str, limits: SandboxLimits, deadline: datetime) -> None:
        completed = self._docker(
            ["start", name], self._remaining(deadline, limits), what="start"
        )
        if completed.returncode != 0:
            raise _SandboxFailure(
                "SANDBOX_START_FAILED",
                (completed.stderr or "docker start failed").strip()[:500],
            )

    def _wait(
        self, name: str, limits: SandboxLimits, deadline: datetime
    ) -> tuple[int | None, bool]:
        remaining = self._remaining(deadline, limits)
        try:
            completed = self._docker(["wait", name], remaining, what="wait")
        except subprocess.TimeoutExpired:
            self._kill(name)
            return None, True
        if completed.returncode != 0:
            raise _SandboxFailure(
                "SANDBOX_WAIT_FAILED",
                (completed.stderr or "docker wait failed").strip()[:500],
            )
        try:
            return int((completed.stdout or "").strip()), False
        except ValueError:
            raise _SandboxFailure("SANDBOX_WAIT_FAILED", "Unparseable exit code.")

    def _collect_streams(
        self, name: str, limits: SandboxLimits, deadline: datetime
    ) -> tuple[str, str]:
        """Read the two captured streams from ``/tmp`` before teardown.

        Each file lives on the 16 MiB ``/tmp`` tmpfs, so a runaway program is
        bounded by the mount rather than by host memory. The read is bounded by
        the bytes needed for ``max_output_chars`` characters plus the UTF-8
        worst case, and an oversized stream is truncated rather than dropped:
        losing the whole stream because it exceeded an artifact-sized limit
        would discard the only evidence of what the program did.
        """

        # 4000 characters need at most 16000 bytes in UTF-8; the slack keeps a
        # multi-byte stream intact up to the decode step.
        read_limit = min(limits.max_output_chars * 4 + 64, _MAX_ARTIFACT_BYTES)
        stdout = self._read_container_file(
            name, "/tmp/.macp.out", limits, deadline, read_limit
        )
        stderr = self._read_container_file(
            name, "/tmp/.macp.err", limits, deadline, read_limit
        )
        limit = limits.max_output_chars
        return (
            stdout.decode("utf-8", errors="replace")[:limit],
            stderr.decode("utf-8", errors="replace")[:limit],
        )

    def _read_container_file(
        self,
        name: str,
        absolute_path: str,
        limits: SandboxLimits,
        deadline: datetime,
        max_bytes: int,
    ) -> bytes:
        """Copy one file out of the container, returning empty when absent."""

        completed = self._docker(
            ["cp", f"{name}:{absolute_path}", "-"],
            self._remaining(deadline, limits),
            what="stream",
        )
        if completed.returncode != 0:
            return b""
        try:
            return self._extract_single(
                completed.stdout or b"",
                absolute_path,
                max_bytes=max_bytes,
                truncate=True,
            )
        except _SandboxFailure:
            return b""

    def _export(
        self,
        name: str,
        paths: tuple[str, ...],
        limits: SandboxLimits,
        deadline: datetime,
    ) -> tuple[dict[str, bytes], tuple[str, ...]]:
        """Export declared artifacts, reporting the ones that were not found.

        A declared artifact that does not exist is not a security event, but it
        is reported back so a caller can tell "the program produced nothing"
        from "the program was asked for a file that never appeared".
        """

        exported: dict[str, bytes] = {}
        missing: list[str] = []
        total_bytes = 0
        if len(paths) > _MAX_ARTIFACT_COUNT:
            raise _SandboxFailure(
                "ARTIFACT_REJECTED", "Too many artifact paths requested."
            )
        for relative in paths:
            safe = _validate_relative(relative)
            completed = self._docker(
                ["cp", f"{name}:/workspace/{safe}", "-"],
                self._remaining(deadline, limits),
                what="export",
            )
            if completed.returncode != 0:
                missing.append(safe)
                continue
            content = self._extract_single(completed.stdout or b"", safe)
            if len(content) > _MAX_ARTIFACT_BYTES:
                raise _SandboxFailure(
                    "ARTIFACT_REJECTED", f"Artifact {safe!r} exceeds the size limit."
                )
            total_bytes += len(content)
            if total_bytes > limits.workspace_mb * 1024 * 1024:
                raise _SandboxFailure(
                    "ARTIFACT_REJECTED",
                    "Exported artifacts exceed the workspace quota.",
                )
            exported[safe] = content
        return exported, tuple(missing)

    @staticmethod
    def _extract_single(
        archive: bytes,
        expected: str,
        *,
        max_bytes: int = _MAX_ARTIFACT_BYTES,
        truncate: bool = False,
    ) -> bytes:
        """Extract exactly one regular file from a ``docker cp`` tar stream.

        ``truncate`` distinguishes the two callers: an artifact larger than the
        allowance is a rejection, while an output stream larger than the
        allowance is read up to the bound and left for the caller to truncate
        at the character level.
        """

        try:
            with tarfile.open(fileobj=BytesIO(archive), mode="r:") as tar:
                members = [m for m in tar.getmembers() if m.isfile()]
                if len(members) != 1:
                    raise _SandboxFailure(
                        "ARTIFACT_REJECTED",
                        f"Artifact {expected!r} is not a single regular file.",
                    )
                member = members[0]
                if member.size > max_bytes and not truncate:
                    raise _SandboxFailure(
                        "ARTIFACT_REJECTED",
                        f"Artifact {expected!r} exceeds the size limit.",
                    )
                handle = tar.extractfile(member)
                if handle is None:
                    raise _SandboxFailure(
                        "ARTIFACT_REJECTED", f"Artifact {expected!r} is unreadable."
                    )
                return handle.read(max_bytes)
        except tarfile.TarError as exc:
            raise _SandboxFailure(
                "ARTIFACT_REJECTED", f"Artifact {expected!r} is not a valid archive."
            ) from exc

    def _kill(self, name: str) -> None:
        self._docker(["kill", name], 10.0, what="kill")

    def _remove(self, name: str) -> bool:
        if _CONTAINER_NAME.fullmatch(name) is None:
            return False
        try:
            completed = self._docker(["rm", "-f", name], 15.0, what="remove")
        except Exception:  # noqa: BLE001 - cleanup must not mask the result
            return False
        return completed.returncode == 0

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

        ``timeout`` is the remaining job budget. A non-positive value means the
        deadline has already passed, which is reported as a typed timeout rather
        than being widened to a minimum of one second: a deadline that silently
        grants each step an extra second is not a deadline.
        """

        if timeout <= 0:
            raise _SandboxFailure(
                "SANDBOX_TIMEOUT", f"The job deadline passed before the {what} step."
            )
        effective = min(timeout, 24 * 3600)
        kwargs: dict[str, object] = {}
        if input_file is not None:
            kwargs["stdin"] = input_file
        elif input_bytes is not None:
            kwargs["input"] = input_bytes
        return subprocess.run(
            [self._docker_bin, *args],
            capture_output=True,
            timeout=effective,
            check=False,
            **kwargs,  # type: ignore[arg-type]
        )

    @staticmethod
    def _remaining(deadline: datetime, limits: SandboxLimits) -> float:
        remaining = (deadline - datetime.now(timezone.utc)).total_seconds()  # noqa: UP017
        return min(remaining, limits.timeout_seconds)

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        return max(0, int((time.perf_counter() - started) * 1000))
