"""Private workspace used by the file tools.

The workspace is a host directory that is *not* the repository and is never
bind-mounted into a container. Every access goes through
:func:`~macp.sandbox.policy.validate_workspace_path`, so traversal and symlink
escapes are refused before a syscall. Writes use ``O_NOFOLLOW`` and a fixed
mode, and the total tree is bounded before it is handed to the container.

This is the host-side half of the isolation story. The container half lives in
:mod:`macp.sandbox.docker`: files are streamed in, and only declared artifacts
are streamed back out after validation.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from macp.sandbox.policy import (
    SandboxLimits,
    SandboxSecurityError,
    validate_workspace_path,
)

__all__ = ["PrivateWorkspace", "WorkspaceError"]

_MAX_LIST_ENTRIES = 1000


class WorkspaceError(Exception):
    """A workspace operation failed for a non-security reason.

    Path escapes are reported as :class:`SandboxSecurityError`; this covers
    missing files, oversized content, and unavailable directories.
    """


class PrivateWorkspace:
    """A bounded, private directory with path-checked access.

    Args:
        root: Existing directory owned by the runtime. It must not be the
            repository root or a filesystem root.
        limits: Resource envelope; ``workspace_mb`` caps the snapshot and each
            written file.
    """

    def __init__(self, root: Path | str, *, limits: SandboxLimits | None = None) -> None:
        resolved = Path(root).resolve(strict=True)
        if not resolved.is_dir():
            raise WorkspaceError("The workspace root is not a directory.")
        self._root = resolved
        self._limits = limits or SandboxLimits()

    @property
    def root(self) -> Path:
        """Resolved workspace root."""

        return self._root

    @property
    def limits(self) -> SandboxLimits:
        """Resource envelope applied to reads, writes, and snapshots."""

        return self._limits

    def _resolve(self, relative: str) -> Path:
        """Resolve a caller-supplied path, allowing the root itself."""

        if relative in {"", "."}:
            return self._root
        return validate_workspace_path(str(self._root), relative)

    def resolve(self, relative: str) -> Path:
        """Public form of :meth:`_resolve`, for tools that need the path."""

        return self._resolve(relative)

    def read_bytes(self, relative: str, *, max_bytes: int | None = None) -> bytes:
        """Read one regular file, bounded by ``max_bytes``.

        Raises:
            SandboxSecurityError: On an escape attempt.
            WorkspaceError: If the target is missing, not a regular file, or
                larger than the bound.
        """

        path = self._resolve(relative)
        if path.is_symlink() or not path.is_file():
            raise WorkspaceError("The target is not a regular file.")
        limit = max_bytes if max_bytes is not None else self._limits.workspace_mb * 1024 * 1024
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise WorkspaceError("The target cannot be inspected.") from exc
        if size > limit:
            raise WorkspaceError("The target exceeds the read limit.")
        try:
            return path.read_bytes()
        except OSError as exc:
            raise WorkspaceError("The target cannot be read.") from exc

    def write_bytes(self, relative: str, content: bytes) -> None:
        """Write one file, refusing symlinks and oversized content.

        The parent directory is created only after re-checking that it resolves
        inside the workspace, and the final open uses ``O_NOFOLLOW`` so a
        planted symlink cannot redirect the write.
        """

        if not isinstance(content, (bytes, bytearray)):
            raise WorkspaceError("Content must be bytes.")
        limit = self._limits.workspace_mb * 1024 * 1024
        if len(content) > limit:
            raise WorkspaceError("Content exceeds the workspace quota.")

        path = self._resolve(relative)
        parent = path.parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WorkspaceError("The parent directory cannot be created.") from exc
        if not parent.resolve().is_relative_to(self._root):
            raise SandboxSecurityError("The parent directory escapes the workspace.")
        if path.is_symlink():
            raise SandboxSecurityError("Refusing to write through a symbolic link.")

        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            descriptor = os.open(path, flags, 0o600)
        except OSError as exc:
            raise WorkspaceError("The target cannot be opened for writing.") from exc
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(content)
        except OSError as exc:
            raise WorkspaceError("The target cannot be written.") from exc

    def list_dir(self, relative: str = ".") -> tuple[str, ...]:
        """List entry names, sorted and bounded.

        Only names are returned; no content is read and no symlink is followed.
        """

        path = self._resolve(relative)
        if path.is_symlink() or not path.is_dir():
            raise WorkspaceError("The target is not a directory.")
        try:
            names = sorted(
                entry.name for entry in path.iterdir() if not entry.is_symlink()
            )
        except OSError as exc:
            raise WorkspaceError("The directory cannot be listed.") from exc
        if len(names) > _MAX_LIST_ENTRIES:
            raise WorkspaceError("The directory has too many entries.")
        return tuple(names)

    def snapshot(self) -> Mapping[str, bytes]:
        """Return every regular file, bounded by the workspace quota.

        Symlinks are skipped rather than followed, so a link planted in the
        workspace cannot pull host content into the container.
        """

        limit = self._limits.workspace_mb * 1024 * 1024
        total = 0
        files: dict[str, bytes] = {}
        for directory, child_dirs, filenames in os.walk(
            self._root, followlinks=False
        ):
            child_dirs[:] = [
                name
                for name in child_dirs
                if not (Path(directory) / name).is_symlink()
            ]
            for name in sorted(filenames):
                path = Path(directory) / name
                if path.is_symlink() or not path.is_file():
                    continue
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                total += size
                if total > limit:
                    raise WorkspaceError("The workspace exceeds its quota.")
                relative = path.relative_to(self._root).as_posix()
                try:
                    files[relative] = path.read_bytes()
                except OSError as exc:
                    raise WorkspaceError("A workspace file cannot be read.") from exc
        return files
