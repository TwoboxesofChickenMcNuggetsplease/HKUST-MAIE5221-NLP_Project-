"""Guard the starter's offline defaults and documented artifact-check command."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def run_python(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", *args], cwd=root,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True, text=True, check=False, timeout=60,
    )


@pytest.mark.parametrize(
    ("selection", "expected"),
    [(None, "test_offline"), ("sandbox", "test_docker"), ("live", "test_provider")],
)
def test_default_collection_is_offline_but_explicit_markers_work(
    tmp_path: Path, selection: str | None, expected: str,
) -> None:
    """Collect only project tests by default, with live/sandbox opt-in overrides."""
    (tmp_path / "pytest.ini").write_bytes((ROOT / "pytest.ini").read_bytes())
    project_tests = tmp_path / "tests" / "macp"
    project_tests.mkdir(parents=True)
    (project_tests / "test_example.py").write_text(
        "import pytest\n"
        "def test_offline(): pass\n"
        "@pytest.mark.sandbox\ndef test_docker(): pass\n"
        "@pytest.mark.live\ndef test_provider(): pass\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "test_upstream.py").write_text(
        "raise AssertionError('Unrequested upstream suite was imported')\n",
        encoding="utf-8",
    )
    args = ["-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"]
    if selection:
        args.extend(["-m", selection])
    result = run_python(tmp_path, *args)
    assert result.returncode == 0, result.stdout + result.stderr
    collected = [line for line in result.stdout.splitlines() if "::test_" in line]
    assert len(collected) == 1, result.stdout
    assert collected[0].endswith(f"::{expected}")


@pytest.fixture
def checker(monkeypatch: pytest.MonkeyPatch):
    """Load the script in the same import context as its documented CLI."""
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location(
        "project_artifact_checker", ROOT / "scripts" / "check_project_artifacts.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_current_template_and_packaging_are_in_scope(checker) -> None:
    assert checker.check_template(ROOT / ".env.example") == []
    assert checker.check_packaging(ROOT / "pyproject.toml") == []


def test_english_check_skips_local_tool_configuration(checker, tmp_path: Path) -> None:
    """Local tool prompts and settings are not project-authored artifacts."""
    for directory in (".codex", ".agents", ".claude", ".local-settings"):
        path = tmp_path / directory / "private-note.txt"
        path.parent.mkdir()
        path.write_text("Private tool settings.", encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text("Private tool instructions.", encoding="utf-8")

    checked, errors = checker.find_non_english(tmp_path)

    assert checked == 0
    assert errors == []


def test_artifact_check_rejects_credentials_without_printing_them(
    checker, tmp_path: Path,
) -> None:
    template = (ROOT / ".env.example").read_text(encoding="utf-8").replace(
        "DEEPSEEK_API_KEY=", "DEEPSEEK_API_KEY=private-test-sentinel"
    )
    path = tmp_path / "example.env"
    path.write_text(template, encoding="utf-8")
    errors = checker.check_template(path)
    assert errors == ["Example credentials must be empty: DEEPSEEK_API_KEY"]
    assert "private-test-sentinel" not in str(errors)


def test_artifact_check_rejects_unapproved_provider_and_optional_stack(
    checker, tmp_path: Path,
) -> None:
    path = tmp_path / "example.env"
    path.write_text(
        (ROOT / ".env.example").read_text(encoding="utf-8").replace(
            "MACP_PROVIDER=deepseek", "MACP_PROVIDER=unapproved"
        ), encoding="utf-8",
    )
    assert checker.check_template(path) == [
        "The example provider must be DeepSeek or HKGAI."
    ]
    metadata = tmp_path / "pyproject.toml"
    metadata.write_text(
        (ROOT / "pyproject.toml").read_text(encoding="utf-8").replace(
            '"httpx>=0.27"', '"unrelated-parser"'
        ), encoding="utf-8",
    )
    assert checker.check_packaging(metadata) == [
        "The platform extra must contain only docker, httpx, and beautifulsoup4."
    ]


def test_cli_does_not_import_runtime_integrations(tmp_path: Path) -> None:
    """Help must work even when optional SDK imports are actively rejected."""
    probe = """
import importlib.abc
import sys

class BlockRuntime(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'evoagentx', 'openai', 'litellm', 'docker'}:
            raise AssertionError(f'Unexpected runtime import: {fullname}')

sys.meta_path.insert(0, BlockRuntime())
from macp.ui.cli import main
main([])
"""
    result = run_python(tmp_path, "-I", "-c", probe)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "repository foundation" in result.stdout


@pytest.mark.parametrize("mutation", [None, "baseline", "escaped-text", "credential"])
def test_documented_artifact_command_passes_and_rejects_bad_inputs(
    tmp_path: Path, mutation: str | None,
) -> None:
    """Exercise the documented command, including failures rather than just helpers."""
    source = tmp_path / "sample.py"
    source.write_text("# Verified starter fixture.\n", encoding="utf-8")
    manifest = tmp_path / "docs" / "upstream" / "baseline_manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({
        "schema_version": 2,
        "source_file_count": 1,
        "files": [{
            "original_path": "sample.py", "retained_path": "sample.py",
            "status": "retained",
            "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        }],
    }), encoding="utf-8")
    for name in (".env.example", "pyproject.toml"):
        (tmp_path / name).write_bytes((ROOT / name).read_bytes())
    if mutation == "baseline":
        source.write_text("# Unrecorded change.\n", encoding="utf-8")
    elif mutation == "escaped-text":
        (tmp_path / "example.json").write_text(
            '{"message": "\\u4e2d"}', encoding="utf-8"
        )
    elif mutation == "credential":
        template = tmp_path / ".env.example"
        template.write_text(
            template.read_text(encoding="utf-8").replace(
                "HKGAI_API_KEY=", "HKGAI_API_KEY=private-test-sentinel"
            ), encoding="utf-8",
        )
    result = run_python(
        tmp_path, str(ROOT / "scripts" / "check_project_artifacts.py"),
        "--root", str(tmp_path),
    )
    if mutation is None:
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Starter configuration checks passed" in result.stdout
    else:
        assert result.returncode == 1, result.stdout + result.stderr
        expected = {
            "baseline": "Changed baseline file: sample.py",
            "escaped-text": "Non-English artifact: example.json (escaped JSON text)",
            "credential": "Example credentials must be empty: HKGAI_API_KEY",
        }
        assert expected[mutation] in result.stdout
    assert "private-test-sentinel" not in result.stdout + result.stderr
