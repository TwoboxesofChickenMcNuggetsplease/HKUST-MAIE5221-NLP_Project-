"""Build and install offline artifacts to catch incomplete backend packaging."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[3]
LOCAL_DIRECTORIES = {
    ".git", ".codex", ".agents", ".claude", ".local-settings", ".macp",
    ".local-upstreams", "venv",
    "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", "build", "dist",
}
SYMBOL_DATA = "evoagentx/tools/financial_materials/stock_symbols.json"


@dataclass(frozen=True)
class DistributionArtifacts:
    """The build inputs and artifacts shared by the distribution checks."""

    source: Path
    wheel: Path
    sdist: Path
    wheel_sources: dict[str, Path]


def run_command(
    arguments: list[str], directory: Path, *, input_text: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a bounded local command with package-index access disabled."""
    environment = os.environ.copy()
    environment.update({
        "PIP_NO_INDEX": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    result = subprocess.run(
        arguments,
        cwd=directory,
        env=environment,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result


def ignore_local_files(directory: str, names: list[str]) -> set[str]:
    """Keep build copies independent of local environments and generated output."""
    return {
        name for name in names
        if name in LOCAL_DIRECTORIES or name.startswith(".venv")
        or name.endswith((".egg-info", ".pyc"))
        or name == ".env" or (name.startswith(".env.") and name != ".env.example")
        or (Path(directory) == ROOT and name == "CLAUDE.md")
    }


def test_tool_configuration_paths_remain_ignored() -> None:
    """Keep each supported local tool configuration outside Git tracking."""
    for relative in (
        ".codex/settings.json", ".agents/settings.json",
        ".claude/settings.json", ".local-settings/settings.json", "CLAUDE.md",
    ):
        result = subprocess.run(
            ["git", "check-ignore", "--no-index", "--quiet", relative],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert result.returncode == 0, (
            f"Expected {relative} to be ignored, got {result.returncode}: "
            f"{result.stderr}"
        )


@pytest.fixture(scope="module")
def built_distributions(tmp_path_factory: pytest.TempPathFactory) -> DistributionArtifacts:
    """Build a wheel and sdist with the current backend, without installing deps."""
    directory = tmp_path_factory.mktemp("distribution-build")
    source = directory / "source"
    shutil.copytree(ROOT, source, ignore=ignore_local_files)
    wheel_sources = {
        path.relative_to(source).as_posix(): path
        for path in (source / "evoagentx").rglob("*.py")
    }
    wheel_sources.update({
        path.relative_to(source / "src").as_posix(): path
        for path in (source / "src" / "macp").rglob("*.py")
    })
    # Synthetic local files must not enter either artifact. Similar root names
    # must also stay outside the explicitly selected package namespaces.
    for relative in (
        ".env", ".macp/private-note.txt", ".codex/local-settings.json",
        ".agents/local-settings.json", ".claude/settings.local.json", "CLAUDE.md",
        ".local-settings/settings.json",
        ".local-upstreams/reference.py", "evoagentx/.env",
        "macp_private/__init__.py", "evoagentx_private/__init__.py",
    ):
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# Synthetic local build sentinel.\n", encoding="utf-8")
    output = directory / "artifacts"
    output.mkdir()
    run_command(
        [sys.executable, "-I", "-B", "-c", (
            "import sys; from setuptools import build_meta; destination = sys.argv[1]; "
            "build_meta.build_sdist(destination); "
            "build_meta.build_wheel(destination)"
        ), str(output)],
        source,
    )
    return DistributionArtifacts(
        source=source,
        wheel=next(output.glob("*.whl")),
        sdist=next(output.glob("*.tar.gz")),
        wheel_sources=wheel_sources,
    )


def assert_no_private_paths(names: set[str]) -> None:
    """Reject local credentials, generated caches, and accidental namespace peers."""
    for name in names:
        parts = PurePosixPath(name).parts
        assert name != "CLAUDE.md", name
        assert not set(parts).intersection(LOCAL_DIRECTORIES), name
        assert not any(part.startswith(".venv") for part in parts), name
        assert not any(
            part == ".env" or (part.startswith(".env.") and part != ".env.example")
            for part in parts
        ), name
        assert not set(parts).intersection({"macp_private", "evoagentx_private"}), name
        assert "__pycache__" not in parts and not name.endswith(".pyc"), name


def test_wheel_contains_all_retained_modules(built_distributions: DistributionArtifacts) -> None:
    with ZipFile(built_distributions.wheel) as archive:
        names = set(archive.namelist())
        missing = set(built_distributions.wheel_sources).difference(names)
        assert not missing, f"Backend or MACP modules missing from wheel: {sorted(missing)}"
        for relative, source in built_distributions.wheel_sources.items():
            assert archive.read(relative) == source.read_bytes(), relative


def test_wheel_contains_runtime_data_and_only_public_packages(
    built_distributions: DistributionArtifacts,
) -> None:
    with ZipFile(built_distributions.wheel) as archive:
        names = set(archive.namelist())
        assert SYMBOL_DATA in names
        assert archive.read(SYMBOL_DATA) == (built_distributions.source / SYMBOL_DATA).read_bytes()
        roots = {PurePosixPath(name).parts[0] for name in names}
        metadata = {name for name in roots if name.endswith(".dist-info")}
        assert len(metadata) == 1
        assert roots == {"macp", "evoagentx"} | metadata
        assert_no_private_paths(names)
        assert not any(set(PurePosixPath(name).parts) & {"docs", "tests"} for name in names)
        license_paths = [name for name in names if name.endswith("/LICENSE")]
        assert len(license_paths) == 1
        assert archive.read(license_paths[0]) == (ROOT / "LICENSE").read_bytes()


def test_sdist_retains_sources_data_and_license(built_distributions: DistributionArtifacts) -> None:
    with tarfile.open(built_distributions.sdist, "r:gz") as archive:
        files = {member.name: member for member in archive.getmembers() if member.isfile()}
        prefixes = {PurePosixPath(name).parts[0] for name in files}
        assert len(prefixes) == 1
        prefix = prefixes.pop()
        names = {PurePosixPath(name).relative_to(prefix).as_posix() for name in files}
        assert_no_private_paths(names)
        source_paths = [path.relative_to(built_distributions.source).as_posix()
                        for path in built_distributions.wheel_sources.values()]
        for relative in source_paths + [SYMBOL_DATA, "LICENSE", "README.md", "pyproject.toml"]:
            assert relative in names, f"Source archive is missing {relative}"
            stream = archive.extractfile(files[f"{prefix}/{relative}"])
            assert stream is not None
            with stream:
                assert stream.read() == (built_distributions.source / relative).read_bytes(), relative


def test_installed_wheel_has_modules_and_data_outside_checkout(
    built_distributions: DistributionArtifacts, tmp_path: Path,
) -> None:
    environment = tmp_path / "clean-venv"
    run_command([sys.executable, "-I", "-B", "-m", "venv", str(environment)], tmp_path)
    executable_directory = environment / ("Scripts" if os.name == "nt" else "bin")
    python = executable_directory / ("python.exe" if os.name == "nt" else "python")
    run_command(
        [str(python), "-I", "-B", "-m", "pip", "install", "--no-index", "--no-deps",
         "--disable-pip-version-check", str(built_distributions.wheel)],
        tmp_path,
    )
    modules = [relative.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
               for relative in sorted(built_distributions.wheel_sources)]
    # PathFinder traverses namespace search paths without executing backend
    # package initializers, which intentionally have optional runtime imports.
    probe = """
import importlib.resources
import json
import sys
from importlib.machinery import PathFinder
from importlib.metadata import version
from pathlib import Path
from types import ModuleType
import evoagentx
import macp

prefix = Path(sys.prefix).resolve()
for name in json.load(sys.stdin):
    search = sys.path
    parts = name.split('.')
    for index in range(1, len(parts) + 1):
        qualified = '.'.join(parts[:index])
        spec = PathFinder.find_spec(qualified, search)
        assert spec is not None, qualified
        if index < len(parts):
            assert spec.submodule_search_locations is not None, qualified
            search = list(spec.submodule_search_locations)
            if qualified not in sys.modules:
                parent = ModuleType(qualified)
                parent.__spec__ = spec
                parent.__path__ = search
                sys.modules[qualified] = parent
    assert spec.origin is not None, name
    assert Path(spec.origin).resolve().is_relative_to(prefix), spec.origin
symbols = importlib.resources.files(evoagentx).joinpath('tools', 'financial_materials', 'stock_symbols.json')
assert json.loads(symbols.read_text(encoding='utf-8'))
assert not set(sys.modules).intersection({'openai', 'litellm', 'docker', 'pydantic'})
assert macp.__version__ == version('macp-platform')
print(macp.__version__)
"""
    probe_result = run_command(
        [str(python), "-I", "-B", "-c", probe], tmp_path,
        input_text=json.dumps(modules),
    )
    help_result = run_command([str(python), "-I", "-B", "-m", "macp", "--help"], tmp_path)
    assert "usage: macp" in help_result.stdout and not help_result.stderr
    console = executable_directory / ("macp.exe" if os.name == "nt" else "macp")
    version_result = run_command([str(console), "--version"], tmp_path)
    assert version_result.stdout.strip() == f"macp {probe_result.stdout.strip()}"


def test_sdist_rebuilds_a_complete_wheel(
    built_distributions: DistributionArtifacts, tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    with tarfile.open(built_distributions.sdist, "r:gz") as archive:
        for member in archive.getmembers():
            relative = PurePosixPath(member.name)
            assert not relative.is_absolute() and ".." not in relative.parts
            assert member.isfile() or member.isdir()
            destination = source.joinpath(*relative.parts)
            destination.resolve().relative_to(source.resolve())
            if member.isdir():
                destination.mkdir(parents=True, exist_ok=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                stream = archive.extractfile(member)
                assert stream is not None
                with stream:
                    destination.write_bytes(stream.read())
    project = next(path for path in source.iterdir() if path.is_dir())
    output = tmp_path / "rebuilt-wheel"
    output.mkdir()
    run_command(
        [sys.executable, "-I", "-B", "-c", (
            "import sys; from setuptools import build_meta; build_meta.build_wheel(sys.argv[1])"
        ), str(output)],
        project,
    )
    with ZipFile(next(output.glob("*.whl"))) as archive:
        for relative, original in built_distributions.wheel_sources.items():
            assert archive.read(relative) == original.read_bytes(), relative
        assert archive.read(SYMBOL_DATA) == (built_distributions.source / SYMBOL_DATA).read_bytes()
