"""D's RFT-09 acceptance: lose the actual host process at a durable boundary."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import pytest


def post(service, token, endpoint, **body):
    return service.request(token, "POST", endpoint, json.dumps(body).encode())["data"]


def stop_at_boundary(database: Path, boundary: str) -> None:
    from macp.workspace.service import WorkspaceService

    token, claim = json.load(sys.stdin)
    work = claim["work_item_id"]
    with WorkspaceService(database) as service:

        def stop(*_args, **_kwargs):
            command = service.workspace.command_for_item(work)
            with service.runtime.transaction() as tx:
                intake = tx.find_intake(
                    service.setup.workspace.project_id,
                    command.actor_id,
                    command.intake_key,
                )
            snapshot = {
                "command": command.command_id,
                "intake_key": command.intake_key,
                "budget": command.budget.model_dump(mode="json"),
                "deadline": command.model_dump(mode="json")["deadline_at"],
                "run": intake.run_id if intake else None,
                "bound": bool(service.workspace.bindings(work)),
            }
            if boundary == "before_projection":
                (binding,) = service.workspace.bindings(work)
                snapshot["durable_child"] = service.runtime.get_task(
                    binding.task_id
                ).state
                snapshot["visible_outcome"] = service.request(
                    token, "GET", "/v1/item?work_item_id=" + work
                )["data"]["execution_outcome"]
            print(json.dumps(snapshot), flush=True)
            os._exit(
                73
            )  # Test child only. Do not close SQLite or unwind service handlers.

        if boundary in {"after_claim", "after_intake"}:
            destination, method = (
                (service.bridge, "reconcile")
                if boundary == "after_claim"
                else (service.workspace, "bind")
            )
            with patch.object(destination, method, stop):
                post(service, token, "/v1/claims", **claim)
        elif boundary == "before_projection":
            post(service, token, "/v1/claims", **claim)
            item = service.request(token, "GET", "/v1/item?work_item_id=" + work)[
                "data"
            ]
            # Trusted scripted worker. A prose-only completion durably fails its check.
            response = json.dumps(
                {
                    "kind": "report_result",
                    "args": {
                        "artifact_ids": [],
                        "check_operation_ids": [],
                        "summary": "Completed without a test result.",
                        "claimed_outcome": "completed",
                        "remaining_issues": [],
                    },
                }
            )
            with (
                patch.object(
                    service.bridge,
                    "dispatch_fake",
                    lambda key: service.bridge.run_fake_turn(key, response),
                ),
                patch.object(service.bridge, "project_notifications", stop),
            ):
                post(
                    service,
                    token,
                    "/v1/start",
                    work_item_id=work,
                    expected_revision=item["revision"],
                    idempotency_key="start-recovery-check",
                )
        raise AssertionError("The requested checkpoint was not reached.")


@pytest.mark.parametrize(
    "boundary", ["after_claim", "after_intake", "before_projection"]
)
def test_process_exit_recovers_same_work_without_replay(
    tmp_path, boundary, record_property
):
    pytest.importorskip("macp.workspace.service")
    from macp.workspace.service import WorkspaceService

    database = tmp_path / "workspace.sqlite3"
    with WorkspaceService(database) as setup:
        token = setup.setup.tokens[setup.setup.members[0].user_id]
        source = post(
            setup,
            token,
            "/v1/messages",
            thread_id=setup.setup.thread.thread_id,
            body="Exercise host recovery.",
            idempotency_key="recovery-message",
        )
        item = post(
            setup,
            token,
            "/v1/items",
            source_message_id=source["message_id"],
            objective="Record the recovery outcome.",
            idempotency_key="recovery-item",
        )
    work = item["work_item_id"]
    claim = {
        "work_item_id": work,
        "expected_revision": item["revision"],
        "idempotency_key": "recovery-claim",
    }
    child = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), str(database), boundary],
        input=json.dumps([token, claim]),
        capture_output=True,
        text=True,
        check=False,
        timeout=45,
    )
    assert child.returncode == 73, child.stderr
    before = json.loads(child.stdout)
    assert (before["run"] is None) == (boundary == "after_claim")
    assert before["bound"] == (boundary == "before_projection")
    if boundary == "before_projection":
        assert (
            before["durable_child"] == "failed"
            and before["visible_outcome"] != "failed"
        )
    snapshots = []
    for _ in range(3):
        with WorkspaceService(database) as reopened:
            replay = post(reopened, token, "/v1/claims", **claim)
            assert replay["command"]["command_id"] == before["command"]
            binding = replay["binding"]
            assert binding["intake_key"] == before["intake_key"]
            assert replay["command"]["budget"] == before["budget"]
            assert replay["command"]["deadline_at"] == before["deadline"]
            if before["run"]:
                assert binding["run_id"] == before["run"]
            visible = reopened.request(token, "GET", "/v1/item?work_item_id=" + work)[
                "data"
            ]
            events = reopened.request(token, "GET", "/v1/events")["data"]["events"]
            assert sum(e["kind"] == "execution_bound" for e in events) == 1
            assert sum(e["kind"] == "runtime_message" for e in events) == int(
                boundary == "before_projection"
            )
            assert visible["execution_outcome"] == (
                "failed" if boundary == "before_projection" else "queued"
            )
            assert visible["delivery_state"] == "in_progress"
            assert reopened.bridge.controller.max_observed_model_concurrency == 0
            snapshots.append((binding, visible, events))
    original_binding, first_item, initial_events = snapshots[0]
    next_binding, second_item, next_events = snapshots[1]
    assert original_binding == next_binding
    assert next_events[: len(initial_events)] == initial_events
    extra = next_events[len(initial_events) :]
    if extra:
        # A newly bound intent can publish its first queued status on the next startup.
        assert boundary != "before_projection" and len(extra) == 1
        assert extra[0]["kind"] == "runtime_state" and extra[0]["work_item_id"] == work
        assert extra[0]["payload"]["run_id"] == binding["run_id"]
        assert (
            first_item["waiting_reason"]
            == second_item["waiting_reason"]
            == "explicit_start_required"
        )
    assert snapshots[1] == snapshots[2]
    for key in (
        "run_id",
        "work_item_id",
        "attempt_id",
        "claim_revision",
        "input_revision",
    ):
        record_property(key, str(binding[key]))
    record_property("intake_key", before["intake_key"])
    record_property("recovered_outcome", visible["execution_outcome"])
    record_property("event_counts", ",".join(str(len(view[2])) for view in snapshots))
    record_property(
        "board_revisions", ",".join(str(view[1]["revision"]) for view in snapshots)
    )


def test_competing_consumers_publish_one_durable_coder_handoff_and_result(
    tmp_path, monkeypatch, record_property
):
    pytest.importorskip("macp.workspace.service")
    from macp.workspace.store import WorkspaceStore
    from tests.macp.integration.test_workspace_evidence import (
        api_evidence,
        complete_coding,
        create_evidence_host,
    )

    host = create_evidence_host(tmp_path / "projection.sqlite3")
    with host.service:
        workspace = host.service.workspace
        project = workspace.project
        receipts = {}

        def race(binding, source, kind, payload, **changes):
            if kind != "runtime_coding_stage" and not (
                kind == "runtime_state" and payload["task_state"] == "succeeded"
            ):
                return project(binding, source, kind, payload, **changes)
            barrier = Barrier(2, timeout=8)

            def consume():
                with WorkspaceStore(host.database) as consumer:
                    barrier.wait()
                    return consumer.project(binding, source, kind, payload, **changes)

            with ThreadPoolExecutor(max_workers=2) as workers:
                futures = [workers.submit(consume) for _ in range(2)]
                outcomes = sorted(future.result(timeout=15) for future in futures)
            receipts.setdefault((source, kind), []).append(outcomes)
            return any(outcomes)

        monkeypatch.setattr(workspace, "project", race)
        complete_coding(host)
        view = api_evidence(host)
        (record,) = view["coding_stages"]
        assert (
            record["stage"]["verdict"] == "accepted"
            and view["task_state"] == "succeeded"
        )
        assert not view["delivery_accepted"]
        events = workspace.list_events(host.owner, host.owner.workspace_id)
        board = workspace.get_item(host.owner, host.item.work_item_id)
        assert host.service.bridge.project_evidence_status(host.item.work_item_id) == 0
        assert not host.service.bridge.project_status(host.item.work_item_id)
        assert sorted(kind for _, kind in receipts) == [
            "runtime_coding_stage",
            "runtime_state",
        ]
        assert (
            record["stage"]["report_operation_id"],
            "runtime_coding_stage",
        ) in receipts
        for outcomes in receipts.values():
            assert len(outcomes) >= 2
            assert outcomes[0] == [False, True]
            assert all(result == [False, False] for result in outcomes[1:])
        assert workspace.list_events(host.owner, host.owner.workspace_id) == events
        assert workspace.get_item(host.owner, host.item.work_item_id) == board
        assert sum(e.kind == "runtime_coding_stage" for e in events["events"]) == 1
        assert (
            sum(
                e.kind == "runtime_state" and e.payload["task_state"] == "succeeded"
                for e in events["events"]
            )
            == 1
        )
        record_property("work_item_id", host.item.work_item_id)
        record_property("run_id", record["stage"]["run_id"])
        record_property("handoff_id", record["handoff"]["handoff_id"])
        record_property("report_operation_id", record["stage"]["report_operation_id"])


if __name__ == "__main__":
    stop_at_boundary(Path(sys.argv[1]), sys.argv[2])
