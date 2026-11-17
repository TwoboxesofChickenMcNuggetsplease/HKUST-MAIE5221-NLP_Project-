"""Keep the documented lightweight verification setup aligned with CI."""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def verification_requirements(document: str) -> dict[str, frozenset[str]]:
    """Read the check-tool install command independently of quoting and order."""
    candidates: list[dict[str, frozenset[str]]] = []
    for command in re.findall(r"python\s+-m\s+pip\s+install\s+([^\r\n]+)", document):
        requirements: dict[str, frozenset[str]] = {}
        arguments = iter(shlex.split(command))
        expanded: list[str] = []
        for argument in arguments:
            if argument == "-r":
                requirement_file = next(arguments)
                assert requirement_file == "requirements-adapter.txt"
                expanded.extend(
                    line.strip() for line in (ROOT / requirement_file).read_text(
                        encoding="utf-8"
                    ).splitlines() if line.strip() and not line.lstrip().startswith("#")
                )
            else:
                expanded.append(argument)
        for argument in expanded:
            match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)(.*)", argument)
            if match is not None:
                name = re.sub(r"[-_.]+", "-", match[1]).lower()
                requirements[name] = frozenset(filter(None, match[2].split(",")))
        if "pytest" in requirements:
            candidates.append(requirements)
    assert len(candidates) == 1, (
        "Expected one explicit verification-tool install command."
    )
    return candidates[0]


def test_readme_offline_dependencies_match_ci_and_include_pydantic_v2() -> None:
    """The no-deps shell setup must still prepare all offline contract checks."""
    readme_requirements = verification_requirements(
        (ROOT / "README.md").read_text(encoding="utf-8")
    )
    ci_requirements = verification_requirements(
        (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    assert readme_requirements == ci_requirements
    assert set(readme_requirements) == {
        "setuptools",
        "wheel",
        "pytest",
        "pytest-asyncio",
        "ruff",
        "pydantic",
        "overdue",
        "loguru",
        "pyyaml",
        "regex",
        "requests",
        "tqdm",
        "openai",
        "jsonschema",
    }
    assert readme_requirements["pydantic"] == frozenset({">=2.9", "<3"})


def test_readme_retained_hash_matches_the_current_document() -> None:
    """README adaptations must remain accounted for in the provenance ledger."""
    manifest = json.loads(
        (ROOT / "docs" / "upstream" / "baseline_manifest.json").read_text(
            encoding="utf-8"
        )
    )
    records = [
        record
        for record in manifest["files"]
        if record.get("retained_path") == "README.md"
    ]
    assert len(records) == 1
    readme_bytes = (ROOT / "README.md").read_bytes()
    assert b"\r\n" not in readme_bytes, (
        "README must retain its declared LF line endings."
    )
    assert records[0]["sha256"] == hashlib.sha256(readme_bytes).hexdigest()
