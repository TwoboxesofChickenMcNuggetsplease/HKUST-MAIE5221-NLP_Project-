"""Verify that the additive Member B delivery preserves its recorded entry state."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path


def content_digest(files: dict[str, str]) -> str:
    payload = "\n".join(f"{path}\0{digest}" for path, digest in sorted(files.items()))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def entry_hashes_after_sync(
    hashes: dict[str, str],
    manifest_path: Path,
    sync_record_path: Path,
    frozen_files: set[str],
) -> dict[str, str]:
    """Reverse only exact recorded sync hashes for the original entry comparison."""
    record = json.loads(sync_record_path.read_text(encoding="utf-8"))
    if record["schema_version"] != "member-b-develop-sync/1":
        raise ValueError("Unsupported develop synchronization record.")
    if record["baseline_manifest_sha256"] != hashlib.sha256(
        manifest_path.read_bytes()
    ).hexdigest():
        raise ValueError("The synchronization record belongs to another baseline.")
    restored = dict(hashes)
    for relative, change in record["changed_files"].items():
        if relative not in hashes or relative in frozen_files:
            raise ValueError(f"Synchronization cannot replace this file: {relative}")
        if hashes[relative] != change["after_sha256"]:
            raise ValueError(f"Changed synchronized file: {relative}")
        restored[relative] = change["before_sha256"]
    return restored


def verify(
    root: Path, manifest_path: Path, sync_record_path: Path | None = None,
) -> tuple[int, list[str]]:
    """Use the pinned Git path set; new additive files do not alter the baseline."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    commit = manifest["baseline_commit"]
    paths = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", commit],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout.splitlines()
    errors = []
    hashes = {}
    for relative in paths:
        path = root / relative
        if not path.is_file():
            errors.append(f"Missing baseline file: {relative}")
            continue
        hashes[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    if len(hashes) != manifest["existing_file_count"]:
        errors.append("The original file count changed.")
    entry_hashes = (
        entry_hashes_after_sync(
            hashes, manifest_path, sync_record_path, set(manifest["frozen_v1_files"])
        )
        if sync_record_path is not None else hashes
    )
    if content_digest(entry_hashes) != manifest["entry_files_sha256"]:
        errors.append("The recorded entry-state content digest changed.")
    for label in ("frozen_v1_files", "preserved_local_guidance"):
        for relative, expected in manifest[label].items():
            path = root / relative
            actual = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
            if label == "preserved_local_guidance" and relative in entry_hashes:
                actual = entry_hashes[relative]
            if actual != expected:
                errors.append(f"Changed {label} file: {relative}")
    return len(hashes), errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[1]
    )
    parser.add_argument(
        "--sync-record", type=Path,
        help="Explicit approved develop-sync record, relative to the repository root.",
    )
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        count, errors = verify(
            root, root / "docs/acceptance/week-02-member-b-baseline.json",
            root / args.sync_record if args.sync_record is not None else None,
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        print("The pinned baseline cannot be verified.")
        return 1
    for error in errors:
        print(error)
    if errors:
        return 1
    print(f"Verified {count} original files against the recorded entry snapshot.")
    if args.sync_record is not None:
        print("Only exact file changes in the explicit develop-sync record were allowed.")
    print("Frozen v1 files and other pre-existing local guidance edits are unchanged.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
