"""Tamper-evident workspace snapshots for reviewer handoff.

A snapshot is what one worker hands to another: the reviewer must be able to
prove that the tree it receives is byte-identical to the tree the coder
produced, and that neither side quietly added, dropped, or edited a file.

The design keeps three things separate:

* **Content** — ``files`` maps a workspace-relative POSIX path to bytes.
* **Manifest** — the ordered ``(path, size, sha256)`` list plus a digest over
  that list. It is the only part that is safe to log or persist.
* **Verification** — :meth:`WorkspaceSnapshot.verify_against` re-reads a
  workspace and reports drift; :func:`from_manifest` rebuilds a snapshot from a
  transported manifest and must reproduce exactly the same digest.

Everything fails closed. A malformed manifest, a duplicate path, a digest
mismatch, a path that could escape the target workspace, or a snapshot larger
than the receiver's quota is refused with :class:`SnapshotError`; nothing is
written before the whole snapshot has been validated.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from macp.tools.workspace import (
    PrivateWorkspace,
    WorkspaceError,
    WorkspaceQuotaError,
)

__all__ = [
    "SNAPSHOT_VERSION",
    "SnapshotEntry",
    "SnapshotError",
    "WorkspaceSnapshot",
    "capture",
    "from_manifest",
]

#: Bumped only when the manifest shape changes in a way old readers cannot
#: interpret. Readers reject an unknown version rather than guessing.
SNAPSHOT_VERSION = 1

_MAX_PATH_LENGTH = 256
_HEX = frozenset("0123456789abcdef")


class SnapshotError(Exception):
    """A snapshot is malformed, inconsistent, or does not fit the target."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _check_path(path: Any) -> str:
    """Validate one workspace-relative path, returning it unchanged."""

    if not isinstance(path, str) or not path:
        raise SnapshotError("A snapshot path must be a non-empty string.")
    if len(path) > _MAX_PATH_LENGTH:
        raise SnapshotError("A snapshot path is too long.")
    if path != path.strip() or path.startswith("/"):
        raise SnapshotError("A snapshot path must be relative and unpadded.")
    if "\\" in path or ":" in path:
        raise SnapshotError("A snapshot path must use POSIX separators only.")
    if any(ord(char) < 32 or ord(char) == 127 for char in path):
        raise SnapshotError("A snapshot path contains a control character.")
    try:
        # A file name can carry an unpaired surrogate (an undecodable byte on
        # POSIX). Such a name cannot be encoded back to a filesystem call, so it
        # is rejected here rather than raising UnicodeEncodeError from ``open``
        # halfway through a transfer.
        path.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise SnapshotError("A snapshot path is not valid UTF-8 text.") from exc
    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise SnapshotError("A snapshot path must be canonical.")
    return path


@dataclass(frozen=True, slots=True)
class SnapshotEntry:
    """One file in a snapshot, identified by size and content digest."""

    path: str
    size: int
    sha256: str

    def __post_init__(self) -> None:
        _check_path(self.path)
        if not isinstance(self.size, int) or isinstance(self.size, bool):
            raise SnapshotError("A snapshot size must be an integer.")
        if self.size < 0:
            raise SnapshotError("A snapshot size cannot be negative.")
        digest = self.sha256
        if not isinstance(digest, str) or len(digest) != 64:
            raise SnapshotError("A snapshot digest must be 64 hex characters.")
        if not set(digest) <= _HEX:
            raise SnapshotError("A snapshot digest must be lowercase hex.")


def _manifest_digest(entries: tuple[SnapshotEntry, ...]) -> str:
    """Digest over the sorted manifest, independent of mapping order."""

    accumulator = hashlib.sha256()
    for entry in sorted(entries, key=lambda item: item.path):
        accumulator.update(entry.path.encode("utf-8", "surrogatepass"))
        accumulator.update(b"\x00")
        accumulator.update(str(entry.size).encode("ascii"))
        accumulator.update(b"\x00")
        accumulator.update(entry.sha256.encode("ascii"))
        accumulator.update(b"\n")
    return accumulator.hexdigest()


