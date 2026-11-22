"""Run the two real RFT-05 backend gates and retain a fresh, same-run evidence bundle.

No install, image build/pull, daemon startup or alternate execution backend. Supply
the immutable ID from a trusted local build/load, not a hash guessed from a tag.
Only the backend can pass here; D's rendered view requires a separate observation.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "macp-sandbox:week2"
C_SUITE = "tests/macp/integration/test_workspace_isolation.py"
A_SUITE = "tests/macp/integration/test_fixture_host.py"
A_CASE = "test_original_inclusive_sum_through_real_workspace_docker"


def sources():
    fixed = [C_SUITE, A_SUITE, "sandbox/Dockerfile", "tests/data/workspace/coder_inclusive_sum.json",
             "scripts/verify_rft05_backend.py", "pyproject.toml"]
    files = {ROOT / f for f in fixed} | set((ROOT / "src/macp").rglob("*.py"))
    return {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(files)}


def required_cases():
    # Each function in this module is marked 'sandbox' at module level.
    tree = ast.parse((ROOT / C_SUITE).read_text(encoding="utf-8"))
    return {("test_workspace_isolation", n.name) for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")} | {
                ("test_fixture_host", A_CASE)
            }


def read_counts(xml):
    cases = list(ET.parse(xml).getroot().iter("testcase"))
    names = [(case.get("classname", "").split(".")[-1], case.get("name")) for case in cases]
    required = required_cases()
    counts = {k: sum(case.find(k) is not None for case in cases) for k in ("skipped", "failure", "error")}
    return {
        **counts, "collected": len(cases), "required": len(required),
        "passed": len(cases) - sum(counts.values()),
        "exact_required_set": set(names) == required and len(names) == len(required),
    }


def verified_demo(data, image_id):
    try:
        binding, (coding,), (root,) = data["claim"]["binding"], data["coding_stages"], data["root_checks"]
        stage, handoff = coding["stage"], coding["handoff"]
        (check,), (patch,) = handoff["checks"], handoff["artifact_refs"]
        origin = {"backend": "docker", "image_id": image_id}
        return bool(
            data["isolated_repair"] == "root_verified" and data["run_state"] == "succeeded"
            and data["model_requests"] == 6 and data["coder_tool_requests"] == 3
            and data["image_id"] == image_id and data["worker_error"] is None
            and binding["run_id"] == stage["run_id"] == handoff["run_id"] == root["run_id"]
            and stage["verdict"] == "accepted" and stage["check_origin"] == root["check_origin"] == origin
            and root["root_final_validation"] == "accepted" and root["operation_id"] != check["operation_id"]
            and stage["handoff_id"] == handoff["handoff_id"] == root["handoff_id"]
            and stage["report_operation_id"] == root["source_report_operation_id"]
            and root["candidate_snapshot"] == stage["candidate_snapshot"] == check["checked_snapshot"]
            and stage["artifact_refs"] == root["artifact_refs"] == [patch]
            and patch["artifact_id"] and patch["content_hash"]
            and check["exit_code"] == root["observation"]["exit_code"] == 0
        )
    except (KeyError, TypeError, ValueError):
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trusted-image-id", help="Immutable sha256 ID recorded by the trusted image builder.")
    args = parser.parse_args()
    if args.trusted_image_id and not re.fullmatch(r"sha256:[0-9a-f]{64}", args.trusted_image_id):
        parser.error("Expected a full sha256 image ID.")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    out = ROOT / ".macp/week-02-member-a" / ("rft05-" + stamp)
    state = ROOT / ".macp" / ("rft05-state-" + stamp)  # Never include private credentials in the logs.
    out.mkdir(parents=True, exist_ok=False)
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONIOENCODING": "utf-8"}
    for key in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "MACP_SANDBOX_IMAGE"):
        env.pop(key, None)
    report = {"started_utc": stamp, "image_tag": IMAGE, "trusted_image_id": args.trusted_image_id,
              "backend": "NOT RUN", "rendered_view": "NOT RUN", "commands": []}

    def write_json(name, value):
        (out / name).write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")

    def run(name, argv, timeout=30):
        try:
            done = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, stdin=subprocess.DEVNULL,
                                  text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
            code, stdout, stderr = done.returncode, done.stdout, done.stderr
        except (OSError, subprocess.TimeoutExpired) as exc:
            code, stdout, stderr = -1, "", type(exc).__name__ + ": " + str(exc)
        (out / (name + ".stdout")).write_text(stdout, encoding="utf-8")
        (out / (name + ".stderr")).write_text(stderr, encoding="utf-8")
        report["commands"].append({"name": name, "argv": argv, "exit": code,
                                   "stdout": name + ".stdout", "stderr": name + ".stderr"})
        write_json("results.json", report)
        return code, stdout.strip()

    def finish(result, reason):
        report.update(backend=result, reason=reason, finished_utc=datetime.now(UTC).isoformat())
        write_json("results.json", report)
        print(f"RFT-05 backend: {result} ({reason}); D view: NOT RUN\nEvidence: {out}", flush=True)
        return {"PASS": 0, "FAIL": 1, "NOT RUN": 2}[result]

    manifest = sources()
    write_json("worktree-sha256.json", manifest)
    report["worktree_manifest"] = "worktree-sha256.json"
    _, report["git_head"] = run("git-head", ["git", "rev-parse", "HEAD"])
    run("git-status", ["git", "status", "--short", "--branch"])
    run("docker-context", ["docker", "context", "show"])
    _, configured = run("docker-endpoint", ["docker", "context", "inspect", "--format",
                                             '{{(index .Endpoints "docker").Host}}'])
    endpoint = configured if env.get("DOCKER_CONTEXT") else env.get("DOCKER_HOST") or configured
    if not endpoint.lower().startswith(("unix:///", "npipe:////./pipe/")):
        return finish("NOT RUN", "local_docker_endpoint_required")
    env.pop("DOCKER_CONTEXT", None)
    env["DOCKER_HOST"] = endpoint
    report["local_endpoint"] = endpoint
    version_code, version = run("docker-version", ["docker", "version", "--format",
                                                   "{{.Client.Version}} {{.Server.Version}} {{.Server.Os}}"])
    if version_code == 0 and version.split()[-1:] != ["linux"]:
        return finish("NOT RUN", "linux_docker_engine_required")
    inspect = ["docker", "image", "inspect", "--format", "{{.Id}} {{.Os}} {{.Architecture}}", IMAGE]
    image_code, image = run("docker-image", inspect)
    image_id = image.split()[0] if image_code == 0 and image else None
    report["image_id"] = image_id
    if image_id is not None:
        if image_id != args.trusted_image_id or image.split()[1:2] != ["linux"]:
            return finish("NOT RUN", "linux_image_does_not_match_a_trusted_build_id")
        env["MACP_SANDBOX_IMAGE"] = image_id  # C suite uses the same immutable image.
    report["retained_demo_state"] = str(state)
    xml = out / "sandbox.xml"
    # Docker and the offline runner may use different OS accounts. Do not
    # reuse pytest's shared per-user temp root (or an existing --basetemp).
    scratch = ROOT / ".macp" / ("rft05-pytest-" + stamp)
    scratch.mkdir(mode=0o700, exist_ok=False)
    demo_code, demo = run("fixture-demo", [sys.executable, "-m", "macp.workspace", "demo", "--provider", "fake",
                                           "--fixture", "inclusive-sum", "--retain-state", str(state),
                                           *(["--image", image_id] if image_id else [])], timeout=600)
    test_code, _ = run("sandbox-pytest", [sys.executable, "-m", "pytest", "-q", "-rs", "-m", "sandbox",
                                          C_SUITE, A_SUITE, "--basetemp=" + str(scratch / "new"),
                                          "--junitxml=" + str(xml)], timeout=900)
    try:
        counts = read_counts(xml)
    except (ET.ParseError, OSError):
        return finish("FAIL", "missing_or_unreadable_sandbox_junit")
    report["sandbox"] = counts
    try:
        data = json.loads(demo)
        if not isinstance(data, dict):
            data = {}
    except ValueError:
        data = {}
    report["run_id"] = data.get("claim", {}).get("binding", {}).get("run_id")
    report["work_item_id"] = data.get("work_item_id")
    if sources() != manifest:
        return finish("FAIL", "worktree_changed_during_verification")
    if test_code != 0 or counts["failure"] or counts["error"]:
        return finish("FAIL", "sandbox_tests_failed")
    if version_code != 0 or image_id is None:
        blocked = "local_docker_engine_unavailable" if version_code else "local_fixture_image_unavailable"
        diagnostic = (out / "fixture-demo.stderr").read_text(encoding="utf-8")
        if (demo_code == 1 and not data and f"Fixture NOT RUN: {blocked}." in diagnostic
                and counts["exact_required_set"] and counts["skipped"] == counts["required"]):
            return finish("NOT RUN", "local_linux_engine_unavailable" if version_code else "trusted_local_image_unavailable")
        return finish("FAIL", "unexpected_execution_or_incomplete_selection_at_preflight")
    if demo_code != 0 or not verified_demo(data, image_id):
        return finish("FAIL", "fixture_did_not_verify_a_real_root")
    if not counts["exact_required_set"] or counts["skipped"]:
        return finish("NOT RUN", "not_every_required_isolation_case_executed")
    if run("image-after", inspect) != (0, image):
        return finish("FAIL", "fixture_image_changed_during_verification")
    return finish("PASS", "real_fixture_and_every_required_isolation_case_passed")


if __name__ == "__main__":
    raise SystemExit(main())
