"""Workspace path isolation policy for the MACP sandbox.

Every path that model-generated code is permitted to touch must be resolved
through :func:`validate_workspace_path` before any tool handler performs I/O.
The policy is deny-by-default: ambiguous input, unresolvable paths, and any
suspicion of an escape raise :class:`SandboxSecurityError` instead of degrading
to host execution.

Threats covered here:

* path traversal (``../`` in any segment, including percent-free repeats);
* absolute or drive-qualified paths that would bypass the workspace root;
* symbolic-link escapes, where a link inside the workspace points outside it;
* control characters and NUL bytes that truncate or confuse host syscalls;
* workspaces that do not exist, are not directories, or cannot be resolved.

Residual risk (documented in ``docs/acceptance/sandbox_threat_model.md``):
this check is a *path admission* decision, not a race-free file descriptor.
A time-of-check/time-of-use gap remains if untrusted code can mutate the
workspace concurrently; the container mount and the read-only root filesystem
are the second line of defence. Callers must never fall back to the host when
this function raises.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "MAX_WORKSPACE_PATH_LENGTH",
    "SandboxLimits",
    "SandboxSecurityError",
    "validate_relative_path",
    "validate_workspace_path",
]

#: Longest accepted requested path, measured in characters. Keeps error
#: messages and log records bounded even when a model produces pathological
#: input.
MAX_WORKSPACE_PATH_LENGTH = 4096

_FORBIDDEN_SEPARATORS = ("\\",)

#: Windows resolves these stems as devices even when an extension or trailing
#: dot is present (``NUL``, ``NUL.txt``, ``CON.tar.gz``, ``NUL.``). Opening such
#: a path succeeds without creating a workspace file, so lexical containment
#: would admit a host device. The check is applied on every platform to keep
#: behaviour identical between CI and the Windows acceptance host.
_WINDOWS_RESERVED_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"COM{index}" for index in range(1, 10)}
    | {f"LPT{index}" for index in range(1, 10)}
)

#: Windows also treats the superscript digits as the corresponding device
#: numbers (``COM¹`` == ``COM1``).
_SUPERSCRIPT_DIGITS = {"¹": "1", "²": "2", "³": "3"}


def _is_windows_reserved_component(segment: str) -> bool:
    """Whether a path component names a Windows device rather than a file.

    Windows strips trailing spaces and dots before resolving a name, and only
    the stem before the first dot participates in the device check. A component
    is therefore reduced the same way before comparison.
    """

    stem = segment.rstrip(" .")
    if not stem:
        return False
    stem = stem.split(".", 1)[0]
    normalised = "".join(_SUPERSCRIPT_DIGITS.get(char, char) for char in stem)
    return normalised.upper() in _WINDOWS_RESERVED_STEMS


class SandboxSecurityError(Exception):
    """Raised when a requested path would leave the private workspace.

    The exception deliberately carries no resolved host path: callers must not
    reuse the rejected value, and log records should not leak absolute host
    locations to model-generated code.
    """

    def __init__(self, reason: str, *, requested_path: str | None = None) -> None:
        self.reason = reason
        self.requested_path = requested_path
        detail = f"{reason}: {requested_path!r}" if requested_path is not None else reason
        super().__init__(detail)


@dataclass(frozen=True, slots=True)
class SandboxLimits:
    """Resource envelope planned for the isolated execution environment.

    The dataclass is an inert configuration object. It performs no execution
    and imports no container runtime; the values are consumed by the Docker
    launch layer in week 2. Keeping the numbers in one place lets the policy
    document, the broker, and the future launcher agree on a single budget.

    Attributes:
        cpu_cores: Fractional CPU quota applied to the sandbox container.
        memory_mb: Hard memory ceiling in mebibytes; swap is pinned to the
            same value so the container cannot exceed it.
        pids_limit: Maximum number of processes and threads, which bounds
            fork bombs.
        timeout_seconds: Wall-clock budget for one tool operation.
        workspace_mb: Capacity of the writable ``tmpfs`` workspace. Applies to
            the whole tree, not just to one file.
        max_workspace_files: Maximum number of regular files in the workspace.
            Bounds directory-walk and snapshot cost independently of bytes.
        max_output_chars: Per-stream truncation applied by
            :class:`macp.tools.result.ToolResult`.
        read_only_root: Whether the container root filesystem is mounted
            read-only.
        network_enabled: Whether any network namespace is reachable. The MVP
            keeps this ``False``.
        run_as_uid / run_as_gid: Unprivileged identity used inside the
            container; ``65534`` is ``nobody``/``nogroup``.
        no_new_privileges: Whether ``no_new_privileges`` is set, blocking
            setuid escalation.
    """

    cpu_cores: float = 1.0
    memory_mb: int = 512
    pids_limit: int = 128
    timeout_seconds: float = 30.0
    workspace_mb: int = 64
    max_workspace_files: int = 512
    max_output_chars: int = 4000
    read_only_root: bool = True
    network_enabled: bool = False
    run_as_uid: int = 65534
    run_as_gid: int = 65534
    no_new_privileges: bool = True

    def __post_init__(self) -> None:
        positive_numbers = {
            "cpu_cores": self.cpu_cores,
            "timeout_seconds": self.timeout_seconds,
        }
        for name, value in positive_numbers.items():
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise TypeError(f"{name} must be a number.")
            if value <= 0:
                raise ValueError(f"{name} must be greater than zero.")
        positive_integers = {
            "memory_mb": self.memory_mb,
            "pids_limit": self.pids_limit,
            "workspace_mb": self.workspace_mb,
            "max_workspace_files": self.max_workspace_files,
            "max_output_chars": self.max_output_chars,
            "run_as_uid": self.run_as_uid,
            "run_as_gid": self.run_as_gid,
        }
        for name, value in positive_integers.items():
            if not isinstance(value, int) or isinstance(value, bool):
                raise TypeError(f"{name} must be an integer.")
            if value < 0:
                raise ValueError(f"{name} cannot be negative.")
        if self.memory_mb == 0 or self.pids_limit == 0 or self.workspace_mb == 0:
            raise ValueError("Memory, PID, and workspace limits must be positive.")
        if self.max_workspace_files == 0:
            raise ValueError("The workspace file limit must be positive.")

    def planned_docker_flags(self) -> tuple[str, ...]:
        """Return the Docker CLI flags that would enforce these limits.

        This is a pure string projection used by the week-1 threat model and
        by the week-2 launcher. It does not run a container, does not invoke
        ``subprocess``, and must not be treated as an execution API.
        """

        flags = [
            f"--cpus={self.cpu_cores}",
            f"--memory={self.memory_mb}m",
            f"--memory-swap={self.memory_mb}m",
            f"--pids-limit={self.pids_limit}",
            "--cap-drop=ALL",
            f"--user={self.run_as_uid}:{self.run_as_gid}",
            (
                "--tmpfs=/workspace:rw,size="
                f"{self.workspace_mb}m,mode=0700,"
                f"uid={self.run_as_uid},gid={self.run_as_gid},"
                "nosuid,nodev,noexec"
            ),
            "--tmpfs=/tmp:rw,size=16m,mode=1777,nosuid,nodev,noexec",
        ]
        if self.read_only_root:
            flags.append("--read-only")
        if not self.network_enabled:
            flags.append("--network=none")
        if self.no_new_privileges:
            flags.append("--security-opt=no-new-privileges")
        return tuple(flags)


def _resolve_base_workspace(base_workspace: str) -> Path:
    """Resolve and validate the workspace root.

    The root must be an existing, absolute directory. Failure is a security
    error rather than a configuration warning: executing without a verified
    root would silently widen the blast radius.
    """

    if not isinstance(base_workspace, str):
        raise SandboxSecurityError("The base workspace must be a string.")
    if not base_workspace.strip():
        raise SandboxSecurityError("The base workspace cannot be empty.")
    if len(base_workspace) > MAX_WORKSPACE_PATH_LENGTH:
        raise SandboxSecurityError("The base workspace path is too long.")
    if "\x00" in base_workspace:
        raise SandboxSecurityError("The base workspace contains a NUL byte.")

    raw_base = Path(base_workspace)
    if not raw_base.is_absolute():
        raise SandboxSecurityError(
            "The base workspace must be an absolute path.", requested_path=base_workspace
        )
    try:
        base = raw_base.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise SandboxSecurityError(
            "The base workspace cannot be resolved.", requested_path=base_workspace
        ) from exc
    try:
        mode = os.stat(base).st_mode
    except OSError as exc:
        raise SandboxSecurityError(
            "The base workspace cannot be inspected.", requested_path=base_workspace
        ) from exc
    if not stat.S_ISDIR(mode):
        raise SandboxSecurityError(
            "The base workspace is not a directory.", requested_path=base_workspace
        )
    # A root of "/" (or "C:\\") would make every absolute path a "descendant"
    # and silently disable the policy. Treat that as a configuration breach.
    if base == Path(base.anchor):
        raise SandboxSecurityError(
            "The base workspace cannot be a filesystem root.",
            requested_path=base_workspace,
        )
    return base


def _split_requested_path(requested_path: str) -> tuple[str, ...]:
    """Validate the lexical shape of a requested path and split its segments.

    Rejection happens before any filesystem call so malformed input cannot
    reach host syscalls. Only canonical relative POSIX paths are accepted:
    empty segments, ``.``, ``..``, backslashes, drive letters, and control
    characters are all refused.
    """

    if not isinstance(requested_path, str):
        raise SandboxSecurityError("The requested path must be a string.")
    if not requested_path:
        raise SandboxSecurityError("The requested path cannot be empty.")
    if requested_path != requested_path.strip():
        raise SandboxSecurityError(
            "The requested path cannot have leading or trailing whitespace.",
            requested_path=requested_path,
        )
    if len(requested_path) > MAX_WORKSPACE_PATH_LENGTH:
        raise SandboxSecurityError(
            "The requested path is too long.", requested_path=requested_path
        )
    if "\x00" in requested_path:
        raise SandboxSecurityError(
            "The requested path contains a NUL byte.", requested_path=requested_path
        )
    for character in requested_path:
        if ord(character) < 32 or ord(character) == 127:
            raise SandboxSecurityError(
                "The requested path contains a control character.",
                requested_path=requested_path,
            )
    for separator in _FORBIDDEN_SEPARATORS:
        if separator in requested_path:
            raise SandboxSecurityError(
                "The requested path must use POSIX separators only.",
                requested_path=requested_path,
            )
    if ":" in requested_path:
        raise SandboxSecurityError(
            "The requested path cannot contain a drive or stream separator.",
            requested_path=requested_path,
        )
    if requested_path.startswith("/"):
        raise SandboxSecurityError(
            "Absolute paths are not accepted; use a workspace-relative path.",
            requested_path=requested_path,
        )

    segments = requested_path.split("/")
    for segment in segments:
        if segment in {"", ".", ".."}:
            raise SandboxSecurityError(
                "The requested path must be canonical and cannot traverse parents.",
                requested_path=requested_path,
            )
        if _is_windows_reserved_component(segment):
            raise SandboxSecurityError(
                "Windows device names are not valid workspace files.",
                requested_path=requested_path,
            )
    return tuple(segments)


def validate_relative_path(requested_path: str) -> tuple[str, ...]:
    """Lexically validate a workspace-relative path without touching the disk.

    This is the same contract :func:`validate_workspace_path` applies, exposed
    on its own so the sandbox can accept exactly the names the file tools can
    create. Using a stricter, separate rule for the snapshot rejected ordinary
    files (spaces, non-ASCII) that the workspace itself had already accepted.

    Returns:
        The path split into segments.

    Raises:
        SandboxSecurityError: If the path is absolute, non-canonical, uses a
            foreign separator, contains a control character, is too long, or
            names a Windows device.
    """

    return _split_requested_path(requested_path)


def _is_strictly_within(candidate: Path, base: Path) -> bool:
    """Return ``True`` only when ``candidate`` is a proper descendant of ``base``.

    Equality is rejected so the workspace root itself is never handed back as
    a validated target; callers that need to enumerate the root must use a
    dedicated, separately reviewed directory-listing capability.

    Uses :meth:`pathlib.PurePath.relative_to`, which is purely lexical and
    therefore immune to the prefix-collision bug of naive string comparison
    (``/srv/ws-evil`` must not count as inside ``/srv/ws``).
    """

    if candidate == base:
        return False
    try:
        relative = candidate.relative_to(base)
    except ValueError:
        return False
    return bool(relative.parts)


def validate_workspace_path(base_workspace: str, requested_path: str) -> Path:
    """Resolve ``requested_path`` inside ``base_workspace`` or refuse it.

    Args:
        base_workspace: Absolute path of the private workspace root. It must
            already exist and be a directory.
        requested_path: Workspace-relative POSIX path supplied by an agent or
            a tool caller. It is untrusted input.

    Returns:
        The fully resolved absolute path, guaranteed to be a proper descendant
        of the resolved workspace root.

    Raises:
        SandboxSecurityError: If the root is unusable, the requested path is
            malformed, traversal is attempted, a symbolic link escapes the
            workspace, or resolution fails for any reason. Callers must
            surface a failed tool result; they must not retry on the host.

    The function never creates directories and never follows the final
    component through ``open``; creation is the caller's responsibility and
    must re-check the returned path immediately before use.
    """

    base = _resolve_base_workspace(base_workspace)
    segments = _split_requested_path(requested_path)

    candidate = base.joinpath(*segments)

    try:
        # strict=False resolves every existing prefix, including symlinks,
        # while tolerating a not-yet-created final component. Any link that
        # points outside the workspace therefore yields an outside path here.
        resolved = candidate.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        # RuntimeError covers symlink loops detected by pathlib.
        raise SandboxSecurityError(
            "The requested path cannot be resolved.", requested_path=requested_path
        ) from exc

    if not resolved.is_absolute():
        raise SandboxSecurityError(
            "The requested path did not resolve to an absolute path.",
            requested_path=requested_path,
        )
    if not _is_strictly_within(resolved, base):
        raise SandboxSecurityError(
            "The requested path escapes the private workspace.",
            requested_path=requested_path,
        )

    # Defence in depth: walk each existing ancestor below the root and confirm
    # it still resolves inside. This catches a symlinked intermediate directory
    # whose target is later replaced, and makes the failure mode explicit in
    # the audit trail rather than implicit in path normalisation.
    current = base
    for segment in segments[:-1]:
        current = current / segment
        if not current.exists():
            break
        try:
            ancestor = current.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise SandboxSecurityError(
                "A workspace path component cannot be resolved.",
                requested_path=requested_path,
            ) from exc
        if not _is_strictly_within(ancestor, base):
            raise SandboxSecurityError(
                "A workspace path component escapes the private workspace.",
                requested_path=requested_path,
            )

    return resolved
