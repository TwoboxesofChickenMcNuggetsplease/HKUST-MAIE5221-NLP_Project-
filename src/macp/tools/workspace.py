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
import functools
import hashlib
import os
import stat
import threading
import uuid
from _thread import RLock
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any
from weakref import WeakValueDictionary

from macp.sandbox.cancel import CancellationToken, is_cancelled
from macp.sandbox.policy import (
    SandboxLimits,
    SandboxSecurityError,
    validate_relative_path,
    validate_workspace_path,
)

__all__ = [
    "PrivateWorkspace",
    "WorkspaceError",
    "WorkspaceQuotaError",
    "WorkspaceRollbackError",
    "WorkspaceWriteCancelled",
]

_MAX_LIST_ENTRIES = 1000

#: Read chunk size. The total is bounded by the caller's limit; the chunk only
#: keeps a single allocation small.
_READ_CHUNK = 64 * 1024

# A reviewer can reopen an existing root through a different wrapper. Keep
# one live in-process lock per resolved root without retaining retired roots.
_ROOT_LOCKS: WeakValueDictionary[str, RLock] = WeakValueDictionary()
_ROOT_LOCKS_GUARD = threading.Lock()


class WorkspaceError(Exception):
    """A workspace operation failed for a non-security reason.

    Path escapes are reported as :class:`SandboxSecurityError`; this covers
    missing files, oversized content, and unavailable directories.
    """


class WorkspaceWriteCancelled(WorkspaceError):
    """A stop was observed before any destination file was changed."""


class WorkspaceQuotaError(WorkspaceError):
    """A read would exceed the caller's byte budget.

    Separate from :class:`WorkspaceError` so a directory walk can skip an entry
    that vanished without also skipping one that would blow the quota.
    """


class WorkspaceRollbackError(WorkspaceError):
    """A batch failed and one or more original destinations could not be restored."""


def _serialised(method: Callable[..., None]) -> Callable[..., None]:
    """Run a write with the workspace lock held.

    Quota accounting is a read-modify-write over the whole tree: the check and
    the write must be one critical section, or two concurrent writers both pass
    the same check. Writers and consistent readers share the resolved root lock.
    """

    @functools.wraps(method)
    def wrapper(self: PrivateWorkspace, *args: Any, **kwargs: Any) -> None:
        with self._write_lock:
            method(self, *args, **kwargs)

    return wrapper


