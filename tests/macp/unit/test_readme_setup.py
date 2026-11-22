"""Keep the documented lightweight verification setup aligned with CI."""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def base_job(document: str) -> str:
    """Extract the base job from the repository's two-space block-style YAML."""
    job_sections = re.findall(
        r"^jobs:[ \t]*\r?\n(.*?)(?=^\S|\Z)", document, re.MULTILINE | re.DOTALL
    )
    assert len(job_sections) == 1, "Expected one workflow jobs section."
    jobs = re.findall(
        r"^  base:[ \t]*\r?\n(.*?)(?=^  \S|\Z)",
        job_sections[0],
        re.MULTILINE | re.DOTALL,
    )
    assert len(jobs) == 1, "Expected one base verification job."
    return jobs[0]


def verification_requirements(document: str) -> dict[str, frozenset[str]]:
    """Read the check-tool install command independently of quoting and order."""
    candidates: list[dict[str, frozenset[str]]] = []
    for command in re.findall(r"python\s+-m\s+pip\s+install\s+([^\r\n]+)", document):
        requirements: dict[str, frozenset[str]] = {}
        for argument in shlex.split(command):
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
        base_job(
            (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        )
    )
    assert readme_requirements == ci_requirements
    assert set(readme_requirements) == {
        "setuptools",
        "wheel",
        "pytest",
        "pytest-asyncio",
        "ruff",
        "pydantic",
    }
    assert readme_requirements["pydantic"] == frozenset({">=2.9", "<3"})


@pytest.mark.parametrize("sandbox_first", [False, True])
def test_other_ci_jobs_can_install_their_own_test_dependencies(sandbox_first: bool) -> None:
    base = "  base:\n    steps:\n      - run: python -m pip install pytest 'pydantic>=2.9,<3'\n"
    sandbox = "  sandbox:\n    steps:\n      - run: python -m pip install pytest pytest-asyncio\n"
    workflow = "jobs:\n" + (sandbox + base if sandbox_first else base + sandbox)
    assert verification_requirements(base_job(workflow)) == {
        "pytest": frozenset(),
        "pydantic": frozenset({">=2.9", "<3"}),
    }


@pytest.mark.parametrize("base_install", ["pytest", "pytest 'pydantic>=3'"])
def test_other_job_cannot_hide_base_dependency_drift(base_install: str) -> None:
    documented = "python -m pip install pytest 'pydantic>=2.9,<3'"
    workflow = (
        "jobs:\n  base:\n    steps:\n"
        f"      - run: python -m pip install {base_install}\n"
        "  sandbox:\n    steps:\n"
        f"      - run: {documented}\n"
    )
    assert verification_requirements(base_job(workflow)) != verification_requirements(documented)


@pytest.mark.parametrize("base_count", [0, 2])
def test_missing_or_duplicate_base_job_is_rejected(base_count: int) -> None:
    base = "  base:\n    steps:\n      - run: python -m pip install pytest\n"
    workflow = "jobs:\n  sandbox:\n    steps: []\n" + base * base_count
    with pytest.raises(AssertionError, match="Expected one base verification job"):
        base_job(workflow)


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
