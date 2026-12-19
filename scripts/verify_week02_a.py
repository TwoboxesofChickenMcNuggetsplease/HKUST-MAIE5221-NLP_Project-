"""Reproduce Week 2 A's offline checks and preserve commands and raw output.

Use the project-installed Python 3.11 verification environment. This runner does
not install dependencies, call a live provider, start Docker, or claim a sandbox
gate. Evidence is written under the ignored .macp directory only.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import platform
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from time import monotonic


def client_date(value: str) -> str:
    """Require a complete ISO calendar date instead of a guessed acceptance day."""
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use a valid ISO date in YYYY-MM-DD form.") from exc
    if parsed.isoformat() != value:
        raise argparse.ArgumentTypeError("Use a valid ISO date in YYYY-MM-DD form.")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--focused", action="store_true", help="Run the new A cases only."
    )
    parser.add_argument(
        "--client-date", type=client_date, metavar="YYYY-MM-DD",
        help="Client acceptance date; defaults to the current system-local date.",
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    host_started = datetime.now().astimezone()
    label = "focused" if args.focused else "full"
    stamp = host_started.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    output = root / ".macp" / "week-02-member-a" / f"{label}-{stamp}"
    output.mkdir(parents=True, exist_ok=False)
    focused = [
        "tests/macp/unit/test_week02_a_baseline_sync.py",
        "tests/macp/unit/test_workspace_contracts.py",
        "tests/macp/unit/test_workspace_claims.py",
        "tests/macp/unit/test_workspace_store_security.py",
        "tests/macp/unit/test_fixture_vault.py",
        "tests/macp/unit/test_fixture_patch.py",
        "tests/macp/unit/test_coder_proposals.py",
        "tests/macp/unit/test_fixture_demo_retention.py",
        "tests/macp/unit/test_local_fixture_docker.py",
        "tests/macp/integration/test_fixture_port.py",
        "tests/macp/integration/test_fixture_host.py",
        "tests/macp/integration/test_fixture_final.py",
        "tests/macp/integration/test_workspace_bridge.py",
        "tests/macp/integration/test_parent_child_flow.py",
        "tests/macp/integration/test_workspace_service.py",
        "tests/macp/integration/test_workspace_workflow.py",
        "tests/macp/integration/test_workspace_coder_pipeline.py",
        "tests/macp/integration/test_workspace_claim_race.py",
        "tests/macp/integration/test_workspace_dispatch.py",
        "tests/macp/integration/test_runtime_tool_dispatch.py",
        "tests/macp/integration/test_runtime_export_registration.py",
        "tests/macp/integration/test_runtime_evidence.py",
        "tests/macp/integration/test_runtime_evidence_security.py",
        "tests/macp/integration/test_workspace_evidence.py",
    ]
    commands = [
        (
            "pytest",
            [
                "-m",
                "pytest",
                "-q",
                "-m",
                "not sandbox and not live",
                *(focused if args.focused else ["tests/macp"]),
                f"--junitxml={output / 'pytest.xml'}",
            ],
        ),
        ("ruff", ["-m", "ruff", "check", "src/macp", "tests/macp", "scripts"]),
        ("english", ["scripts/check_english.py"]),
        ("artifacts", ["scripts/check_project_artifacts.py"]),
        ("baseline", ["scripts/check_week02_a_baseline.py"]),
        ("original-help", ["-m", "macp", "--help"]),
        ("workspace-help", ["-m", "macp.workspace", "--help"]),
        ("workspace-demo", ["-m", "macp.workspace", "demo", "--provider", "fake"]),
    ]
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(root / "src")
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    # The runner never opts into real execution, even if future tests/config or
    # inherited pytest arguments default to sandbox/live selection.
    environment.pop("PYTEST_ADDOPTS", None)
    for name in (
        "OPENAI_API_KEY",
        "DEEPSEEK_API_KEY",
        "HKGAI_API_KEY",
        "ANTHROPIC_API_KEY",
    ):
        environment.pop(name, None)
    git_head_command = ["git", "rev-parse", "--verify", "HEAD^{commit}"]
    git_head = subprocess.run(
        git_head_command, cwd=root, capture_output=True, text=True,
        encoding="utf-8", check=True, timeout=30, env={
            **environment,
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0",
        },
    ).stdout.strip()
    report = {
        "schema_version": "week02-a-verification/1",
        "client_acceptance_date": args.client_date or host_started.date().isoformat(),
        "client_acceptance_date_source": "explicit_argument" if args.client_date else "host_local_date",
        "host_local_date": host_started.date().isoformat(),
        "host_started_at_utc": host_started.astimezone(UTC).isoformat(),
        "git_head": git_head,
        "git_head_command": git_head_command,
        "python": sys.version,
        "executable": sys.executable,
        "platform": platform.platform(),
        "packages": {
            name: importlib.metadata.version(name)
            for name in ("pydantic", "pytest", "ruff", "macp-platform")
        },
        "commands": [],
        "execution_scope": "offline_only",
        "pytest_marker_expression": "not sandbox and not live",
        "sandbox": "not_run_offline_runner_excludes_sandbox",
        "live_provider": "not_run_offline_runner_excludes_live",
    }
    for name, arguments in commands:
        started = monotonic()
        result = subprocess.run(
            [sys.executable, *arguments],
            cwd=root,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=900,
            check=False,
        )
        (output / f"{name}.log").write_text(
            result.stdout + result.stderr, encoding="utf-8"
        )
        report["commands"].append(
            {
                "name": name,
                "argv": [sys.executable, *arguments],
                "exit_code": result.returncode,
                "duration_seconds": round(monotonic() - started, 3),
                "log": f"{name}.log",
            }
        )
        (output / "results.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8"
        )
        print(
            f"{name}: exit {result.returncode}; {output / (name + '.log')}", flush=True
        )
    print(f"Evidence: {output}", flush=True)
    return int(any(command["exit_code"] for command in report["commands"]))


if __name__ == "__main__":
    raise SystemExit(main())
