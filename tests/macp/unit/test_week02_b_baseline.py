"""Keep authorized develop synchronization distinct from baseline regressions."""

import hashlib
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    "week02_b_baseline", ROOT / "scripts/check_week02_b_baseline.py"
)
assert SPEC is not None and SPEC.loader is not None
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.fixture
def synced_tree(tmp_path: Path) -> tuple[Path, Path, Path]:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True,
            text=True, timeout=30,
        ).stdout.strip()

    git("init")
    for name in ("README.md", "guidance.json", "frozen.py", "other.md"):
        (tmp_path / name).write_text("Original entry content.\n", encoding="utf-8")
    git("add", "README.md", "guidance.json", "frozen.py", "other.md")
    git(
        "-c", "user.name=Baseline Test", "-c", "user.email=baseline@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-m", "test: record baseline",
    )
    hashes = {
        name: digest(tmp_path / name)
        for name in ("README.md", "guidance.json", "frozen.py", "other.md")
    }
    (tmp_path / "draft.md").write_text("Pre-existing draft.\n", encoding="utf-8")
    manifest_path = tmp_path / "baseline.json"
    write_json(manifest_path, {
        "baseline_commit": git("rev-parse", "HEAD"),
        "existing_file_count": len(hashes),
        "entry_files_sha256": CHECKER.content_digest(hashes),
        "frozen_v1_files": {"frozen.py": hashes["frozen.py"]},
        "preserved_local_guidance": {
            "guidance.json": hashes["guidance.json"],
            "draft.md": digest(tmp_path / "draft.md"),
        },
    })
    changed = {}
    for name in ("README.md", "guidance.json"):
        (tmp_path / name).write_text("Approved develop update.\n", encoding="utf-8")
        changed[name] = {"before_sha256": hashes[name], "after_sha256": digest(tmp_path / name)}
    sync_path = tmp_path / "sync.json"
    write_json(sync_path, {
        "schema_version": "member-b-develop-sync/1",
        "baseline_manifest_sha256": digest(manifest_path),
        "changed_files": changed,
    })
    return tmp_path, manifest_path, sync_path


def test_sync_is_explicit_and_leaves_original_record_intact(synced_tree) -> None:
    root, manifest, sync = synced_tree
    original = manifest.read_bytes()
    assert CHECKER.verify(root, manifest) == (4, [
        "The recorded entry-state content digest changed.",
        "Changed preserved_local_guidance file: guidance.json",
    ])
    assert CHECKER.verify(root, manifest, sync) == (4, [])
    assert manifest.read_bytes() == original


@pytest.mark.parametrize("name", ["other.md", "frozen.py", "draft.md"])
def test_sync_does_not_hide_unrelated_changes(synced_tree, name: str) -> None:
    root, manifest, sync = synced_tree
    (root / name).write_text("Unapproved edit.\n", encoding="utf-8")
    _, errors = CHECKER.verify(root, manifest, sync)
    assert errors


def test_sync_requires_exact_current_file_content(synced_tree) -> None:
    root, manifest, sync = synced_tree
    (root / "README.md").write_text("Another edit after synchronization.\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Changed synchronized file: README.md"):
        CHECKER.verify(root, manifest, sync)


def test_missing_original_file_is_rejected(synced_tree) -> None:
    root, manifest, sync = synced_tree
    (root / "other.md").unlink()
    count, errors = CHECKER.verify(root, manifest, sync)
    assert count == 3
    assert "Missing baseline file: other.md" in errors


def test_sync_cannot_exempt_frozen_files(synced_tree) -> None:
    root, manifest, sync = synced_tree
    record = json.loads(sync.read_text(encoding="utf-8"))
    original = digest(root / "frozen.py")
    (root / "frozen.py").write_text("Changed contract.\n", encoding="utf-8")
    record["changed_files"]["frozen.py"] = {
        "before_sha256": original, "after_sha256": digest(root / "frozen.py"),
    }
    write_json(sync, record)
    with pytest.raises(ValueError, match="Synchronization cannot replace this file"):
        CHECKER.verify(root, manifest, sync)


def test_sync_must_match_original_manifest(synced_tree) -> None:
    root, manifest, sync = synced_tree
    manifest.write_bytes(manifest.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="belongs to another baseline"):
        CHECKER.verify(root, manifest, sync)


def test_forged_original_hash_still_fails_entry_digest(synced_tree) -> None:
    root, manifest, sync = synced_tree
    record = json.loads(sync.read_text(encoding="utf-8"))
    record["changed_files"]["README.md"]["before_sha256"] = "0" * 64
    write_json(sync, record)
    _, errors = CHECKER.verify(root, manifest, sync)
    assert "The recorded entry-state content digest changed." in errors