class PrivateWorkspace:
    """A bounded, private directory with path-checked access.

    Args:
        root: Existing directory owned by the runtime. It must not be the
            repository root or a filesystem root.
        limits: Resource envelope; ``workspace_mb`` caps the snapshot and each
            written file.
    """

    def __init__(
        self,
        root: Path | str,
        *,
        limits: SandboxLimits | None = None,
        resource_ids: Mapping[str, str] | None = None,
    ) -> None:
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
        # Resource identifiers are host-owned values.  Callers may provide a
        # durable path-to-id mapping when the workspace is reconstructed; for
        # a short-lived private workspace we derive stable ids from the
        # resolved root and canonical path.  The mapping is deliberately kept
        # here rather than accepting ids from tool parameters.
        self._resource_ids: dict[str, str] = {}
        if resource_ids is not None:
            if not isinstance(resource_ids, Mapping):
                raise WorkspaceError("Resource ids must be a path mapping.")
            for relative, resource in resource_ids.items():
                if not isinstance(relative, str) or not isinstance(resource, str):
                    raise WorkspaceError("Resource ids must be string pairs.")
                try:
                    canonical = self._resolve(relative).relative_to(self._root).as_posix()
                except (SandboxSecurityError, OSError, RuntimeError) as exc:
                    raise WorkspaceError("A resource path is invalid.") from exc
                if not resource:
                    raise WorkspaceError("A resource id cannot be empty.")
                self._resource_ids[canonical] = resource

        key = os.path.normcase(os.fspath(resolved))
        with _ROOT_LOCKS_GUARD:
            lock = _ROOT_LOCKS.get(key)
            if lock is None:
                lock = _ROOT_LOCKS[key] = RLock()
            self._write_lock = lock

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

    def resource_id(self, relative: str) -> str:
        """Return the host-owned resource id for a workspace-relative path.

        Resource-scoped grants use typed ``ResourceId`` values while the
        model-facing file tools intentionally accept human-readable paths.
        This resolver is the bridge between those two representations.  The
        path is canonicalised through the same containment check used by file
        I/O before an id is returned, so aliases such as ``./main.py`` cannot
        produce a second authority token.

        The generated value has the UUID4-shaped form required by the domain
        contract but is deterministic for this resolved workspace.  A host
        that persists its own mapping can replace an entry in
        ``_resource_ids`` before issuing a grant.
        """

        path = self._resolve(relative)
        canonical = path.relative_to(self._root).as_posix()
        if canonical in {"", "."}:
            canonical = "."
        existing = self._resource_ids.get(canonical)
        if existing is not None:
            return existing
        digest = bytearray(
            hashlib.sha256(
                (str(self._root) + "\x00" + canonical).encode("utf-8")
            ).digest()[:16]
        )
        # Keep the textual shape compatible with ResourceId's strict UUID4
        # validator while retaining deterministic host ownership.
        digest[6] = (digest[6] & 0x0F) | 0x40
        digest[8] = (digest[8] & 0x3F) | 0x80
        value = uuid.UUID(bytes=bytes(digest)).hex
        resource = f"resource_{value}"
        self._resource_ids[canonical] = resource
        return resource

    # Explicit alias used by adapters that prefer a more descriptive name.
    resource_id_for_path = resource_id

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

    def _regular_file_stats(self) -> Iterator[os.stat_result]:
        """Inventory regular files without mistaking unreadable entries for absence."""

        def unreadable(error: OSError) -> None:
            raise WorkspaceError("The workspace directory cannot be enumerated.") from error

        for directory, _, filenames in os.walk(
            self._root, onerror=unreadable, followlinks=False
        ):
            for name in filenames:
                try:
                    info = (Path(directory) / name).lstat()
                except OSError as exc:
                    raise WorkspaceError("A workspace entry cannot be inspected.") from exc
                if stat.S_ISREG(info.st_mode):
                    yield info

    def usage_bytes(self) -> int:
        """Return the size of the regular files, or fail if inventory is incomplete."""
        return sum(info.st_size for info in self._regular_file_stats())

    def file_count(self) -> int:
        """Count the regular files, or fail if inventory is incomplete."""
        return sum(1 for _ in self._regular_file_stats())

    def reserve(self, relative: str, size: int) -> None:
        """Check that writing ``size`` bytes to ``relative`` fits the quota.

        Only meaningful as part of a critical section: the public write
        methods take the workspace lock around this check and the write, so
        a concurrent writer cannot pass the same check. Calling it on its own
        reserves nothing.

        The budget covers the whole tree, not one file: without this, 512 files
        of 64 MiB each all pass a per-file check. An overwrite only counts the
        difference, so re-writing a file does not double-count it.

        Raises:
            WorkspaceQuotaError: If the tree or the file count would exceed the
                limits.
            SandboxSecurityError: If the path escapes the workspace.
        """

        if size < 0:
            raise WorkspaceError("The size cannot be negative.")
        path = self._resolve(relative)
        quota = self._limits.workspace_mb * 1024 * 1024
        existing = 0
        try:
            info = path.lstat()
        except FileNotFoundError:
            info = None
        except OSError as exc:
            raise WorkspaceError("The destination cannot be inspected.") from exc
        if info is not None and stat.S_ISREG(info.st_mode):
            existing = info.st_size
        elif info is not None and stat.S_ISLNK(info.st_mode):
            raise SandboxSecurityError(
                "Refusing to write through a symbolic link.",
                requested_path=relative,
            )
        projected = self.usage_bytes() - existing + size
        if projected > quota:
            raise WorkspaceQuotaError("The workspace quota would be exceeded.")
        count = self.file_count()
        if info is None and count + 1 > self._limits.max_workspace_files:
            raise WorkspaceQuotaError("The workspace file limit would be exceeded.")

    @_serialised
    def write_bytes(
        self,
        relative: str,
        content: bytes,
        *,
        cancellation: CancellationToken | None = None,
    ) -> None:
        """Write one file, refusing symlinks and oversized content.

        The parent directory is created only after re-checking that it resolves
        inside the workspace, and the final open uses ``O_NOFOLLOW`` so a
        planted symlink cannot redirect the write.

        The quota is checked against the whole tree (see :meth:`reserve`) before
        the open, so a workspace cannot be grown past ``workspace_mb`` in total
        or past ``max_workspace_files`` entries. A cancellation during quota
        accounting or path preparation is observed before opening the target.
        """

        if not isinstance(content, (bytes, bytearray)):
            raise WorkspaceError("Content must be bytes.")
        limit = self._limits.workspace_mb * 1024 * 1024
        if len(content) > limit:
            raise WorkspaceQuotaError("Content exceeds the workspace quota.")
        self.reserve(relative, len(content))

        path = self._resolve(relative)
        parent = path.parent
        if is_cancelled(cancellation):
            raise WorkspaceWriteCancelled()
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
        if is_cancelled(cancellation):
            raise WorkspaceWriteCancelled()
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

    @_serialised
    def write_bytes_atomic(self, relative: str, content: bytes) -> None:
        """Write one file through a temporary sibling and an atomic rename.

        A direct ``O_TRUNC`` write destroys the previous content before the new
        content is known to be writable, so a failure halfway through leaves a
        truncated file. Writing to a fresh name and renaming publishes either
        the whole file or nothing.

        The rename replaces a symlink rather than following it, so a link
        planted at the destination cannot redirect the write.
        """

        self.write_bytes_atomic_batch({relative: content})

    @_serialised
    def write_bytes_atomic_batch(
        self,
        contents: Mapping[str, bytes],
        *,
        cancellation: CancellationToken | None = None,
        after_install: Callable[[], None] | None = None,
    ) -> None:
        """Publish a set of files as one host-side write-back transaction.

        Every destination and byte budget is checked before creating a
        directory, staging a file, or moving a destination. New bytes are
        staged in private siblings, then committed with atomic ``os.replace``
        calls. Existing destinations are moved to private backups so a failure
        in a later rename can restore all earlier files. A stop is checked after
        preflight and again before the first destination is changed.

        The optional trusted ``after_install`` hook runs under the root lock
        after every file is installed but before backups are discarded. If it
        raises, the filesystem batch rolls back. The hook must handle its own
        external effects and must not mutate the workspace.

        This is rollback-safe, not a multi-file atomic snapshot: an unlocked reader
        can observe a prefix of the batch while the individual renames run.
        Created parent directories may remain after a failed commit. If the OS
        refuses rollback, the original is retained at its private backup path
        rather than deleted; a successful commit can likewise leave a backup
        behind if its cleanup is refused.
        """

        if not isinstance(contents, Mapping):
            raise WorkspaceError("Artifact contents must be a mapping.")
        if not contents:
            return

        limit = self._limits.workspace_mb * 1024 * 1024
        total = 0
        replaced = 0
        new_files = 0
        targets: list[tuple[str, Path, bytes]] = []
        seen_paths: set[str] = set()
        for relative, raw in contents.items():
            if not isinstance(relative, str):
                raise WorkspaceError("Artifact destinations must be string paths.")
            if not isinstance(raw, (bytes, bytearray)):
                raise WorkspaceError("Content must be bytes.")
            data = bytes(raw)
            total += len(data)
            if total > limit:
                raise WorkspaceQuotaError("Returned artifacts exceed the workspace quota.")

            # Check the lexical path before resolving it. Resolving an internal
            # symlink would otherwise erase evidence that the caller selected
            # a link, and a dangling final symlink is still a link.
            segments = validate_relative_path(relative)
            current = self._root
            for index, segment in enumerate(segments):
                current = current / segment
                try:
                    mode = current.lstat().st_mode
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    raise WorkspaceError("The target cannot be inspected.") from exc
                if stat.S_ISLNK(mode):
                    raise SandboxSecurityError(
                        "Refusing to write through a symbolic link.",
                        requested_path=relative,
                    )
                if index < len(segments) - 1 and not stat.S_ISDIR(mode):
                    raise WorkspaceError("A parent path component is not a directory.")

            path = self._resolve(relative)
            if path == self._root:
                raise WorkspaceError("The workspace root is not a file destination.")
            # resolve(strict=False) canonicalises existing parents and handles
            # case aliases on case-insensitive hosts via normcase. Detect the
            # duplicate before any filesystem mutation, not just by the input
            # spelling (which can differ for the same destination).
            canonical = os.path.normcase(os.path.normpath(str(path)))
            if canonical in seen_paths:
                raise WorkspaceError("Artifact destinations must be unique paths.")
            seen_paths.add(canonical)

            try:
                info = path.lstat()
            except FileNotFoundError:
                info = None
            except OSError as exc:
                raise WorkspaceError("The target cannot be inspected.") from exc
            if info is not None and not stat.S_ISREG(info.st_mode):
                raise WorkspaceError("The target is not a regular file.")
            if info is None:
                new_files += 1
            else:
                # An overwrite only adds the difference, not a second copy.
                replaced += info.st_size
            parent = path.parent
            try:
                resolved_parent = parent.resolve(strict=False)
                if not resolved_parent.is_relative_to(self._root):
                    raise SandboxSecurityError("The parent directory escapes the workspace.")
            except (OSError, RuntimeError) as exc:
                raise WorkspaceError("The parent directory cannot be resolved.") from exc
            targets.append((relative, path, data))

        # A batch that fits on its own can still push the whole tree over its
        # budget, so the projection includes what the workspace already holds.
        # The root lock protects this projection through the entire commit.
        projected = self.usage_bytes() - replaced + total
        if projected > limit:
            raise WorkspaceQuotaError(
                "Returned artifacts would exceed the workspace quota."
            )
        if self.file_count() + new_files > self._limits.max_workspace_files:
            raise WorkspaceQuotaError(
                "Returned artifacts would exceed the workspace file limit."
            )

        # A destination cannot also be another destination's parent. Without
        # this check, staging `a` and `a/b` could turn one entry into a
        # directory and then move that directory aside as though it were a
        # file backup during commit.
        for _, path, _ in targets:
            for parent in path.parents:
                canonical_parent = os.path.normcase(os.path.normpath(str(parent)))
                if canonical_parent in seen_paths:
                    raise WorkspaceError(
                        "Artifact destinations cannot contain one another."
                    )
                if parent == self._root:
                    break

        # The quota scan and path checks can block; no mutation happened yet.
        if is_cancelled(cancellation):
            raise WorkspaceWriteCancelled()
        # Stable order makes commit and rollback deterministic.
        targets.sort(key=lambda item: item[0])
        staged: list[tuple[Path, Path, bytes]] = []
        transactions: list[dict[str, Path | bool | None]] = []

        def _temp(parent: Path, stem: str, suffix: str) -> tuple[Path, int]:
            for attempt in range(32):
                candidate = parent / f".{stem}.{os.getpid()}.{uuid.uuid4().hex}.{attempt}.{suffix}"
                try:
                    descriptor = os.open(
                        candidate,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL
                        | getattr(os, "O_NOFOLLOW", 0)
                        | getattr(os, "O_BINARY", 0),
                        0o600,
                    )
                except FileExistsError:
                    continue
                return candidate, descriptor
            raise WorkspaceError("A temporary file could not be created.")

        try:
            # Complete preflight above means an invalid later destination
            # cannot leave staged bytes or newly-created directories behind.
            # Directories are created only now, for otherwise valid targets.
            for _, path, _ in targets:
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    parent = path.parent
                    while parent != self._root:
                        if parent.is_symlink():
                            raise SandboxSecurityError(
                                "Refusing to write through a symbolic link."
                            )
                        parent = parent.parent
                    if not path.parent.resolve().is_relative_to(self._root):
                        raise SandboxSecurityError(
                            "The parent directory escapes the workspace."
                        )
                except SandboxSecurityError:
                    raise
                except (OSError, RuntimeError) as exc:
                    raise WorkspaceError(
                        "The parent directory cannot be created or resolved."
                    ) from exc

            # Materialise every new file before moving one destination.
            for _, path, data in targets:
                candidate, descriptor = _temp(path.parent, path.name, "macp")
                staged.append((candidate, path, data))
                try:
                    handle = os.fdopen(descriptor, "wb")
                    descriptor = -1
                    with handle:
                        handle.write(data)
                except OSError as exc:
                    raise WorkspaceError("A staged artifact cannot be written.") from exc
                finally:
                    if descriptor >= 0:
                        os.close(descriptor)

            # Staging can also take time. From this point on the commit either
            # succeeds or rolls back; a late stop cannot relabel a publication.
            if is_cancelled(cancellation):
                raise WorkspaceWriteCancelled()
            for candidate, path, _ in staged:
                backup: Path | None = None
                try:
                    path.lstat()
                    destination_exists = True
                except FileNotFoundError:
                    destination_exists = False
                if destination_exists:
                    backup, descriptor = _temp(path.parent, path.name, "bak")
                    os.close(descriptor)
                    try:
                        os.replace(path, backup)
                    except OSError:
                        backup.unlink(missing_ok=True)
                        raise
                transaction: dict[str, Path | bool | None] = {
                    "path": path,
                    "backup": backup,
                    "installed": False,
                }
                transactions.append(transaction)
                os.replace(candidate, path)
                transaction["installed"] = True
            if after_install is not None:
                after_install()
        except BaseException as exc:
            rollback_errors: list[OSError] = []
            for transaction in reversed(transactions):
                path = transaction["path"]
                backup = transaction["backup"]
                installed = transaction["installed"]
                assert isinstance(path, Path)
                assert backup is None or isinstance(backup, Path)
                assert isinstance(installed, bool)
                try:
                    if backup is not None:
                        # Replacing the new file directly with its backup is
                        # safer than unlink-then-restore on Windows: if restore
                        # fails, the backup remains intact at its private path.
                        os.replace(backup, path)
                    elif installed:
                        path.unlink(missing_ok=True)
                except OSError as rollback_exc:
                    rollback_errors.append(rollback_exc)

            for candidate, _, _ in staged:
                try:
                    candidate.unlink(missing_ok=True)
                except OSError as rollback_exc:
                    rollback_errors.append(rollback_exc)

            if rollback_errors:
                raise WorkspaceRollbackError(
                    "The artifact batch failed and rollback was incomplete; "
                    "original data remains in a private backup when available."
                ) from exc
            if isinstance(exc, (SandboxSecurityError, WorkspaceError)):
                raise
            if isinstance(exc, OSError):
                raise WorkspaceError("The artifact batch could not be committed.") from exc
            raise
        else:
            # Backup cleanup is deliberately post-commit and best-effort. A
            # cleanup failure must not roll back by deleting backups that may
            # already have been removed for earlier paths.
            for transaction in transactions:
                backup = transaction["backup"]
                assert backup is None or isinstance(backup, Path)
                if backup is None:
                    continue
                try:
                    backup.unlink(missing_ok=True)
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

    def snapshot(
        self, *, strict: bool = False, consistent: bool = False
    ) -> Mapping[str, bytes]:
        """Return every regular file, bounded by the workspace quota.

        Symlinks are skipped rather than followed, so a link planted in the
        workspace cannot pull host content into the container. Each file is
        read through a single descriptor with the remaining quota as its bound,
        so a file that grows after the directory walk still cannot push the
        snapshot past the quota.

        Args:
            strict: Require every directory to be enumerated and every regular
                file to be read for reviewer capture and verification.
                Staging uses the lenient default and skips unavailable entries.
            consistent: Hold the workspace write lock for the whole read. A
                batch publication is rollback-safe but not a multi-file atomic
                snapshot, so a reader without the lock can observe the first
                destination replaced while the second still holds its old
                bytes — and if a later rename fails, that half-applied state is
                rolled back after it has already been captured. Reviewer
                capture and verification use this; staging reads before any
                write in that workspace, so it does not need the lock.

        Raises:
            WorkspaceError: In strict mode, if traversal or a file read fails.
        """

        if consistent:
            with self._write_lock:
                return self._snapshot_tree(strict=strict)
        return self._snapshot_tree(strict=strict)

    def _snapshot_tree(self, *, strict: bool) -> Mapping[str, bytes]:
        """Read the tree; the caller decides whether the lock is held."""

        def raise_walk_error(error: OSError) -> None:
            raise WorkspaceError(
                "The workspace directory cannot be enumerated."
            ) from error

        limit = self._limits.workspace_mb * 1024 * 1024
        total = 0
        files: dict[str, bytes] = {}
        for directory, child_dirs, filenames in os.walk(
            self._root, onerror=raise_walk_error if strict else None, followlinks=False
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
                except WorkspaceError as exc:
                    if strict:
                        raise WorkspaceError(
                            f"The workspace entry {name!r} could not be read."
                        ) from exc
                    # A vanished or non-regular entry is not part of the tree.
                    continue
                total += len(content)
                relative = path.relative_to(self._root).as_posix()
                files[relative] = content
        return files
