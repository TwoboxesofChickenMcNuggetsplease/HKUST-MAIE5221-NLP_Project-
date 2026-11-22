"""Compare the browser with Member A's original retained RFT-05 run."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
STAMP = "20261122T064303660757Z"
RUN = "run_7032ef0e7d2a43938dc77f255ad312a8"
WORK = "workitem_214c1c72ab6149dfae5bb940e6f670dc"
IMAGE = "sha256:2e46f2e0f1e74d8bf85b1dbb11b55ba00a0656556f8ed736ca281eccd98583f5"
TEST = "tests/macp/e2e/test_workspace_views.py::test_retained_run_matches_cli_for_owner_and_member"
REFERENCE = {
    "Run": RUN,
    "Work item": WORK,
    "Execution": "succeeded",
    "Delivery": "in_progress",
    "Human acceptance": "No",
    "Candidate": "snapshot_c19fdcbe58b446fd94399e65c8bfe514",
    "Candidate hash": "eedb8c5e07b077cb0efbd7f6d224c7afdd4af71dbf20cf53d3cf86142288fdbf",
    "Patch": "artifact_e248369f21ef4d988c261bd9613689ca",
    "Patch hash": "46cb3b3694110ce2a2c6c8b8eade0b33f6e51d2eea29df45f97a1fb7cf2b02ff",
    "Coder check": "operation_c452795ff07e6faf98e9553c7973aeeb3b55204716408d101cd5c6998b8fb3d6",
    "Root check": "operation_d458d67a4ae334551b452bd166cb064ef7b61e499785dfc502e1cc8cde8ebe06",
}


def check(owner_root: Path, output: Path) -> tuple[str, str]:
    state = owner_root / ".macp" / f"rft05-state-{STAMP}"
    original = owner_root / ".macp/week-02-member-a" / f"rft05-{STAMP}"
    raw = original / "fixture-demo.stdout"
    required = [raw, original / "results.json", state / "workspace.sqlite3",
                state / "workspace.sqlite3.fixture-data/fixture-vault.sqlite3", state / "control/member-tokens.json"]
    if not all(path.is_file() for path in required) or not (state / "scratch").is_dir():
        return "NOT RUN", "The original demo receipt, database, vault, scratch and member control file must exist on the owning host."
    from verify_rft05_backend import verified_demo

    demo = json.loads(raw.read_bytes())
    backend = json.loads((original / "results.json").read_bytes())
    if (backend["backend"] != "PASS" or (backend["run_id"], backend["work_item_id"]) != (RUN, WORK)
            or backend["trusted_image_id"] != IMAGE or not verified_demo(demo, IMAGE)
            or Path(demo["retained_state"]).resolve() != state.resolve()):
        return "NOT RUN", "The original backend receipt or retained state does not match A's handoff."
    stage = demo["coding_stages"][0]
    patch = stage["handoff"]["artifact_refs"][0]
    saved = {
        "Run": stage["stage"]["run_id"], "Work item": demo["work_item_id"],
        "Candidate": stage["stage"]["candidate_snapshot"]["snapshot_id"],
        "Candidate hash": stage["stage"]["candidate_snapshot"]["content_hash"],
        "Patch": patch["artifact_id"], "Patch hash": patch["content_hash"],
        "Coder check": stage["handoff"]["checks"][0]["operation_id"],
        "Root check": demo["root_checks"][0]["operation_id"],
    }
    different = [name for name, actual in saved.items() if REFERENCE[name] != actual]
    if different:
        return "NOT RUN", "The retained record differs from A's published fields: " + ", ".join(different) + "."
    env = {**os.environ, "MACP_WORKBENCH_E2E": "1", "MACP_RETAINED_DEMO": str(raw),
           "MACP_EXPECTED_THREAD": "thread_323bb792f1684beca71696a42448c027",
           "MACP_BROWSER_EVIDENCE": str(output), "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT)])}
    env.pop("PYTEST_ADDOPTS", None)
    junit = output / "browser.xml"
    with (output / "browser.txt").open("wb") as log:
        result = subprocess.run([sys.executable, "-m", "pytest", "-q", "--tb=short", TEST, f"--junitxml={junit}"],
                                check=False, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=240)
    if result.returncode != 0 or not junit.is_file():
        return "INCOMPLETE", "Browser verification did not pass. See browser.txt and any captured fields.md."
    cases = ElementTree.parse(junit).findall(".//testcase")
    if len(cases) != 1 or any(cases[0].find(tag) is not None for tag in ("failure", "error", "skipped")):
        return "INCOMPLETE", "Expected one executed browser comparison with no skip or failure."
    if not all((output / name).is_file() for name in ("fields.md", "owner-view.png", "member-view.png", "host-trace.md")):
        return "INCOMPLETE", "The browser did not produce the complete field, screenshot and trace records."
    return "PASS", "Both member views, the authenticated CLI and A's original retained run agree. See fields.md."


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-root", type=Path, required=True, help="A checkout containing the original .macp state.")
    parser.add_argument("--output", type=Path, help="New directory for the comparison and masked screenshots.")
    args = parser.parse_args()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    target = (args.output or ROOT / ".macp" / ("rft05-browser-" + stamp)).resolve()
    try:
        target.mkdir(parents=True, exist_ok=False)
    except OSError:
        parser.exit(2, "Choose a new writable output directory.\n")
    try:
        status, reason = check(args.owner_root.resolve(), target)
    except (ImportError, OSError, ValueError, KeyError, IndexError, TypeError, ElementTree.ParseError, subprocess.TimeoutExpired) as exc:
        status, reason = "INCOMPLETE", f"Verification stopped ({type(exc).__name__}). Check the prerequisites and browser.txt."
    head = subprocess.run(["git", "-c", f"safe.directory={ROOT.as_posix()}", "rev-parse", "HEAD"],
                          cwd=ROOT, capture_output=True, text=True, check=False)
    commit = head.stdout.strip() if head.returncode == 0 else "unavailable"
    record = f"# RFT-05 original browser verification\n\n- Result: {status}\n- Run: `{RUN}`\n- Code checkout: `{commit}`\n- UTC: {stamp}\n\n{reason}\n"
    (target / "result.md").write_text(record, encoding="utf-8")
    fields = target / "fields.md"
    if not fields.exists():
        table = ["# Original-run field comparison", "", reason, "",
                 "| Field | A's recorded value | Browser |", "| --- | --- | --- |"]
        table.extend(f"| {name} | `{value}` | Unverified |" for name, value in REFERENCE.items())
        fields.write_text("\n".join(table) + "\n", encoding="utf-8")
    print(f"{status}: {reason}\nRecord: {target / 'result.md'}")
    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
