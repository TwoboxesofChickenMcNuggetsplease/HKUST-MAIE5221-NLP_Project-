"""Record implemented real Docker cases without treating skips as acceptance."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_CASES = frozenset(
    {
        "test_runs_as_the_unprivileged_identity",
        "test_root_filesystem_is_read_only",
        "test_network_is_disabled",
        "test_workspace_quota_is_enforced",
        "test_timeout_kills_the_container",
        "test_container_is_removed_after_the_run",
        "test_declared_artifact_is_exported",
        "test_stdout_and_stderr_are_captured_separately",
    }
)
REQUIRED_FIXTURE_CANCEL_CASE = "test_running_local_fixture_is_removed_before_cancel_is_confirmed"
REQUIRED_REPAIR_CASES = {
    f"test_public_checks_in_docker[{solution}-{fixture}]"
    for fixture in ("inclusive-sum", "display-name")
    for solution in ("correct", "incorrect")
}


def inspect_junit(path: Path) -> dict[str, object]:
    """Require pinned isolation and fixture cases and reject incomplete suites."""
    root = ElementTree.parse(path).getroot()
    cases = list(root.iter("testcase"))
    observed = {
        (case.get("classname", "").rsplit(".", 1)[-1], case.get("name"))
        for case in cases
    }
    required = {("test_workspace_isolation", name) for name in REQUIRED_CASES}
    required.update(("test_docker_repair_fixtures", name) for name in REQUIRED_REPAIR_CASES)
    required.add(("test_docker_repair_fixtures", "test_published_report_reference_reaches_evaluator"))
    required.add(("test_fixture_port", REQUIRED_FIXTURE_CANCEL_CASE))
    return {
        "selected": len(cases),
        "passed": sum(
            not any(case.find(tag) is not None for tag in ("failure", "error", "skipped"))
            for case in cases
        ),
        "failed": sum(case.find("failure") is not None for case in cases),
        "errors": sum(case.find("error") is not None for case in cases),
        "skipped": sum(case.find("skipped") is not None for case in cases),
        "missing_required_cases": sorted(name for _, name in required - observed),
    }


def sandbox_cases_passed(exit_code: int, counts: dict[str, object]) -> bool:
    return (
        exit_code == 0
        and counts["selected"] > 0
        and counts["selected"] == counts["passed"]
        and not counts["failed"]
        and not counts["errors"]
        and not counts["skipped"]
        and not counts["missing_required_cases"]
    )


def source_hashes() -> dict[str, str]:
    paths = set((ROOT / "src/macp").rglob("*.py"))
    paths.update((ROOT / "tests/macp/integration").rglob("*.py"))
    paths.update((ROOT / "tests/data/repair_fixtures").rglob("*.py"))
    paths.update(
        ROOT / name
        for name in (
            "sandbox/Dockerfile", "scripts/check_sandbox.py", "pytest.ini",
            "requirements-adapter.txt", ".github/workflows/ci.yml",
            ".github/actions/setup-sandbox-tests/action.yml",
            "tests/data/repair_fixtures/manifest.json",
        )
        if (ROOT / name).is_file()
    )
    return {
        path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(paths)
    }


def docker(*arguments: str) -> str:
    result = subprocess.run(
        ["docker", *arguments], capture_output=True, text=True, encoding="utf-8",
        errors="backslashreplace", timeout=30, check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Docker command failed.")
    return result.stdout.strip()


def english_log(value: str) -> str:
    """Preserve native diagnostics with reversible escapes in English artifacts."""
    return value.encode("ascii", errors="backslashreplace").decode("ascii")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--output", type=Path, default=ROOT / ".macp/sandbox-evidence")
    args = parser.parse_args()
    directory = args.output.resolve() / f"sandbox-{uuid4().hex}"
    directory.mkdir(parents=True, exist_ok=False)
    before = source_hashes()
    start = time.perf_counter()
    payload: dict[str, object] = {
        "schema_version": 1,
        "scope": "Implemented real Docker integration cases; not full RFT acceptance",
        "sandbox_cases": "not_run",
        "runtime_gate": "not_run",
        "pilot_gate": "not_run",
        "live_gate": "not_run",
        "started_at": datetime.now(UTC).isoformat(),
        "python_version": platform.python_version(),
        "platform": sys.platform,
        "requested_image": args.image,
        "source_sha256": before,
    }
    existing: set[str] | None = None
    try:
        if not (ROOT / "src/macp/sandbox/docker.py").is_file():
            raise RuntimeError("C's Docker executor is not integrated.")
        payload["docker_version"] = json.loads(docker("version", "--format", "{{json .}}"))
        image_id = docker("image", "inspect", "--format", "{{.Id}}", args.image)
        payload["resolved_image_id"] = image_id
        existing = set(docker("ps", "-aq", "--no-trunc", "--filter", "label=macp.sandbox=1").splitlines())
        environment = os.environ.copy()
        environment["MACP_SANDBOX_IMAGE"] = image_id
        environment["PYTHONPATH"] = os.pathsep.join((str(ROOT / "src"), str(ROOT)))
        arguments = [
            sys.executable, "-m", "pytest", "-q", "--tb=short",
            "-c", str(ROOT / "pytest.ini"), "-m", "sandbox and not live",
            "-o", "junit_family=xunit1",
            str(ROOT / "tests/macp/integration"),
            "--junitxml", str(directory / "junit.xml"),
        ]
        payload["command"] = arguments
        payload["sandbox_cases"] = "failed"
        result = subprocess.run(
            arguments, cwd=ROOT, env=environment, capture_output=True, text=True,
            encoding="utf-8", errors="backslashreplace", timeout=600, check=False,
        )
        (directory / "stdout.txt").write_text(english_log(result.stdout), encoding="utf-8")
        (directory / "stderr.txt").write_text(english_log(result.stderr), encoding="utf-8")
        payload["pytest_exit_code"] = result.returncode
        counts = inspect_junit(directory / "junit.xml")
        payload["counts"] = counts
        # Numeric references keep native messages valid XML and English-only on disk.
        junit = directory / "junit.xml"
        junit.write_bytes(junit.read_text(encoding="utf-8").encode("ascii", errors="xmlcharrefreplace"))
        if sandbox_cases_passed(result.returncode, counts):
            payload["sandbox_cases"] = "passed"
    except (OSError, ValueError, RuntimeError, ElementTree.ParseError, subprocess.TimeoutExpired) as error:
        payload["error"] = str(error)
        if isinstance(error, subprocess.TimeoutExpired):
            for name, value in (("stdout", error.stdout), ("stderr", error.stderr)):
                if value is not None:
                    if isinstance(value, bytes):
                        value = value.decode("utf-8", errors="backslashreplace")
                    (directory / f"{name}.txt").write_text(english_log(value), encoding="utf-8")
    finally:
        if existing is not None:
            try:
                remaining = set(docker("ps", "-aq", "--no-trunc", "--filter", "label=macp.sandbox=1").splitlines())
                payload["new_remaining_containers"] = sorted(remaining - existing)
                if remaining - existing:
                    payload["sandbox_cases"] = "failed"
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                payload["cleanup_check_error"] = str(error)
                payload["sandbox_cases"] = "failed"
        payload["sources_unchanged"] = before == source_hashes()
        if not payload["sources_unchanged"]:
            payload["sandbox_cases"] = "failed"
        payload["finished_at"] = datetime.now(UTC).isoformat()
        payload["duration_seconds"] = time.perf_counter() - start
        (directory / "result.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        (directory / "report.md").write_text(
            "# Implemented Docker Case Evidence\n\n"
            f"Result: **{payload['sandbox_cases']}**\n\n"
            f"Counts: `{json.dumps(payload.get('counts'))}`\n\n"
            "Runtime, complete RFT isolation, browser, pilot and live gates are not established.\n",
            encoding="utf-8",
        )
    print(f"Evidence: {directory}")
    print(f"Implemented Docker cases: {payload['sandbox_cases']}")
    return 0 if payload["sandbox_cases"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
