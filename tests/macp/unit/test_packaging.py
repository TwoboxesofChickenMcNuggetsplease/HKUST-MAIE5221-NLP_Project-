"""Verify that an installed checkout exposes both packages and its CLI."""

import subprocess
import sys
from importlib.metadata import distribution
from pathlib import Path

import pytest


@pytest.mark.parametrize("package_name", ["macp", "evoagentx"])
def test_both_packages_are_importable(package_name: str, tmp_path: Path) -> None:
    result = run_python(tmp_path, "-c", f"import {package_name}")
    assert result.returncode == 0, result.stderr


def test_console_entry_point_is_installed() -> None:
    entry_points = distribution("macp-platform").entry_points
    cli = next(point for point in entry_points if point.name == "macp")
    assert cli.group == "console_scripts"
    assert callable(cli.load())


def run_python(work_directory: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Ignore PYTHONPATH and checkout paths when checking the installation."""
    return subprocess.run(
        [sys.executable, "-I", *args],
        cwd=work_directory,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )


def test_module_help_works_outside_checkout(tmp_path: Path) -> None:
    result = run_python(tmp_path, "-m", "macp", "--help")
    assert result.returncode == 0, result.stderr
    assert "usage: macp" in result.stdout
    assert "repository foundation" in result.stdout
    assert not result.stderr


def test_module_version_matches_installed_distribution(tmp_path: Path) -> None:
    result = run_python(tmp_path, "-m", "macp", "--version")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"macp {distribution('macp-platform').version}"


def test_unknown_command_fails_without_claiming_a_run(tmp_path: Path) -> None:
    result = run_python(tmp_path, "-m", "macp", "run")
    assert result.returncode == 2
    assert "unrecognized arguments: run" in result.stderr
    assert not result.stdout
