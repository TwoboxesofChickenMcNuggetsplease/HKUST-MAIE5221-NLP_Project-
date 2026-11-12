"""Negative-first tests for the sandbox workspace path policy.

The negative cases are the point of this module: each one models a concrete
escape attempt (traversal, absolute path, symlink pivot, prefix collision) and
asserts that :func:`validate_workspace_path` refuses it with
:class:`SandboxSecurityError` rather than returning a host path.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from macp.sandbox.policy import (
    MAX_WORKSPACE_PATH_LENGTH,
    SandboxLimits,
    SandboxSecurityError,
    validate_workspace_path,
)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """A realistic private workspace with one nested directory and file."""

    root = tmp_path / "workspace"
    (root / "notes").mkdir(parents=True)
    (root / "notes" / "todo.txt").write_text("buy milk\n", encoding="utf-8")
    (root / "empty").mkdir()
    return root


def _symlink_or_skip(link: Path, target: Path) -> None:
    """Create a symlink, skipping the test when the platform forbids it."""

    try:
        os.symlink(target, link, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError) as exc:  # pragma: no cover - platform guard
        pytest.skip(f"symlinks unavailable: {exc}")


# ---------------------------------------------------------------------------
# Positive cases: legitimate workspace-relative paths must pass.
# ---------------------------------------------------------------------------


def test_existing_nested_file_resolves_inside_workspace(workspace: Path) -> None:
    result = validate_workspace_path(str(workspace), "notes/todo.txt")

    assert result == (workspace / "notes" / "todo.txt").resolve()
    assert result.is_absolute()
    assert result.is_file()


def test_not_yet_created_file_is_resolved_for_creation(workspace: Path) -> None:
    result = validate_workspace_path(str(workspace), "notes/new-note.txt")

    assert result == (workspace / "notes" / "new-note.txt").resolve()
    assert not result.exists()


def test_deep_new_directory_chain_is_accepted(workspace: Path) -> None:
    result = validate_workspace_path(str(workspace), "a/b/c/report.md")

    assert result == (workspace / "a" / "b" / "c" / "report.md").resolve()


def test_spaces_and_unicode_in_names_are_accepted(workspace: Path) -> None:
    # Non-ASCII but not Han: the repository's English-artifact check rejects
    # CJK text, and this case only needs a multi-byte filename.
    result = validate_workspace_path(str(workspace), "notes/café notes.txt")

    assert result.parent == (workspace / "notes").resolve()
    assert result.name == "café notes.txt"


def test_symlink_that_stays_inside_workspace_is_accepted(workspace: Path) -> None:
    link = workspace / "todo-link.txt"
    _symlink_or_skip(link, workspace / "notes" / "todo.txt")

    result = validate_workspace_path(str(workspace), "todo-link.txt")

    # The policy returns the final target, not the link, so a caller can see
    # exactly which file it is about to touch.
    assert result == (workspace / "notes" / "todo.txt").resolve()


def test_symlinked_workspace_root_is_normalised(workspace: Path, tmp_path: Path) -> None:
    alias = tmp_path / "workspace-alias"
    _symlink_or_skip(alias, workspace)

    result = validate_workspace_path(str(alias), "notes/todo.txt")

    assert result == (workspace / "notes" / "todo.txt").resolve()


def test_filesystem_root_is_not_a_valid_workspace(workspace: Path) -> None:
    """A root workspace would make every absolute path look like a descendant."""

    with pytest.raises(SandboxSecurityError):
        validate_workspace_path("/", "etc/passwd")


def test_tilde_is_a_literal_name_and_is_not_expanded(workspace: Path) -> None:
    """The policy never calls ``expanduser``; ``~`` stays inside the workspace."""

    result = validate_workspace_path(str(workspace), "~/id_rsa")

    assert result == (workspace / "~" / "id_rsa").resolve()
    # If the policy had called expanduser, this would be $HOME/id_rsa instead.
    assert result != Path("~/id_rsa").expanduser().resolve()


# ---------------------------------------------------------------------------
# Negative cases: traversal, absolutes, and malformed input.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "requested",
    [
        "../escape.txt",
        "../../etc/passwd",
        "notes/../../escape.txt",
        "notes/../../../tmp/escape.txt",
        "..",
        "./notes/todo.txt",
        "notes/./todo.txt",
        "notes//todo.txt",
        "",
        "   ",
        " notes/todo.txt",
        "notes/todo.txt ",
        "/etc/passwd",
        "//etc/passwd",
        "/",
        "C:/Windows/System32/config/SAM",
        "..\\..\\windows\\system32",
        "notes\\todo.txt",
        "file:///etc/passwd",
        "notes/\x00/todo.txt",
        "notes/\n/todo.txt",
        "notes/\x1b[31mred",
    ],
)
def test_malicious_or_malformed_paths_are_rejected(
    workspace: Path, requested: str
) -> None:
    with pytest.raises(SandboxSecurityError):
        validate_workspace_path(str(workspace), requested)


def test_overlong_path_is_rejected_before_filesystem_access(workspace: Path) -> None:
    requested = "a" * (MAX_WORKSPACE_PATH_LENGTH + 1)

    with pytest.raises(SandboxSecurityError):
        validate_workspace_path(str(workspace), requested)


def test_non_string_requested_path_is_rejected(workspace: Path) -> None:
    with pytest.raises(SandboxSecurityError):
        validate_workspace_path(str(workspace), 42)  # type: ignore[arg-type]


def test_workspace_root_itself_is_not_a_valid_target(workspace: Path) -> None:
    """The policy returns proper descendants only; the root needs its own API."""

    with pytest.raises(SandboxSecurityError):
        validate_workspace_path(str(workspace), ".")


# ---------------------------------------------------------------------------
# Negative cases: the base workspace itself is unusable.
# ---------------------------------------------------------------------------


def test_missing_base_workspace_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SandboxSecurityError):
        validate_workspace_path(str(tmp_path / "does-not-exist"), "a.txt")


def test_base_workspace_that_is_a_file_is_refused(tmp_path: Path) -> None:
    file_path = tmp_path / "not-a-directory"
    file_path.write_text("x", encoding="utf-8")

    with pytest.raises(SandboxSecurityError):
        validate_workspace_path(str(file_path), "a.txt")


def test_relative_base_workspace_is_refused() -> None:
    with pytest.raises(SandboxSecurityError):
        validate_workspace_path("relative/workspace", "a.txt")


def test_empty_base_workspace_is_refused() -> None:
    with pytest.raises(SandboxSecurityError):
        validate_workspace_path("", "a.txt")


# ---------------------------------------------------------------------------
# Negative cases: symlink escape, the highest-risk vector.
# ---------------------------------------------------------------------------


def test_symlinked_file_outside_workspace_is_rejected(
    workspace: Path, tmp_path: Path
) -> None:
    secret = tmp_path / "host-secret.txt"
    secret.write_text("HOST CREDENTIALS\n", encoding="utf-8")
    _symlink_or_skip(workspace / "leak.txt", secret)

    with pytest.raises(SandboxSecurityError):
        validate_workspace_path(str(workspace), "leak.txt")


def test_symlinked_directory_outside_workspace_is_rejected(
    workspace: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("do not read\n", encoding="utf-8")
    _symlink_or_skip(workspace / "pivot", outside)

    with pytest.raises(SandboxSecurityError):
        validate_workspace_path(str(workspace), "pivot/secret.txt")


def test_symlink_pivot_back_into_parent_is_rejected(
    workspace: Path, tmp_path: Path
) -> None:
    """``workspace/up -> ..`` must not grant access to the parent directory."""

    (tmp_path / "sibling.txt").write_text("sibling\n", encoding="utf-8")
    _symlink_or_skip(workspace / "up", tmp_path)

    with pytest.raises(SandboxSecurityError):
        validate_workspace_path(str(workspace), "up/sibling.txt")


def test_prefix_collision_with_sibling_directory_is_rejected(
    workspace: Path, tmp_path: Path
) -> None:
    """``/…/workspace-evil`` must not be treated as inside ``/…/workspace``.

    A naive ``str.startswith`` check would pass this case; ``relative_to``
    does not.
    """

    sibling = tmp_path / "workspace-evil"
    sibling.mkdir()
    (sibling / "payload.txt").write_text("payload\n", encoding="utf-8")
    _symlink_or_skip(workspace / "evil", sibling)

    with pytest.raises(SandboxSecurityError):
        validate_workspace_path(str(workspace), "evil/payload.txt")


def test_symlink_loop_is_rejected(workspace: Path) -> None:
    _symlink_or_skip(workspace / "loop", workspace / "loop")

    with pytest.raises(SandboxSecurityError):
        validate_workspace_path(str(workspace), "loop/file.txt")


# ---------------------------------------------------------------------------
# The resource envelope is inert configuration; verify its invariants only.
# ---------------------------------------------------------------------------


def test_limits_defaults_match_the_week_one_plan() -> None:
    limits = SandboxLimits()

    assert limits.cpu_cores == 1.0
    assert limits.memory_mb == 512
    assert limits.pids_limit == 128
    assert limits.timeout_seconds == 30.0
    assert limits.read_only_root is True
    assert limits.network_enabled is False


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cpu_cores", 0),
        ("cpu_cores", -1.0),
        ("memory_mb", 0),
        ("pids_limit", 0),
        ("timeout_seconds", 0),
        ("workspace_mb", 0),
    ],
)
def test_limits_reject_meaningless_values(field: str, value: float) -> None:
    with pytest.raises((ValueError, TypeError)):
        SandboxLimits(**{field: value})


def test_planned_docker_flags_describe_the_isolation_envelope() -> None:
    flags = SandboxLimits().planned_docker_flags()
    joined = " ".join(flags)

    assert "--network=none" in flags
    assert "--read-only" in flags
    assert "--pids-limit=128" in flags
    assert "--cap-drop=ALL" in flags
    assert "--security-opt=no-new-privileges" in flags
    assert "--tmpfs=/workspace" in joined
    assert "size=64m" in joined
    assert "mode=0700" in joined
    assert "noexec" in joined
    assert "--tmpfs=/tmp" in joined
    assert "--user=65534:65534" in flags
    # Pure projection: identical input yields identical output, no execution.
    assert SandboxLimits().planned_docker_flags() == flags
