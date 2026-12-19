"""Reviewed host inputs for the two frozen repair fixtures, never model-selected paths."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from difflib import unified_diff
from pathlib import Path
from types import MappingProxyType
from typing import Any


@dataclass(frozen=True, slots=True)
class FrozenFixture:
    fixture_id: str
    objective: str
    source_path: str
    public_test: str
    initial_sha256: str
    test_sha256: str
    transcript_sha256: str
    rework_comment: str
    vault_application_id: int

    @property
    def check_argv(self) -> tuple[str, ...]:
        return ("python", "-m", "pytest", "-q", self.public_test)

    @property
    def revision(self) -> str:
        return self.fixture_id.replace("-", "_") + "_vault_v1"


_FIXTURES = MappingProxyType({spec.fixture_id: spec for spec in (
    FrozenFixture(
        "inclusive-sum", "Repair inclusive_sum so that it includes every input number.",
        "calculator.py", "public_tests/test_calculator.py",
        "48a4d15b1fddd2409c6dc9f1ad1d021d7965397248ef39b2f6ef41facf760c35",
        "e69bbbf478e4033256cca0a61f33813488659ee2eb2310d6d42f9dd1e08f3efc",
        "6848d1159c1702505c001fd3bcd9c206e08982c24d6125de55b3718c5ea42c03",
        "Include the final element as well as every preceding one.", 0x4D564631,
    ),
    FrozenFixture(
        "display-name", "Repair normalize_name so that it trims whitespace and preserves title case.",
        "names.py", "public_tests/test_names.py",
        "1939c05f1469bf22c9750d969b3886b56abec03d8124cf06c9bc2a218f9d02da",
        "fb1dce3cd738a080a2b789f0fecaef9945ed3fd350431fe3591a6473d9095ece",
        "7fc454b621de440d53dac7fe4ecdd1f73f4f4536f8fae0ae501d94196a653475",
        "Keep the original capitalization of the display name.", 0x4D564632,
    ),
)})
FIXTURE_IDS = tuple(_FIXTURES)


def fixture_spec(fixture_id: str = "inclusive-sum") -> FrozenFixture:
    try:
        return _FIXTURES[fixture_id]
    except (KeyError, TypeError) as exc:
        raise ValueError("Unregistered repair fixture.") from exc


@dataclass(frozen=True)
class ScriptedFixture:
    turns: list[dict[str, Any]]
    rework_text: str
    rework_patch: str
    reviewed_rework_patch: str


def _pinned_bytes(path: Path, digest: str) -> bytes:
    with path.open("rb") as source:
        raw = source.read(32 * 1024 + 1)
    if len(raw) > 32 * 1024 or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("fixture_transcript_pin_mismatch")
    return raw


def scripted_fixture(fixture_id: str) -> ScriptedFixture:
    """Only the fake provider reads this script. Neither snapshot includes solutions."""
    spec = fixture_spec(fixture_id)
    data = Path(__file__).resolve().parents[3] / "tests/data"
    transcript = data / "workspace" / ("coder_" + spec.fixture_id.replace("-", "_") + ".json")
    turns = json.loads(_pinned_bytes(transcript, spec.transcript_sha256))["turns"]
    source = data / "repair_fixtures" / spec.fixture_id / "initial" / spec.source_path
    initial = _pinned_bytes(source, spec.initial_sha256).decode("utf-8")
    repair = turns[1]["args"]["arguments"]["text"]
    revised = repair.replace("    return ", f"    # {spec.rework_comment}\n    return ", 1)

    def delta(base: str) -> str:
        return "".join(unified_diff(
            base.splitlines(keepends=True), revised.splitlines(keepends=True),
            fromfile=f"a/{spec.source_path}", tofile=f"b/{spec.source_path}",
        ))

    return ScriptedFixture(turns, revised, delta(initial), delta(repair))
