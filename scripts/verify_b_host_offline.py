"""Replay A's B handoff from this checkout. No live/Docker paths or course inputs."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = {
    "b_adapter": ["unit/test_midtest_b_adapter"],
    "mid_test_host": [
        "integration/test_midtest_b_host",
        "integration/test_midtest_host",
    ],
    "reviewer_lifecycle": ["integration/test_workspace_reviewer_note_lifecycle"],
    "existing_notes": [
        "integration/test_workspace_host_notes",
        "integration/test_workspace_note_artifact_privacy",
        "unit/test_teammate_notes",
    ],
    "accounting_and_controls": [
        "integration/test_workspace_export_accounting",
        "unit/test_workspace_request_accounting",
        "integration/test_workspace_review_pipeline",
        "integration/test_workspace_control_api",
    ],
}


def pick(record, fields):
    return {key: record[key] for key in fields.split()}


def evidence(xml: Path):
    """Project only successful test-owned observations, never JUnit logs/paths or model text."""
    suite = ET.parse(xml).getroot().find("testsuite")
    if suite is None or any(
        int(suite.attrib[k]) for k in ("failures", "errors", "skipped")
    ):
        raise ValueError(
            "Incomplete offline verification; no shareable report created."
        )
    owners = {p.split("/")[-1]: label for label, names in TESTS.items() for p in names}
    counts, mid, reviewer, accounting = Counter(), [], [], []
    for case in suite.findall("testcase"):
        counts[owners[case.attrib["classname"].split(".")[-1]]] += 1
        for prop in case.findall("./properties/property"):
            tag = prop.attrib["name"]
            if tag not in {
                "midtest_b_receipt",
                "rft08_reviewer_receipts",
                "legacy_request_count",
            }:
                continue
            data = json.loads(prop.attrib["value"])
            if tag == "midtest_b_receipt":
                if "receipts" not in data:
                    mid.append(
                        pick(
                            data,
                            "case transport hkgai wire_calls_observed_by_test durable_observation "
                            "durable_receipt replay_blocked",
                        )
                    )
                else:
                    mid.append(
                        {
                            **pick(data, "case hkgai"),
                            "receipts": [
                                pick(
                                    r,
                                    "outcome transport request_id target_role request_attempts request_sent http_status "
                                    "error_type role_prompt_sha256 question_sha256 history_count artifact_ref_count reply_chars",
                                )
                                for r in data["receipts"]
                            ],
                        }
                    )
            elif tag == "rft08_reviewer_receipts":
                rows = [
                    {
                        **pick(
                            r,
                            "run_id session_id request_id notes_version notes_sha256 request_attempts",
                        ),
                        "included_notes": [
                            pick(ref, "note_id version") for ref in r["included_notes"]
                        ],
                    }
                    for r in data["requests"]
                ]
                reviewer.append(
                    {
                        **pick(
                            data,
                            "provider check_backend peer_read_status peer_receipt_status peer_write_status "
                            "coder_requests_excluded actual_request_compared prior_receipts_unchanged",
                        ),
                        "requests": rows,
                    }
                )
            else:
                accounting.append(
                    pick(data, "case observed_model_requests reported_model_requests")
                )
    outcomes = {r["outcome"] for sample in mid for r in sample.get("receipts", ())}
    if (
        set(counts) != set(TESTS)
        or len(reviewer) != 1
        or not accounting
        or outcomes
        != {"publishable_text", "http_response", "preflight_not_sent", "send_unknown"}
        or not any(s.get("durable_observation") == "no_adapter_receipt" for s in mid)
    ):
        raise ValueError("Expected Mid Test, notes and accounting evidence is missing.")
    return {
        "passed_by_suite": dict(counts),
        "mid_test": mid,
        "reviewer_notes": reviewer[0],
        "legacy_counts": accounting,
    }


def main():
    state = ROOT / ".macp"
    state.mkdir(exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="d-b-offline-", dir=state))
    print(f"Offline verification (fresh output): {out}", flush=True)
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "HKGAI_API_KEY",
            "HKGAI_BASE_URL",
            "DEEPSEEK_API_KEY",
            "OPENAI_API_KEY",
            "PYTEST_ADDOPTS",
        }
    }
    env["PYTHONPATH"] = os.pathsep.join(map(str, (ROOT / "src", ROOT)))

    def output(*args):
        return subprocess.check_output(args, cwd=ROOT, env=env, text=True).strip()

    head = output("git", "rev-parse", "HEAD")
    clean = not output("git", "--no-optional-locks", "status", "--porcelain")
    freeze = json.loads(output(sys.executable, "scripts/check_week03_a_baseline.py"))
    xml = out / "local-junit.xml"
    paths = [f"tests/macp/{p}.py" for names in TESTS.values() for p in names]
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-m",
            "not sandbox and not live",
            "-o",
            "junit_family=legacy",
            "-o",
            "junit_logging=no",
            "--junitxml",
            str(xml),
            *paths,
        ],
        cwd=ROOT,
        env=env,
        check=True,
    )
    result = {
        "schema": "a-b-host-offline/1",
        "source_commit": head,
        "clean_checkout_at_start": clean,
        "hkgai_live": "not_run",
        "docker_this_run": "not_run",
        "week3_four_cells_this_run": "not_run",
        "freeze": pick(
            freeze,
            "entry_commit entry_files_checked protected_existing_files historic_b_frozen_v1_git_matches",
        ),
        **evidence(xml),
    }
    report = out / "evidence.json"
    with report.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(
            json.dumps(result, indent=2, ensure_ascii=True, allow_nan=False) + "\n"
        )
    print(f"Shareable metadata: {report}", flush=True)


if __name__ == "__main__":
    main()
