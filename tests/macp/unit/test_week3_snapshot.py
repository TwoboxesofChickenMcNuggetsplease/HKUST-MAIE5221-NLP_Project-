"""Week-3 reviewer handoff: capture, transport, and verify a workspace snapshot.

The snapshot is the evidence a reviewer receives. These tests attack it the way
a reviewer would: edit the content behind a manifest, replay a manifest against
different files, send a path that would escape the target, and hand a snapshot
to a workspace that is too small or not empty.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from macp.sandbox.policy import SandboxLimits
from macp.tools.snapshot import (
    SNAPSHOT_VERSION,
    SnapshotError,
    WorkspaceSnapshot,
    capture,
    from_manifest,
)
from macp.tools.workspace import PrivateWorkspace, WorkspaceError


def _workspace(tmp_path: Path, name: str, **limits: Any) -> PrivateWorkspace:
    root = tmp_path / name
    root.mkdir()
    return PrivateWorkspace(root, limits=SandboxLimits(**limits))


# ---------------------------------------------------------------------------
# Capture and materialise.
# ---------------------------------------------------------------------------


def test_snapshot_round_trips_into_an_empty_workspace(tmp_path: Path) -> None:
    source = _workspace(tmp_path, "coder")
    source.write_bytes("main.py", b"print('hello')\n")
    source.write_bytes("notes/todo.txt", b"one\ntwo\n")

    snapshot = capture(source)
    target = _workspace(tmp_path, "reviewer")
    written = snapshot.materialize(target)

    assert written == 2
    assert target.read_bytes("main.py") == b"print('hello')\n"
    assert target.read_bytes("notes/todo.txt") == b"one\ntwo\n"
    assert snapshot.verify_against(target) == ()


def test_manifest_contains_no_file_content(tmp_path: Path) -> None:
    source = _workspace(tmp_path, "coder")
    source.write_bytes("secret.txt", b"top secret")

    payload = capture(source).manifest()

    assert set(payload) == {"version", "total_bytes", "digest", "entries"}
    assert payload["version"] == SNAPSHOT_VERSION
    assert "top secret" not in json.dumps(payload)


def test_manifest_rebuilds_the_same_snapshot(tmp_path: Path) -> None:
    source = _workspace(tmp_path, "coder")
    source.write_bytes("a.txt", b"aaa")
    source.write_bytes("b.txt", b"bbb")
    original = capture(source)

    rebuilt = from_manifest(original.manifest(), dict(original.files))

    assert rebuilt.digest == original.digest
    assert rebuilt.total_bytes == original.total_bytes
    assert rebuilt.paths == original.paths


def test_snapshot_content_is_immutable(tmp_path: Path) -> None:
    source = _workspace(tmp_path, "coder")
    source.write_bytes("a.txt", b"aaa")
    snapshot = capture(source)

    with pytest.raises(TypeError):
        snapshot.files["a.txt"] = b"changed"  # type: ignore[index]


# ---------------------------------------------------------------------------
# Tampering and drift.
# ---------------------------------------------------------------------------


def test_edited_content_cannot_be_smuggled_into_a_snapshot(tmp_path: Path) -> None:
    source = _workspace(tmp_path, "coder")
    source.write_bytes("a.txt", b"trusted")
    snapshot = capture(source)

    with pytest.raises(SnapshotError):
        WorkspaceSnapshot(
            entries=snapshot.entries,
            files={"a.txt": b"forged"},
            total_bytes=snapshot.total_bytes,
            digest=snapshot.digest,
        )


def test_digest_mismatch_is_rejected(tmp_path: Path) -> None:
    source = _workspace(tmp_path, "coder")
    source.write_bytes("a.txt", b"trusted")
    snapshot = capture(source)
    payload = snapshot.manifest()
    payload["digest"] = "0" * 64

    with pytest.raises(SnapshotError):
        from_manifest(payload, dict(snapshot.files))


@pytest.mark.parametrize(
    ("change", "marker"),
    [
        ("changed", "changed:a.txt"),
        ("missing", "missing:a.txt"),
        ("extra", "extra:b.txt"),
    ],
)
def test_drift_is_reported(tmp_path: Path, change: str, marker: str) -> None:
    source = _workspace(tmp_path, "coder")
    source.write_bytes("a.txt", b"aaa")
    snapshot = capture(source)

    if change == "changed":
        source.write_bytes("a.txt", b"bbb")
    elif change == "missing":
        (source.root / "a.txt").unlink()
    else:
        source.write_bytes("b.txt", b"bbb")

    assert marker in snapshot.verify_against(source)


def test_transporting_a_manifest_with_other_files_is_rejected(
    tmp_path: Path,
) -> None:
    source = _workspace(tmp_path, "coder")
    source.write_bytes("a.txt", b"aaa")
    snapshot = capture(source)

    with pytest.raises(SnapshotError):
        from_manifest(snapshot.manifest(), {"a.txt": b"aaa", "b.txt": b"bbb"})


# ---------------------------------------------------------------------------
# Malformed manifests.
# ---------------------------------------------------------------------------


def _manifest(tmp_path: Path) -> dict[str, Any]:
    source = _workspace(tmp_path, "coder")
    source.write_bytes("a.txt", b"aaa")
    return capture(source).manifest()


def test_manifest_must_be_a_mapping(tmp_path: Path) -> None:
    with pytest.raises(SnapshotError):
        from_manifest([], {})  # type: ignore[arg-type]


def test_manifest_rejects_unknown_fields(tmp_path: Path) -> None:
    payload = _manifest(tmp_path)
    payload["extra"] = True

    with pytest.raises(SnapshotError):
        from_manifest(payload, {"a.txt": b"aaa"})


def test_manifest_rejects_an_unsupported_version(tmp_path: Path) -> None:
    payload = _manifest(tmp_path)
    payload["version"] = 99

    with pytest.raises(SnapshotError):
        from_manifest(payload, {"a.txt": b"aaa"})


def test_manifest_rejects_traversal_paths(tmp_path: Path) -> None:
    payload = _manifest(tmp_path)
    payload["entries"][0]["path"] = "../escape.txt"

    with pytest.raises(SnapshotError):
        from_manifest(payload, {"../escape.txt": b"aaa"})


def test_manifest_rejects_duplicate_paths(tmp_path: Path) -> None:
    payload = _manifest(tmp_path)
    payload["entries"].append(dict(payload["entries"][0]))

    with pytest.raises(SnapshotError):
        from_manifest(payload, {"a.txt": b"aaa"})


def test_manifest_rejects_a_malformed_digest(tmp_path: Path) -> None:
    payload = _manifest(tmp_path)
    payload["entries"][0]["sha256"] = "NOTHEX" + "0" * 58

    with pytest.raises(SnapshotError):
        from_manifest(payload, {"a.txt": b"aaa"})


def test_manifest_rejects_a_negative_size(tmp_path: Path) -> None:
    payload = _manifest(tmp_path)
    payload["entries"][0]["size"] = -1

    with pytest.raises(SnapshotError):
        from_manifest(payload, {"a.txt": b"aaa"})


def test_manifest_rejects_a_boolean_version(tmp_path: Path) -> None:
    payload = _manifest(tmp_path)
    payload["version"] = True

    with pytest.raises(SnapshotError):
        from_manifest(payload, {"a.txt": b"aaa"})


# ---------------------------------------------------------------------------
# Target constraints.
# ---------------------------------------------------------------------------


def test_non_empty_target_is_refused(tmp_path: Path) -> None:
    source = _workspace(tmp_path, "coder")
    source.write_bytes("a.txt", b"aaa")
    target = _workspace(tmp_path, "reviewer")
    target.write_bytes("stale.txt", b"left over")

    with pytest.raises(SnapshotError):
        capture(source).materialize(target)


def test_oversized_snapshot_is_refused_before_writing(tmp_path: Path) -> None:
    source = _workspace(tmp_path, "coder", workspace_mb=4)
    source.write_bytes("big.bin", b"x" * (2 * 1024 * 1024))
    target = _workspace(tmp_path, "reviewer", workspace_mb=1)

    with pytest.raises(SnapshotError):
        capture(source).materialize(target)

    assert target.file_count() == 0


def test_target_file_limit_is_enforced(tmp_path: Path) -> None:
    source = _workspace(tmp_path, "coder")
    for index in range(4):
        source.write_bytes(f"f{index}.txt", b"x")
    target = _workspace(tmp_path, "reviewer", max_workspace_files=2)

    with pytest.raises(SnapshotError):
        capture(source).materialize(target)

    assert target.file_count() == 0


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need a privilege")
def test_symlinks_never_enter_a_snapshot(tmp_path: Path) -> None:
    source = _workspace(tmp_path, "coder")
    source.write_bytes("real.txt", b"real")
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"secret")
    (source.root / "link.txt").symlink_to(outside)

    snapshot = capture(source)

    assert snapshot.paths == ("real.txt",)
    assert b"secret" not in b"".join(snapshot.files.values())


def test_manifest_rejects_a_surrogate_path(tmp_path: Path) -> None:
    """A path that cannot be encoded must not reach a filesystem call."""

    payload = _manifest(tmp_path)
    payload["entries"][0]["path"] = "\ud800bad.txt"

    with pytest.raises(SnapshotError):
        from_manifest(payload, {"\ud800bad.txt": b"aaa"})


def test_capture_refuses_an_unreadable_regular_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A candidate missing one file must not become a valid-looking snapshot.

    ``PrivateWorkspace.snapshot`` skips a file it cannot read, which is right
    for staging (the entry simply is not part of the input) and wrong for a
    reviewer candidate: the snapshot and a later verification would both drop
    the same file and agree, so an incomplete candidate would verify as exact.
    """

    source = _workspace(tmp_path, "coder")
    source.write_bytes("a.py", b"a")
    source.write_bytes("b.py", b"b")

    original = PrivateWorkspace._read_descriptor

    def flaky(path: Path, limit: int, *, truncate: bool = False) -> bytes:
        if path.name == "b.py":
            raise WorkspaceError("simulated read failure")
        return original(path, limit, truncate=truncate)

    monkeypatch.setattr(
        PrivateWorkspace, "_read_descriptor", staticmethod(flaky)
    )

    with pytest.raises(SnapshotError):
        capture(source)


