"""Run D-only offline acceptance and retain attributable raw test evidence.

This command exercises simulated host observations and actual trusted fixtures.
It does not establish A/B/C runtime, Docker, live-provider, or pilot acceptance.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import platform
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[1]
TESTS = (
    "tests/macp/unit/test_fixture_registry.py",
    "tests/macp/unit/test_handoff_scoring.py",
    "tests/macp/unit/test_run_summary.py",
    "tests/macp/unit/test_pilot_report.py",
    "tests/macp/unit/test_pipeline_pilot.py",
    "tests/macp/unit/test_tool_result_bridge.py",
    "tests/macp/unit/test_workspace_trace.py",
    "tests/macp/unit/test_evaluation_evidence_command.py",
    "tests/macp/unit/test_sandbox_evidence_command.py",
    "tests/macp/integration/test_evaluation_evidence_flow.py",
    "tests/macp/integration/test_fixed_fixture_evidence.py",
)


class EvidenceRecorder:
    """Count pytest phase outcomes directly rather than parsing console text."""

    def __init__(self) -> None:
        self.selected = 0
        self.collection_errors = 0
        self.collection_skips = 0
        self.deselected = 0
        self.reports: list[dict[str, object]] = []

    def pytest_addoption(self, parser: pytest.Parser) -> None:
        parser.addoption("--component-evidence-root", default=None)

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        self.selected = len(session.items)

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.failed:
            self.collection_errors += 1
        if report.skipped:
            self.collection_skips += 1

    def pytest_deselected(self, items: list[pytest.Item]) -> None:
        self.deselected += len(items)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        self.reports.append(
            {
                "test": report.nodeid,
                "phase": report.when,
                "outcome": report.outcome,
                "duration_seconds": report.duration,
            }
        )

    def counts(self) -> dict[str, int]:
        return {
            "selected": self.selected,
            "passed": sum(
                r["phase"] == "call" and r["outcome"] == "passed" for r in self.reports
            ),
            "failed": sum(
                r["phase"] == "call" and r["outcome"] == "failed" for r in self.reports
            ),
            "skipped": self.collection_skips
            + len({r["test"] for r in self.reports if r["outcome"] == "skipped"}),
            "deselected": self.deselected,
            "errors": self.collection_errors
            + sum(
                r["phase"] != "call" and r["outcome"] == "failed" for r in self.reports
            ),
        }


def source_hashes() -> dict[str, str]:
    paths = set((ROOT / "src/macp").rglob("*.py"))
    paths.update((ROOT / "tests/data/repair_fixtures").rglob("*.py"))
    paths.update(
        ROOT / path
        for path in (
            *TESTS,
            "tests/data/repair_fixtures/manifest.json",
            "scripts/check_evaluation.py",
            "scripts/check_sandbox.py",
            "pytest.ini",
        )
    )
    return {
        path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(paths)
    }


def component_gate_passed(
    exit_code: int, counts: dict[str, int], sources_unchanged: bool
) -> bool:
    return (
        exit_code == 0
        and counts["selected"] > 0
        and counts["passed"] == counts["selected"]
        and not counts["failed"]
        and not counts["errors"]
        and not counts["skipped"]
        and not counts["deselected"]
        and sources_unchanged
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / ".macp/d-evidence")
    args = parser.parse_args()
    run_id = f"d-components-{uuid4().hex}"
    directory = args.output.resolve() / run_id
    directory.mkdir(parents=True, exist_ok=False)
    recorder = EvidenceRecorder()
    stdout, stderr = io.StringIO(), io.StringIO()
    started = datetime.now(UTC).isoformat()
    hashes_before = source_hashes()
    arguments = [
        "-q",
        "--tb=short",
        "-c",
        str(ROOT / "pytest.ini"),
        "--component-evidence-root",
        str(directory / "scenarios"),
        *(str(ROOT / path) for path in TESTS),
    ]
    start = time.perf_counter()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        exit_code = int(pytest.main(arguments, plugins=[recorder]))
    elapsed = time.perf_counter() - start
    counts = recorder.counts()
    sources_unchanged = hashes_before == source_hashes()
    accepted = component_gate_passed(exit_code, counts, sources_unchanged)
    payload = {
        "schema_version": 1,
        "run_id": run_id,
        "scope": "D-only components: simulated observations and actual trusted fixed-fixture tests",
        "runtime_gate": "not_run",
        "sandbox_gate": "not_run",
        "live_gate": "not_run",
        "started_at": started,
        "finished_at": datetime.now(UTC).isoformat(),
        "python_version": platform.python_version(),
        "platform": sys.platform,
        "pytest_arguments": arguments,
        "pytest_exit_code": exit_code,
        "component_gate": "passed" if accepted else "failed",
        "duration_seconds": elapsed,
        "counts": counts,
        "test_phases": recorder.reports,
        "source_sha256": hashes_before,
        "sources_unchanged": sources_unchanged,
    }
    (directory / "stdout.txt").write_text(stdout.getvalue(), encoding="utf-8")
    (directory / "stderr.txt").write_text(stderr.getvalue(), encoding="utf-8")
    (directory / "result.json").write_text(
        json.dumps(payload, indent=2), encoding="utf-8"
    )
    (directory / "report.md").write_text(
        f"# D Component Acceptance\n\nRun: `{run_id}`\n\n"
        f"Component gate: {payload['component_gate']}\n\n"
        f"Counts: `{json.dumps(counts)}`\n\nDuration: {elapsed:.3f} seconds\n\n"
        "Runtime, sandbox, live, and actual pilot gates: not run.\n",
        encoding="utf-8",
    )
    print(stdout.getvalue())
    print(f"Evidence: {directory}")
    print(f"Component gate: {payload['component_gate']}; runtime gates remain not run.")
    return 0 if accepted else 1


if __name__ == "__main__":
    raise SystemExit(main())