@dataclass(frozen=True, slots=True)
class WorkspaceSnapshot:
    """An immutable, self-consistent capture of one workspace.

    Construction re-verifies every claim: each entry must match the content it
    names, the total must equal the sum of the sizes, and the digest must match
    the manifest. A snapshot therefore cannot be edited by mutating one field;
    an inconsistent one cannot exist.
    """

    entries: tuple[SnapshotEntry, ...]
    files: Mapping[str, bytes]
    total_bytes: int
    digest: str

    def __post_init__(self) -> None:
        if not isinstance(self.entries, (tuple, list)):
            raise SnapshotError("Snapshot entries must be a sequence.")
        if not isinstance(self.entries, tuple):
            object.__setattr__(self, "entries", tuple(self.entries))
        if not isinstance(self.total_bytes, int) or isinstance(self.total_bytes, bool):
            raise SnapshotError("The snapshot total must be an integer.")
        if not isinstance(self.files, Mapping):
            raise SnapshotError("Snapshot files must be a mapping.")
        if len({entry.path for entry in self.entries}) != len(self.entries):
            raise SnapshotError("A snapshot cannot contain a duplicate path.")
        if len(self.entries) != len(self.files):
            raise SnapshotError("Snapshot entries and files disagree in length.")
        total = 0
        for entry in self.entries:
            content = self.files.get(entry.path)
            if not isinstance(content, (bytes, bytearray)):
                raise SnapshotError("Snapshot content must be bytes.")
            if len(content) != entry.size:
                raise SnapshotError("A snapshot size does not match its content.")
            if _sha256(bytes(content)) != entry.sha256:
                raise SnapshotError("A snapshot digest does not match its content.")
            total += entry.size
        if total != self.total_bytes:
            raise SnapshotError("The snapshot total does not match its entries.")
        if _manifest_digest(self.entries) != self.digest:
            raise SnapshotError("The snapshot manifest digest is inconsistent.")
        # Freeze the content so a caller cannot edit bytes after validation.
        object.__setattr__(
            self, "files", MappingProxyType({k: bytes(v) for k, v in self.files.items()})
        )

    @property
    def paths(self) -> tuple[str, ...]:
        """Entry paths in manifest order."""

        return tuple(entry.path for entry in self.entries)

    def content(self, path: str) -> bytes:
        """Return one file's content, or raise :class:`SnapshotError`."""

        try:
            return self.files[path]
        except KeyError as exc:
            raise SnapshotError(f"The snapshot has no entry {path!r}.") from exc

    def manifest(self) -> dict[str, Any]:
        """JSON-safe manifest. Contains no file content."""

        return {
            "version": SNAPSHOT_VERSION,
            "total_bytes": self.total_bytes,
            "digest": self.digest,
            "entries": [
                {"path": entry.path, "size": entry.size, "sha256": entry.sha256}
                for entry in sorted(self.entries, key=lambda item: item.path)
            ],
        }

    def verify_against(self, workspace: PrivateWorkspace) -> tuple[str, ...]:
        """Report differences between this snapshot and ``workspace``.

        Returns a sorted tuple of ``"missing:<path>"``, ``"changed:<path>"`` and
        ``"extra:<path>"`` markers. An empty tuple means the workspace is exactly
        the snapshot. The workspace is treated as untrusted input: an unreadable
        tree is reported as a difference, not raised.
        """

        try:
            # The same strict read as capture: if the tree cannot be read in
            # full, the answer is "unreadable", never "no drift".
            current = workspace.snapshot(strict=True, consistent=True)
        except (WorkspaceError, WorkspaceQuotaError):
            return ("unreadable:<workspace>",)

        problems: list[str] = []
        known = {entry.path: entry for entry in self.entries}
        for path, entry in known.items():
            content = current.get(path)
            if content is None:
                problems.append(f"missing:{path}")
                continue
            if len(content) != entry.size or _sha256(content) != entry.sha256:
                problems.append(f"changed:{path}")
        for path in current:
            if path not in known:
                problems.append(f"extra:{path}")
        return tuple(sorted(problems))

    def materialize(
        self, target: PrivateWorkspace, *, overwrite: bool = False
    ) -> int:
        """Write the snapshot into ``target`` and verify the result.

        The target must fit the snapshot: its quota and file limit are checked
        before the first write, and by default it must be empty, because a
        reviewer workspace that already holds files makes "identical to the
        coder's tree" impossible to state.

        Returns:
            The number of files written.

        Raises:
            SnapshotError: If the target cannot hold the snapshot, is not empty,
                or the written tree does not verify.

        A failure while writing leaves the target partially populated; the
        caller must discard it, because a partially transferred tree is not a
        reviewer workspace. The final verification exists so a silently
        truncated transfer is a failure rather than a plausible-looking tree.
        """

        quota = target.limits.workspace_mb * 1024 * 1024
        if self.total_bytes > quota:
            raise SnapshotError("The snapshot exceeds the target workspace quota.")
        if len(self.entries) > target.limits.max_workspace_files:
            raise SnapshotError("The snapshot exceeds the target file limit.")
        if not overwrite:
            try:
                existing = target.file_count()
            except WorkspaceError as exc:
                raise SnapshotError("The target inventory cannot be verified.") from exc
            if existing:
                raise SnapshotError(
                    f"The target workspace is not empty ({existing} files)."
                )

        for entry in self.entries:
            try:
                target.write_bytes(entry.path, self.content(entry.path))
            except (WorkspaceError, WorkspaceQuotaError) as exc:
                raise SnapshotError(
                    f"The snapshot could not be written at {entry.path!r}."
                ) from exc

        drift = self.verify_against(target)
        if drift:
            raise SnapshotError(f"The written snapshot does not verify: {drift[0]}")
        return len(self.entries)