def test_unreadable_directory_prevents_capture_and_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _workspace(tmp_path, "coder")
    source.write_bytes("visible.txt", b"visible")
    snapshot = capture(source)
    source.write_bytes("nested/extra.txt", b"extra")
    blocked = source.root / "nested"
    scandir = os.scandir

    def scan(path):
        if path in (blocked, str(blocked)):
            raise PermissionError("Directory unavailable.")
        return scandir(path)

    monkeypatch.setattr(os, "scandir", scan)
    assert source.snapshot() == {"visible.txt": b"visible"}
    with pytest.raises(SnapshotError, match="cannot be captured"):
        capture(source)
    assert snapshot.verify_against(source) == ("unreadable:<workspace>",)


def test_verify_reports_an_unreadable_tree_instead_of_no_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _workspace(tmp_path, "coder")
    source.write_bytes("a.py", b"a")
    snapshot = capture(source)

    def broken(path: Path, limit: int, *, truncate: bool = False) -> bytes:
        raise WorkspaceError("simulated read failure")

    monkeypatch.setattr(
        PrivateWorkspace, "_read_descriptor", staticmethod(broken)
    )

    assert snapshot.verify_against(source) == ("unreadable:<workspace>",)


def test_materialize_refuses_a_target_with_an_unreadable_inventory(tmp_path, monkeypatch) -> None:
    source = _workspace(tmp_path, "coder")
    source.write_bytes("a.txt", b"content")
    snapshot = capture(source)
    target = _workspace(tmp_path, "reviewer")

    def unreadable():
        raise WorkspaceError("Target inventory unavailable.")

    monkeypatch.setattr(target, "file_count", unreadable)
    with pytest.raises(SnapshotError, match="inventory cannot be verified"):
        snapshot.materialize(target)
    assert list(target.root.iterdir()) == []


