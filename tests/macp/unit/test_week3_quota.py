"""Week-3 workspace quota: the budget covers the tree, not one file.

The week-2 code capped a single write at ``workspace_mb``, so 512 files of that
size each passed. These tests pin the aggregate rules and the file-count rule,
and check that a rewrite does not double-count an existing file.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from macp.sandbox.policy import SandboxLimits
from macp.tools.broker import ToolBroker
from macp.tools.file_tools import register_file_tools
from macp.tools.registry import ToolRegistry
from macp.tools.workspace import PrivateWorkspace, WorkspaceError, WorkspaceQuotaError

OPERATION_ID = "operation_" + "e" * 64
_ONE_MIB = 1024 * 1024


def _workspace(tmp_path: Path, **limits: Any) -> PrivateWorkspace:
    root = tmp_path / "ws"
    root.mkdir()
    return PrivateWorkspace(root, limits=SandboxLimits(**limits))


def test_total_quota_spans_multiple_files(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path, workspace_mb=1)

    workspace.write_bytes("a.bin", b"a" * 400_000)
    workspace.write_bytes("b.bin", b"b" * 400_000)

    with pytest.raises(WorkspaceQuotaError):
        workspace.write_bytes("c.bin", b"c" * 400_000)

    assert workspace.usage_bytes() == 800_000


def test_a_batch_that_fits_alone_can_still_exceed_the_tree_budget(
    tmp_path: Path,
) -> None:
    """Publication is a batch write, so it needs the whole-tree projection.

    Without it, a job returning a batch smaller than the quota could push a
    nearly-full workspace past ``workspace_mb``.
    """

    workspace = _workspace(tmp_path, workspace_mb=1)
    workspace.write_bytes("already.bin", b"a" * 600_000)

    with pytest.raises(WorkspaceQuotaError):
        workspace.write_bytes_atomic_batch({"out.bin": b"b" * 600_000})

    assert not (workspace.root / "out.bin").exists()
    assert workspace.usage_bytes() == 600_000


def test_a_batch_cannot_exceed_the_file_limit(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path, max_workspace_files=2)
    workspace.write_bytes("a.bin", b"a")

    with pytest.raises(WorkspaceQuotaError):
        workspace.write_bytes_atomic_batch({"b.bin": b"b", "c.bin": b"c"})

    assert not (workspace.root / "b.bin").exists()
    assert not (workspace.root / "c.bin").exists()


def test_files_in_subdirectories_count_towards_the_quota(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path, workspace_mb=1)

    workspace.write_bytes("deep/nested/a.bin", b"a" * 600_000)

    with pytest.raises(WorkspaceQuotaError):
        workspace.write_bytes("b.bin", b"b" * 600_000)


def test_overwriting_a_file_does_not_double_count(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path, workspace_mb=1)
    workspace.write_bytes("a.bin", b"a" * 600_000)

    workspace.write_bytes("a.bin", b"b" * 600_000)

    assert workspace.usage_bytes() == 600_000
    assert workspace.read_bytes("a.bin") == b"b" * 600_000


def test_a_single_oversized_file_is_refused(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path, workspace_mb=1)

    with pytest.raises(WorkspaceError):
        workspace.write_bytes("a.bin", b"a" * (_ONE_MIB + 1))


def test_file_count_limit_is_enforced(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path, max_workspace_files=3)

    for index in range(3):
        workspace.write_bytes(f"f{index}.txt", b"x")

    with pytest.raises(WorkspaceQuotaError):
        workspace.write_bytes("f3.txt", b"x")

    assert workspace.file_count() == 3


def test_overwriting_does_not_count_as_a_new_file(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path, max_workspace_files=1)
    workspace.write_bytes("only.txt", b"x")

    workspace.write_bytes("only.txt", b"yy")

    assert workspace.file_count() == 1
    assert workspace.read_bytes("only.txt") == b"yy"


def test_quota_failure_reaches_the_caller_as_a_typed_code(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path, workspace_mb=1)
    registry = ToolRegistry()
    register_file_tools(registry, workspace)
    broker = ToolBroker(registry)
    # Resource scope is part of authority: a grant that names only the tool is
    # refused before the handler runs (the week-2 contract).
    grant = {
        "allowed_tools": ("file.write",),
        "writable_resources": ("a.txt", "b.txt"),
    }

    first = broker.dispatch(
        OPERATION_ID, "file.write", {"path": "a.txt", "content": "a" * 700_000}, grant
    )
    second = broker.dispatch(
        OPERATION_ID, "file.write", {"path": "b.txt", "content": "b" * 700_000}, grant
    )

    assert first.ok is True
    assert second.ok is False
    assert second.error_code == "QUOTA_EXCEEDED"
    # The rejected write left nothing behind.
    assert not (workspace.root / "b.txt").exists()


def test_usage_ignores_symlinks(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    workspace = _workspace(tmp_path, workspace_mb=1)
    workspace.write_bytes("real.bin", b"r" * 100)
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"o" * 900_000)
    try:
        (workspace.root / "link.bin").symlink_to(outside)
    except (OSError, NotImplementedError):  # pragma: no cover - platform dependent
        request.node.add_marker(pytest.mark.skip(reason="symlinks unavailable"))

    assert workspace.usage_bytes() == 100
    assert workspace.file_count() == 1


def _race(first: Any, second: Any) -> list[BaseException]:
    """Run two writers that start together and collect their failures."""

    import threading

    barrier = threading.Barrier(2)
    failures: list[BaseException] = []

    def run(action: Any) -> None:
        barrier.wait()
        try:
            action()
        except BaseException as exc:  # noqa: BLE001 - the test inspects them
            failures.append(exc)

    threads = [threading.Thread(target=run, args=(item,)) for item in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    return failures


def test_concurrent_writes_cannot_both_pass_the_same_quota(tmp_path: Path) -> None:
    """The quota check and the write are one critical section per workspace.

    Without the workspace lock, both writers measure an empty tree, both pass
    the 1 MiB budget, and the tree ends at 1.2 MiB with two files.
    """

    workspace = _workspace(tmp_path, workspace_mb=1, max_workspace_files=1)

    failures = _race(
        lambda: workspace.write_bytes("a.bin", b"a" * 600_000),
        lambda: workspace.write_bytes("b.bin", b"b" * 600_000),
    )

    assert len(failures) == 1
    assert isinstance(failures[0], WorkspaceQuotaError)
    assert workspace.usage_bytes() == 600_000
    assert workspace.file_count() == 1


def test_reopened_workspace_shares_the_budget_with_the_batch_writer(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path, workspace_mb=1)
    reopened = PrivateWorkspace(workspace.root, limits=workspace.limits)

    failures = _race(
        lambda: workspace.write_bytes("a.bin", b"a" * 600_000),
        lambda: reopened.write_bytes_atomic_batch({"b.bin": b"b" * 600_000}),
    )

    assert len(failures) == 1
    assert isinstance(failures[0], WorkspaceQuotaError)
    assert workspace.usage_bytes() == 600_000
    assert workspace.file_count() == 1
    names = sorted(p.name for p in workspace.root.iterdir())
    assert names in (["a.bin"], ["b.bin"])


@pytest.mark.parametrize("fault", ["unreadable directory", "unreadable entry", "vanished entry"])
def test_incomplete_inventory_prevents_writes(tmp_path, monkeypatch, fault) -> None:
    workspace = _workspace(tmp_path)
    workspace.write_bytes("deep/old.bin", b"existing")
    if fault == "unreadable directory":
        scandir = os.scandir

        def deny_directory(path):
            if path == str(workspace.root / "deep"):
                raise PermissionError("Workspace directory unavailable.")
            return scandir(path)

        monkeypatch.setattr(os, "scandir", deny_directory)
    else:
        lstat = Path.lstat

        def deny_entry(path):
            if path == workspace.root / "deep/old.bin":
                error = FileNotFoundError if fault == "vanished entry" else PermissionError
                raise error("Workspace entry unavailable.")
            return lstat(path)

        monkeypatch.setattr(Path, "lstat", deny_entry)

    with pytest.raises(WorkspaceError, match="cannot be (enumerated|inspected)"):
        workspace.usage_bytes()
    with pytest.raises(WorkspaceError, match="cannot be (enumerated|inspected)"):
        workspace.file_count()
    with pytest.raises(WorkspaceError):
        workspace.write_bytes("single.bin", b"new")
    with pytest.raises(WorkspaceError):
        workspace.write_bytes_atomic_batch({"batch.bin": b"new"})
    assert not (workspace.root / "single.bin").exists()
    assert not (workspace.root / "batch.bin").exists()
