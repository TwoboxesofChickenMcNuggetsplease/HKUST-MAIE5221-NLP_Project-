"""Measure the shipped Docker fixture under the same claim limits in each scenario."""

import json
import os
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime

import pytest

from macp.workspace.fixture_host import DEFAULT_IMAGE, open_fixture_service
from tests.macp.integration.test_fixture_host import submit


@pytest.mark.sandbox
@pytest.mark.parametrize(("mode", "model_calls", "tool_calls"), [
    ("off", 6, 4), ("accept", 7, 4), ("request_changes", 14, 7),
])
def test_inclusive_sum_common_root_budget(tmp_path, record_property, mode, model_calls, tool_calls):
    database = tmp_path / "workspace.sqlite3"
    image = os.environ.get("MACP_SANDBOX_IMAGE", DEFAULT_IMAGE)
    with open_fixture_service(database, tmp_path / "scratch", image=image, review_mode=mode) as host:
        token = next(iter(host.setup.tokens.values()))
        post, start, binding = submit(host, token, model_budget=14)
        work, run = start["work_item_id"], binding["run_id"]
        record_property("work_item_id", work)
        record_property("run_id", run)
        command = post("start", **start)["command"]
        report = host.request(token, "GET", "/v1/export?run_id=" + run)["data"]
        evidence = host.request(token, "GET", "/v1/evidence?work_item_id=" + work)["data"]
        thread_id = host.setup.thread.thread_id
        claim = host.workspace.command_for_item(work)
        stages = host.workspace.stage_bindings(work)
        turns = list(host.workspace.coder_receipts(work, binding["attempt_id"]))
        for stage in stages:
            if stage.stage == "rework_coder":
                turns.extend(host.workspace.coder_receipts(work, stage.attempt_id))
            elif stage.stage in {"reviewer", "rework_reviewer"}:
                turn = host.workspace.review_turn_for(stage.attempt_id)
                assert turn is not None
                turns.append(turn)
        with host.runtime.transaction() as tx:
            root = tx.get_run(run)
        ops = [host.runtime.get_operation(entry.operation_id) for entry in host.runtime.list_outbox(run)
               if entry.kind == "execute"]
        pinned_image = host.origin.image_id

    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        usage = [json.loads(data) for data, in db.execute("SELECT data FROM usage WHERE run_id = ?", (run,))]
        reservations = {key: json.loads(data) for key, data in db.execute(
            "SELECT reservation_id, data FROM reservations WHERE run_id = ?", (run,)
        )}
        tasks = [json.loads(data) for data, in db.execute("SELECT data FROM tasks WHERE run_id = ?", (run,))]
        events = [json.loads(data) for data, in db.execute(
            "SELECT data FROM collab_events WHERE thread_id = ? ORDER BY sequence", (thread_id,)
        )]
        events = [event for event in events if event["work_item_id"] == work]

    assert command["state"] == "applied" and command["error_code"] is None
    assert root.budget == claim.budget and root.budget.model_dump() == {"max_model_calls": 14, "max_tokens": 8192}
    assert root.wall_deadline_at == claim.deadline_at
    assert (claim.deadline_at - claim.created_at).total_seconds() == 600
    assert all(record["root_ledger_id"] == root.root_ledger_id for record in reservations.values())
    model_reservations = {key for key, record in reservations.items() if record["kind"] == "model_request"}
    assert model_reservations == {row["reservation_id"] for row in usage}
    assert len(usage) == len(model_reservations) == model_calls == report["metrics"]["reported_model_requests"]
    for row in usage:
        reservation = reservations[row["reservation_id"]]
        assert all(row[key] == reservation[key] for key in ("task_id", "attempt_id", "generation", "request_id"))
        assert row["provider"] == "fake" and row["usage_source"] == "unavailable"
        assert row["actual_cost"] is None and row["total_tokens"] is None
    roles = {root.root_task_id: "root", binding["task_id"]: "coder"}
    roles.update({stage.task_id: stage.stage for stage in stages})
    assert {task["task_id"] for task in tasks} == set(roles)
    assert all(task["parent_task_id"] == (None if task["task_id"] == root.root_task_id else root.root_task_id)
               for task in tasks)
    observed = Counter(roles[row["task_id"]] for row in usage)
    assert Counter(
        turn.identity.request_id for turn in turns if turn.model_request and turn.model_request.request_attempts
    ) == Counter(row["request_id"] for row in usage)
    notes = [
        {
            "role": roles[turn.identity.task_id], "request_id": turn.identity.request_id,
            "notes_version": turn.notes_version, "notes_sha256": turn.notes_sha256,
            "included_notes": [ref.model_dump() for ref in turn.included_notes]
            if turn.included_notes is not None else None,
        }
        for turn in turns
    ]
    expected = {"coder": 6}
    if mode != "off":
        expected["reviewer"] = 1
    if mode == "request_changes":
        expected.update(rework_coder=6, rework_reviewer=1)
    assert observed == expected
    assert len(ops) == len({op.identity.operation_id for op in ops}) == tool_calls == report["metrics"]["tool_requests_recorded"]
    assert all(op.state == "completed" and op.result is not None for op in ops)
    final, = evidence["root_checks"]
    candidate = evidence["coding_stages"][-1]["stage"]
    assert final["check_origin"]["backend"] == "docker" and final["check_origin"]["image_id"] == pinned_image
    assert final["root_final_validation"] == "accepted" and final["candidate_snapshot"] == candidate["candidate_snapshot"]
    assert report["summary"]["root_state"] == "succeeded" and not report["summary"]["delivery_accepted"]
    observed_roles = {op.identity.operation_id: roles[op.fence.task_id] for op in ops}
    assert observed_roles[final["operation_id"]] == "root"
    coder_role = "rework_coder" if mode == "request_changes" else "coder"
    assert candidate["required_check_ids"] and all(observed_roles[key] == coder_role for key in candidate["required_check_ids"])

    submitted = next(e for e in events if e["kind"] == "work_item_submitted")
    verified = next(e for e in events if e["kind"] == "runtime_root_validation")
    elapsed = datetime.fromisoformat(verified["created_at"]) - datetime.fromisoformat(submitted["created_at"])
    facts = {
        "review_mode": mode, "fixture": "inclusive-sum", "image": pinned_image, "budget": root.budget.model_dump(),
        "root_ledger_id": root.root_ledger_id, "deadline": root.wall_deadline_at.isoformat(),
        "candidate": final["candidate_snapshot"], "coder_checks": candidate["required_check_ids"],
        "root_check": final["operation_id"], "observed_model_calls_by_role": dict(observed),
        "request_note_receipts": notes,
        "model_seconds": sum(row["duration_ms"] for row in usage) / 1000,
        "tool_calls": len(ops), "tool_seconds": sum(op.result.duration_ms for op in ops) / 1000,
        "submission_to_root_check_seconds": elapsed.total_seconds(), "summary": report["summary"],
        "tokens": report["metrics"]["total_tokens"], "actual_cost": report["metrics"]["actual_cost"],
    }
    record_property("fixture_measurements", json.dumps(facts, sort_keys=True))
