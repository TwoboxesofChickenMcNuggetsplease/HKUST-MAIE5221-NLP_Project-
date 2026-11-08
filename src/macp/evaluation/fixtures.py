"""Load and validate deterministic Python repair fixtures."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class RepairFixture:
    """A repair task with independently executable public tests."""

    fixture_id: str
    objective: str
    root: Path
    files: tuple[str, ...]
    public_test: str
    expected_outcome: str


def default_manifest_path() -> Path:
    """Return the checked-in fixture manifest used by offline acceptance tests."""
    return Path(__file__).resolve().parents[3] / "tests" / "data" / "repair_fixtures" / "manifest.json"


def load_fixture_registry(manifest_path: Path | None = None) -> tuple[RepairFixture, ...]:
    """Load a registry after verifying every declared fixture file hash."""
    path = manifest_path or default_manifest_path()
    payload = json.loads(path.read_text(encoding="utf-8"))
    root = path.parent
    fixtures: list[RepairFixture] = []
    for item in payload["fixtures"]:
        fixture_root = root / item["id"]
        for relative_path, expected_hash in item["sha256"].items():
            actual_hash = hashlib.sha256((fixture_root / relative_path).read_bytes()).hexdigest()
            if actual_hash != expected_hash:
                raise ValueError(f"Fixture hash mismatch: {item['id']}/{relative_path}")
        fixtures.append(RepairFixture(
            fixture_id=item["id"], objective=item["objective"], root=fixture_root,
            files=tuple(item["files"]), public_test=item["public_test"],
            expected_outcome=item["expected_outcome"],
        ))
    if len({fixture.fixture_id for fixture in fixtures}) != len(fixtures):
        raise ValueError("Fixture identifiers must be unique.")
    return tuple(fixtures)
