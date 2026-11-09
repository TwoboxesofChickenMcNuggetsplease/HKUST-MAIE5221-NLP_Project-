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


@pytest.mark.parametrize("has_local_file", [False, True])
def test_local_only_instructions_are_optional(
    tmp_path: Path, has_local_file: bool,
) -> None:
    """Verify both a fresh checkout and an ignored private instruction file."""
    manifest = fixture_manifest(tmp_path)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["files"].append({
        "original_path": "AGENTS.md", "status": "local-only",
        "reason": "Optional private agent configuration.",
    })
    data["source_file_count"] = 3
    manifest.write_text(json.dumps(data), encoding="utf-8")
    if has_local_file:
        (tmp_path / "AGENTS.md").write_text(
            "# Private local instructions\n", encoding="utf-8",
        )
    assert CHECKER.verify_baseline(tmp_path, manifest) == (3, [])


def test_local_only_records_require_an_explanation(tmp_path: Path) -> None:
    manifest = fixture_manifest(tmp_path)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["files"][1] = {"original_path": "AGENTS.md", "status": "local-only"}
    manifest.write_text(json.dumps(data), encoding="utf-8")
    assert CHECKER.verify_baseline(tmp_path, manifest) == (
        2, ["Missing local-only reason: AGENTS.md"],
    )
