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

import errno
import os
import stat
from collections.abc import Mapping
from pathlib import Path

from macp.sandbox.policy import (
    SandboxLimits,
    SandboxSecurityError,
    validate_workspace_path,
)

__all__ = ["PrivateWorkspace", "WorkspaceError", "WorkspaceQuotaError"]

_MAX_LIST_ENTRIES = 1000

#: Read chunk size. The total is bounded by the caller's limit; the chunk only
#: keeps a single allocation small.
_READ_CHUNK = 64 * 1024


class WorkspaceError(Exception):
    """A workspace operation failed for a non-security reason.

    Path escapes are reported as :class:`SandboxSecurityError`; this covers
    missing files, oversized content, and unavailable directories.
    """


class WorkspaceQuotaError(WorkspaceError):
    """A read would exceed the caller's byte budget.

    Separate from :class:`WorkspaceError` so a directory walk can skip an entry
    that vanished without also skipping one that would blow the quota.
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
        try:
            resolved = Path(root).resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            # RuntimeError covers a symlink loop; both are configuration
            # problems, not security events, so they use the same error type.
            raise WorkspaceError("The workspace root cannot be resolved.") from exc
        if not resolved.is_dir():
            raise WorkspaceError("The workspace root is not a directory.")
        # ``validate_workspace_path`` already refuses a filesystem root, but the
        # workspace is constructed directly here, so the same invariant is
        # enforced again: a root of ``/`` or ``C:\\`` would make every path a
        # descendant and disable containment entirely.
        if resolved == Path(resolved.anchor):
            raise WorkspaceError("The workspace root cannot be a filesystem root.")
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

    def read_bytes(
        self,
        relative: str,
        *,
        max_bytes: int | None = None,
        truncate: bool = False,
    ) -> bytes:
        """Read one regular file, bounded by ``max_bytes``.

        The read opens the target once with ``O_NOFOLLOW`` and inspects the
        returned descriptor, so the size and file-type decisions apply to the
        object that is actually read. Calling ``is_file()``/``stat()`` and then
        ``read_bytes()`` would let a replacement between the two calls redirect
        the read.

        Args:
            relative: Workspace-relative path.
            max_bytes: Byte budget. Defaults to the workspace quota.
            truncate: When true, a larger file yields its first ``max_bytes``
                bytes instead of a quota failure. Used by ``file.read``, which
                is explicitly a preview of a bounded prefix.

        Raises:
            SandboxSecurityError: On an escape attempt or a symbolic link.
            WorkspaceError: If the target is missing, not a regular file, or
                larger than the bound when ``truncate`` is false.
        """

        path = self._resolve(relative)
        if max_bytes is not None and max_bytes <= 0:
            raise WorkspaceError("The read limit must be positive.")
        limit = (
            max_bytes
            if max_bytes is not None
            else self._limits.workspace_mb * 1024 * 1024
        )
        return self._read_descriptor(path, limit, truncate=truncate)

    @staticmethod
    def _read_descriptor(path: Path, limit: int, *, truncate: bool = False) -> bytes:
        """Read ``path`` through one descriptor, never exceeding ``limit`` bytes."""

        flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        if hasattr(os, "O_NONBLOCK"):
            # Ignored for regular files, but stops a FIFO planted in the
            # workspace from blocking the host while it is opened.
            flags |= os.O_NONBLOCK
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            if isinstance(exc, (NotADirectoryError, IsADirectoryError)):
                raise WorkspaceError("The target is not a regular file.") from exc
            if getattr(exc, "errno", None) == errno.ELOOP or path.is_symlink():
                raise SandboxSecurityError(
                    "Refusing to read through a symbolic link.",
                    requested_path=path.name,
                ) from exc
            raise WorkspaceError("The target cannot be opened for reading.") from exc
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                raise WorkspaceError("The target is not a regular file.")
            if info.st_size > limit and not truncate:
                raise WorkspaceQuotaError("The target exceeds the read limit.")
            chunks: list[bytes] = []
            total = 0
            while total < limit:
                want = min(_READ_CHUNK, limit - total)
                chunk = os.read(descriptor, want)
                if not chunk:
                    break
                total += len(chunk)
                chunks.append(chunk)
            return b"".join(chunks)
        except OSError as exc:
            raise WorkspaceError("The target cannot be read.") from exc
        finally:
            os.close(descriptor)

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
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        if hasattr(os, "O_NONBLOCK"):
            # Ignored for regular files, but stops a FIFO planted in the
            # workspace from blocking the host while it is opened for writing.
            flags |= os.O_NONBLOCK
        try:
            descriptor = os.open(path, flags, 0o600)
        except OSError as exc:
            if getattr(exc, "errno", None) == errno.ELOOP or path.is_symlink():
                raise SandboxSecurityError(
                    "Refusing to write through a symbolic link.",
                    requested_path=relative,
                ) from exc
            raise WorkspaceError("The target cannot be opened for writing.") from exc
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise SandboxSecurityError(
                    "Refusing to write to a non-regular file.",
                    requested_path=relative,
                )
            with os.fdopen(descriptor, "wb") as handle:
                descriptor = -1
                handle.write(content)
        except OSError as exc:
            raise WorkspaceError("The target cannot be written.") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    def write_bytes_atomic(self, relative: str, content: bytes) -> None:
        """Write one file through a temporary sibling and an atomic rename.

        A direct ``O_TRUNC`` write destroys the previous content before the new
        content is known to be writable, so a failure halfway through leaves a
        truncated file. Writing to a fresh name and renaming publishes either
        the whole file or nothing.

        The rename replaces a symlink rather than following it, so a link
        planted at the destination cannot redirect the write.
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
        if path.is_dir():
            raise WorkspaceError("The target is a directory.")

        descriptor = -1
        temporary: Path | None = None
        try:
            for attempt in range(8):
                candidate = parent / f".{path.name}.{os.getpid()}.{attempt}.macp"
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                if hasattr(os, "O_NOFOLLOW"):
                    flags |= os.O_NOFOLLOW
                if hasattr(os, "O_BINARY"):
                    flags |= os.O_BINARY
                try:
                    descriptor = os.open(candidate, flags, 0o600)
                except FileExistsError:
                    continue
                temporary = candidate
                break
            else:  # pragma: no cover - eight collisions is a broken workspace
                raise WorkspaceError("A temporary file could not be created.")
            with os.fdopen(descriptor, "wb") as handle:
                descriptor = -1
                handle.write(content)
            os.replace(temporary, path)
            temporary = None
        except OSError as exc:
            raise WorkspaceError("The target cannot be written.") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            if temporary is not None:
                try:
                    temporary.unlink()
                except OSError:
                    pass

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
        workspace cannot pull host content into the container. Each file is
        read through a single descriptor with the remaining quota as its bound,
        so a file that grows after the directory walk still cannot push the
        snapshot past the quota.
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
                if path.is_symlink():
                    continue
                remaining = limit - total
                if remaining <= 0:
                    raise WorkspaceError("The workspace exceeds its quota.")
                try:
                    content = self._read_descriptor(path, remaining)
                except WorkspaceQuotaError:
                    raise
                except WorkspaceError:
                    # A vanished or non-regular entry is not part of the tree.
                    continue
                total += len(content)
                relative = path.relative_to(self._root).as_posix()
                files[relative] = content
        return files
