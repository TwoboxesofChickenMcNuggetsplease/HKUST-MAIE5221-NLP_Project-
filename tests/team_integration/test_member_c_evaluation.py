"""Explicit C+D branch compatibility checks; no scheduler or Docker claim.

Run in a checkout containing C's tools and D's local changes. This file is
outside the default D-only testpaths because C is not merged into D. Missing C
or jsonschema is a collection error, never a skipped or passing integration.
Handlers execute only fixed, hash-verified repository fixture code locally.
"""

import hashlib
import json
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import jsonschema  # noqa: F401 - Required for the real broker validation boundary.
import pytest

from macp.contracts.domain import (
    ArtifactRef,
    Grant,
    ScopeRequest,
    SnapshotRef,
    derive_operation_id,
)
from macp.contracts.handoff import CheckEvidence, HandoffResult
from macp.evaluation.fixtures import default_manifest_path, load_fixture_registry
from macp.evaluation.scoring import score_handoff
from macp.telemetry.summary import (
    AttemptSummary,
    RunSummary,
    export_run,
    load_run_export,
)
from macp.telemetry.tool_results import tool_result_to_observation

# C is a separate opt-in dependency until its branch is integrated into D.
# isort: split
from macp.tools.broker import ToolBroker
from macp.tools.registry import ToolDefinition, ToolRegistry
from macp.tools.result import ToolResult


def identity(prefix):
    return f"{prefix}_{uuid4().hex}"


@pytest.mark.parametrize(
    "scenario, expected, handler_count",
    [
        ("correct", "accepted", 1),
        ("incorrect", "rejected", 1),
        ("denied", "rejected", 0),
        ("unavailable", "rejected", 0),
        ("handler_error", "rejected", 1),
        ("resource_denied", "rejected", 0),
    ],
)
def test_real_broker_evidence_reaches_d(scenario, expected, handler_count, tmp_path):
    started = time.perf_counter()
    fixture, *_ = load_fixture_registry()
    workspace = tmp_path / "fixture"
    shutil.copytree(fixture.root / "initial", workspace)
    shutil.copytree(fixture.root / "public_tests", workspace / "public_tests")
    filename = fixture.files[0].split("/", 1)[1]
    solution = "incorrect" if scenario == "incorrect" else "correct"
    shutil.copy2(fixture.root / "solutions" / solution / filename, workspace / filename)
    content_hash = hashlib.sha256((workspace / filename).read_bytes()).hexdigest()
    snapshot = SnapshotRef(
        snapshot_id=identity("snapshot"),
        content_hash=content_hash,
        revision="fixed_fixture_probe_v1",
    )
    artifact = ArtifactRef(artifact_id=identity("artifact"), content_hash=content_hash)
    run_id, task_id, attempt_id, agent_id = (
        identity(p) for p in ("run", "task", "attempt", "agent")
    )
    operation_id = derive_operation_id(attempt_id, 0, 0)
    resource_id = identity("resource")
    calls = []

    def handler(resource_id):
        calls.append(resource_id)
        if scenario == "handler_error":
            raise RuntimeError("Controlled handler failure.")
        process = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "pytest", "-q", fixture.public_test],
            cwd=workspace,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        return ToolResult(
            operation_id=operation_id,
            ok=process.returncode == 0,
            stdout=process.stdout,
            stderr=process.stderr,
            exit_code=process.returncode,
            artifact_ids=[artifact.artifact_id],
            safe_summary="Actual fixed-fixture test.",
        )

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="fixture.check",
            description="Check trusted repository fixture code locally.",
            parameters={
                "type": "object",
                "properties": {"resource_id": {"type": "string"}},
                "required": ["resource_id"],
                "additionalProperties": False,
            },
            resource_parameter="resource_id",
            resource_access="read",
        ),
        handler,
        availability_probe=lambda: scenario != "unavailable",
    )
    grant = Grant(
        grant_id=identity("grant"),
        issuer_id=identity("user"),
        subject_id=agent_id,
        project_id=identity("project"),
        run_id=run_id,
        tool_capabilities=() if scenario == "denied" else ("fixture.check",),
        readable_resources=() if scenario == "resource_denied" else (resource_id,),
        delegable_subset=ScopeRequest(),
        expires_at=datetime.now(UTC) + timedelta(minutes=2),
        policy_version="mvp_policy_v1",
    )
    result = ToolBroker(registry).dispatch(
        operation_id, "fixture.check", {"resource_id": resource_id}, grant
    )
    assert len(calls) == handler_count
    if scenario in {"correct", "incorrect"}:
        assert result.exit_code == (0 if scenario == "correct" else 1)
        assert result.error_code is None
    else:
        assert (
            result.error_code
            == {
                "denied": "UNAUTHORIZED",
                "resource_denied": "UNAUTHORIZED",
                "unavailable": "TOOL_UNAVAILABLE",
                "handler_error": "HANDLER_ERROR",
            }[scenario]
        )
    observation = tool_result_to_observation(
        result.model_dump(), expected_operation_id=operation_id
    )
    if scenario in {"denied", "unavailable", "resource_denied"}:
        assert observation.exit_code is None and observation.stdout is None
    check = CheckEvidence(**observation.model_dump(), checked_snapshot=snapshot)
    evidence_root = (
        Path(__file__).resolve().parents[2] / ".macp/team-evidence" / scenario
    )
    evidence_root.mkdir(parents=True, exist_ok=True)
    check_path = evidence_root / f"{operation_id}.json"
    check_path.write_text(check.model_dump_json(indent=2), encoding="utf-8")
    handoff = HandoffResult(
        handoff_id=identity("handoff"),
        run_id=run_id,
        task_id=task_id,
        attempt_id=attempt_id,
        generation=0,
        summary="Fixture probe complete.",
        artifact_refs=(artifact,),
        base_snapshot=snapshot,
        changed_files=(filename,),
        checks=(check,),
        unresolved_issues=(),
        worker_exit_reason="completed",
        proposed_next_action="Review actual broker evidence.",
    )

    def resolve(key):
        stored = CheckEvidence.model_validate_json(
            check_path.read_text(encoding="utf-8")
        )
        return stored if stored.operation_id == key else None

    verdict = score_handoff(
        fixture.fixture_id,
        handoff,
        snapshot,
        resolve,
        lambda h, s: (
            h == handoff
            and s == snapshot
            and hashlib.sha256((workspace / filename).read_bytes()).hexdigest()
            == content_hash
        ),
    )
    assert verdict.outcome == expected
    summary = RunSummary(
        run_id=run_id,
        fixture_id=fixture.fixture_id,
        fixture_hash=hashlib.sha256(default_manifest_path().read_bytes()).hexdigest(),
        evidence_mode="deterministic",
        elapsed_seconds=time.perf_counter() - started,
        attempts=(
            AttemptSummary(
                task_id=task_id,
                attempt_id=attempt_id,
                agent_id=agent_id,
                generation=0,
                worker_exit_reason="completed",
                schema_valid=True,
                acceptance=verdict.outcome,
                elapsed_seconds=time.perf_counter() - started,
                failures=() if expected == "accepted" else (scenario,),
                handoff=handoff,
            ),
        ),
    )
    assert load_run_export(export_run(summary, evidence_root)) == summary
    (evidence_root / f"{run_id}.json").write_text(
        json.dumps(
            {
                "scope": "Real C broker and D scorer; trusted local fixture, no runtime or sandbox",
                "operation_id": operation_id,
                "run_id": run_id,
                "scenario": scenario,
                "handler_calls": len(calls),
                "outcome": verdict.outcome,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