def test_capture_from_another_instance_waits_for_a_batch_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reviewer's case: capture lands between two renames, then the batch fails.

    ``write_bytes_atomic_batch`` is rollback-safe but not a multi-file atomic
    snapshot. After the first ``os.replace`` the tree holds new bytes for one
    destination and old bytes for the other; if a later rename fails, that
    half-applied state is rolled back. A capture taken in that window would keep
    the uncommitted state forever, so capture must wait for the batch.
    """

    workspace = _workspace(tmp_path, "coder")
    workspace.write_bytes("a.txt", b"old-a")
    workspace.write_bytes("b.txt", b"old-b")
    reopened = PrivateWorkspace(workspace.root, limits=workspace.limits)
    half_committed = threading.Event()
    allow_failure = threading.Event()
    real_replace = os.replace

    def replace(src, dst, *args, **kwargs):
        source = Path(src).name
        target = Path(dst).name
        # Fail while installing the *second* destination, after the first has
        # already been replaced: exactly the half-committed tree.
        if target == "b.txt" and ".macp" in source:
            half_committed.set()
            assert allow_failure.wait(5)
            raise OSError("simulated rename failure")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)

    outcome: dict[str, object] = {}

    def publish() -> None:
        try:
            workspace.write_bytes_atomic_batch({"a.txt": b"new-a", "b.txt": b"new-b"})
        except Exception as exc:  # noqa: BLE001 - the test asserts the rollback
            outcome["error"] = exc

    writer = threading.Thread(target=publish, daemon=True)
    writer.start()
    assert half_committed.wait(5), "the batch never reached the second rename"

    captured: dict[str, object] = {}

    def take() -> None:
        try:
            captured["snapshot"] = capture(reopened)
        except Exception as exc:  # noqa: BLE001 - reported below
            captured["error"] = exc

    reader = threading.Thread(target=take, daemon=True)
    reader.start()
    reader.join(0.4)
    assert reader.is_alive(), "capture returned a half-applied tree"

    allow_failure.set()
    writer.join(5)
    reader.join(5)

    assert "error" in outcome, "the batch was expected to fail and roll back"
    snapshot = captured.get("snapshot")
    assert snapshot is not None, captured.get("error")
    assert snapshot.content("a.txt") == b"old-a"
    assert snapshot.content("b.txt") == b"old-b"
    assert {entry.path for entry in snapshot.entries} == {"a.txt", "b.txt"}
    assert workspace.read_bytes("a.txt") == b"old-a"


def test_transported_content_must_be_bytes_not_an_integer_list(
    tmp_path: Path,
) -> None:
    """``bytes([1, 2, 3])`` must not pose as the matching file content.

    Converting before validating accepts any iterable of small integers; the
    immutable copy then exists and the entry hash agrees, so nothing downstream
    can tell it apart from a genuine byte string.
    """

    source = _workspace(tmp_path, "coder")
    source.write_bytes("a.txt", b"\x01\x02\x03")
    snapshot = capture(source)

    with pytest.raises(SnapshotError):
        from_manifest(snapshot.manifest(), {"a.txt": [1, 2, 3]})
