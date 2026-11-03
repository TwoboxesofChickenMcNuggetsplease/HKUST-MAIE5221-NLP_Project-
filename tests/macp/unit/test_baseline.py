"""Exercise translated-file verification and rejection of excluded artifacts."""

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    "baseline_check", ROOT / "scripts" / "check_upstream_baseline.py"
)
assert SPEC is not None and SPEC.loader is not None
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)


def fixture_manifest(root: Path) -> Path:
    """Create a minimal adapted-source ledger with one translation and removal."""
    translated = root / "translated.py"
    translated.write_text("# English comment\n", encoding="utf-8")
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps({
        "schema_version": 2,
        "source_file_count": 2,
        "files": [
            {"original_path": "translated.py", "status": "translated",
             "retained_path": "translated.py",
             "sha256": hashlib.sha256(translated.read_bytes()).hexdigest()},
            {"original_path": "optional-demo.txt", "status": "removed",
             "reason": "Standalone optional example."},
        ],
    }), encoding="utf-8")
    return manifest


def test_translated_hashes_and_explicit_removals(tmp_path: Path) -> None:
    manifest = fixture_manifest(tmp_path)
    assert CHECKER.verify_baseline(tmp_path, manifest) == (2, [])
    (tmp_path / "translated.py").write_text("# Unrecorded edit\n", encoding="utf-8")
    (tmp_path / "optional-demo.txt").write_text("Restored demo", encoding="utf-8")
    _, errors = CHECKER.verify_baseline(tmp_path, manifest)
    assert errors == [
        "Changed baseline file: translated.py",
        "Excluded file still exists: optional-demo.txt",
    ]


def test_incomplete_ledger_is_rejected(tmp_path: Path) -> None:
    manifest = fixture_manifest(tmp_path)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["source_file_count"] = 3
    manifest.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="file count"):
        CHECKER.verify_baseline(tmp_path, manifest)
