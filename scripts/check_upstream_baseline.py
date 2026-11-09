"""Verify the documented baseline adaptations without Git or network access."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Sequence
from pathlib import Path, PurePosixPath


def verify_baseline(root: Path, manifest_path: Path) -> tuple[int, list[str]]:
    """Verify distributed files, removals, and optional local-only records."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != 2:
        raise ValueError("Unsupported baseline manifest schema.")
    records = manifest["files"]
    if not records or len(records) != manifest["source_file_count"]:
        raise ValueError("Baseline manifest file count is inconsistent.")

    root = root.resolve()
    errors: list[str] = []
    seen: set[str] = set()
    for record in records + manifest.get("supplementary_sources", []):
        status = record["status"]
        if status not in {"retained", "translated", "replaced", "removed", "local-only"}:
            errors.append(f"Invalid baseline status: {status}")
            continue
        if status == "local-only":
            if not record.get("reason"):
                errors.append(f"Missing local-only reason: {record['original_path']}")
            continue
        if status == "removed":
            if not record.get("reason"):
                errors.append(f"Missing removal reason: {record['original_path']}")
            if (root / record["original_path"]).exists():
                errors.append(f"Excluded file still exists: {record['original_path']}")
            continue
        relative = PurePosixPath(record["retained_path"])
        label = relative.as_posix()
        if relative.is_absolute() or ".." in relative.parts or "\\" in label or ":" in label:
            errors.append(f"Invalid manifest path: {label}")
            continue
        if label in seen:
            continue
        seen.add(label)
        path = root.joinpath(*relative.parts)
        try:
            path.resolve().relative_to(root)
            if not path.is_file():
                errors.append(f"Missing baseline file: {label}")
                continue
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except (OSError, ValueError) as exc:
            errors.append(f"Cannot verify {label}: {exc}")
            continue
        if digest != record["sha256"]:
            errors.append(f"Changed baseline file: {label}")
    return len(records), errors


def main(argv: Sequence[str] | None = None) -> int:
    """Report preservation failures; do not modify any retained file."""
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=root, help="Repository root to verify."
    )
    args = parser.parse_args(argv)
    manifest = args.root / "docs" / "upstream" / "baseline_manifest.json"
    try:
        count, errors = verify_baseline(args.root, manifest)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"Baseline manifest error: {exc}\n")
    if errors:
        for error in errors:
            print(error)
        return 1
    print(f"Verified adaptation records for {count} local-baseline files.")
    print("Retained/translated hashes and intentional removals match the ledger.")
    print("This is an adapted English starter, not an unmodified upstream checkout.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