def capture(workspace: PrivateWorkspace) -> WorkspaceSnapshot:
    """Capture ``workspace`` into an immutable snapshot.

    Raises:
        SnapshotError: If the tree cannot be read, contains too many files, or
            contains a path the manifest cannot represent.
    """

    # Strict: a candidate that silently dropped an unreadable file would
    # compare equal to itself later and look exact.
    try:
        files = workspace.snapshot(strict=True, consistent=True)
    except WorkspaceQuotaError as exc:
        raise SnapshotError("The workspace exceeds its quota.") from exc
    except WorkspaceError as exc:
        raise SnapshotError("The workspace cannot be captured.") from exc

    if len(files) > workspace.limits.max_workspace_files:
        raise SnapshotError("The workspace has too many files to snapshot.")

    entries: list[SnapshotEntry] = []
    content: dict[str, bytes] = {}
    for path in sorted(files):
        safe = _check_path(path)
        data = bytes(files[path])
        entries.append(SnapshotEntry(path=safe, size=len(data), sha256=_sha256(data)))
        content[safe] = data

    frozen = tuple(entries)
    return WorkspaceSnapshot(
        entries=frozen,
        files=content,
        total_bytes=sum(entry.size for entry in frozen),
        digest=_manifest_digest(frozen),
    )


def _require(mapping: Mapping[str, Any], key: str, expected: type | tuple[type, ...]) -> Any:
    if key not in mapping:
        raise SnapshotError(f"The manifest is missing {key!r}.")
    value = mapping[key]
    if not isinstance(value, expected):
        raise SnapshotError(f"The manifest field {key!r} has the wrong type.")
    return value


def from_manifest(
    payload: Mapping[str, Any], files: Mapping[str, bytes]
) -> WorkspaceSnapshot:
    """Rebuild a snapshot from a transported manifest and its content.

    This is the receiving half of a handoff: the sender transports
    ``manifest()`` plus the files, and this function proves they belong
    together. A caller must not read the files without this check, because the
    manifest is the only thing that says what the files are supposed to be.
    """

    if not isinstance(payload, Mapping):
        raise SnapshotError("The manifest must be a mapping.")
    allowed = {"version", "total_bytes", "digest", "entries"}
    extra = set(payload) - allowed
    if extra:
        raise SnapshotError("The manifest has unknown fields.")
    version = _require(payload, "version", int)
    if isinstance(version, bool) or version != SNAPSHOT_VERSION:
        raise SnapshotError("The manifest version is not supported.")
    total_bytes = _require(payload, "total_bytes", int)
    if isinstance(total_bytes, bool) or total_bytes < 0:
        raise SnapshotError("The manifest total is invalid.")
    digest = _require(payload, "digest", str)
    raw_entries = _require(payload, "entries", (list, tuple))
    if not isinstance(files, Mapping):
        raise SnapshotError("The snapshot content must be a mapping.")

    entries: list[SnapshotEntry] = []
    seen: set[str] = set()
    for item in raw_entries:
        if not isinstance(item, Mapping):
            raise SnapshotError("A manifest entry must be a mapping.")
        if set(item) != {"path", "size", "sha256"}:
            raise SnapshotError("A manifest entry has unexpected fields.")
        path = _check_path(item["path"])
        if path in seen:
            raise SnapshotError("The manifest contains a duplicate path.")
        seen.add(path)
        entries.append(
            SnapshotEntry(path=path, size=item["size"], sha256=item["sha256"])
        )

    if len(entries) != len(files):
        raise SnapshotError("The manifest and the transported files disagree.")
    if set(files) != seen:
        raise SnapshotError("The transported files do not match the manifest.")

    frozen = tuple(sorted(entries, key=lambda entry: entry.path))
    # Validate before copying: ``bytes([1, 2, 3])`` succeeds, so converting
    # first would let a list of integers pose as the matching file content and
    # only be rejected (if at all) after the immutable copy existed.
    checked: dict[str, bytes] = {}
    for path in seen:
        raw = files[path]
        if not isinstance(raw, (bytes, bytearray)):
            raise SnapshotError("The transported snapshot content must be bytes.")
        checked[path] = bytes(raw)
    return WorkspaceSnapshot(
        entries=frozen,
        files=checked,
        total_bytes=total_bytes,
        digest=digest,
    )
