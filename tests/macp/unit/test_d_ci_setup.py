"""Check dependency parity for the base CI job independently of sibling jobs."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from test_readme_setup import verification_requirements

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


def test_base_job_installs_documented_verification_dependencies() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert verification_requirements(base_job(workflow)) == verification_requirements(readme)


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
