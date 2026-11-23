"""Week 3 coordinator integration; a synthetic tool boundary cannot accept delivery."""

from __future__ import annotations

import json
import os

import pytest
from test_fixture_host import BoundaryDouble, submit

from macp.runtime import review_stages
from macp.runtime.coder_proposals import read_handoff, read_patch
from macp.runtime.evidence import CheckOrigin
from macp.workspace import fixture_host
from macp.workspace.service import APIError


@pytest.mark.parametrize(
    ("mode", "budget", "checks"), [("accept", 7, 2), ("request_changes", 14, 3)]
)
def test_fixed_pair_uses_root_budget_and_never_accepts_synthetic_checks(
    tmp_path,
    week02_no_network,
    monkeypatch,
    mode,
    budget,
    checks,
):
    sandbox = BoundaryDouble()

    def open_host():
        return fixture_host._FixtureWorkspaceService(
            tmp_path / "db",
            tmp_path / "execution",
            sandbox,
            CheckOrigin(backend="test_double"),
            review_mode=mode,
        )

    with open_host() as service:
        token, other = service.setup.tokens.values()
        owner = service.workspace.member(
            service.setup.workspace.workspace_id, service.setup.members[0].user_id
        )
        post, start, binding = submit(service, token, model_budget=budget)
        item_id, run_id = start["work_item_id"], binding["run_id"]
        controller = service.bridge.controller
        receipt = service.bridge._receipt(service.workspace.command_for_item(item_id))
        observe = controller.commit_worker_turn

        def check_handoff(receipt, outcome, **kwargs):
            if outcome.decision.kind == "submit_handoff":
                graph = controller.load(receipt)
                target = review_stages.reviewer(controller, receipt, graph.round_index)
                assert target[0].state == "queued" and target[3].state == "pending"
                assert (
                    outcome.decision.args.target_task_id
                    == target[0].task_id
                    != graph.root_task.task_id
                )
            return observe(receipt, outcome, **kwargs)

        monkeypatch.setattr(controller, "commit_worker_turn", check_handoff)
        call = post("start", **start)
        assert (
            call["command"]["state"],
            call["command"]["error_code"],
            call["command"]["model_requests"],
        ) == ("applied", None, budget), call
        assert post("start", **start) == call
        assert len(sandbox.calls) == checks
        graph = controller.load(receipt)
        first = review_stages.review_record(controller, receipt, 0)
        last = review_stages.review_record(controller, receipt, graph.round_index)
        assert first and last
        assert last.report.decision.args.claimed_outcome == "completed"
        maps = service.workspace.stage_bindings(item_id)
        assert len(maps) == 2 + graph.round_index * 2
        assert len({m.attempt_id for m in maps}) == len(maps)
        assert (
            service.workspace.review_turn_for(last.turn.identity.attempt_id)
            == last.turn
        )
        assert (
            last.report.evidence.pair.coder.run.root_ledger_id
            == graph.run.root_ledger_id
        )
        assert (
            last.report.evidence.pair.reviewer.run.wall_deadline_at
            == graph.run.wall_deadline_at
        )
        assert last.report.evidence.pair.reviewer.grant.tool_capabilities == ()
        assert last.report.evidence.pair.reviewer.grant.writable_resources == ()
        patch, _ = read_patch(service.runtime, graph)
        assert next(
            e.rights for e in patch.acl if e.principal_id == graph.reviewer_agent_id
        ) == ("read",)
        assert (
            read_handoff(service.runtime, graph).args.target_task_id
            == graph.reviewer_task_id
        )
        assert all(
            child[0].parent_task_id == graph.root_task.task_id
            for child in controller.review_children(receipt)
        )
        if mode == "request_changes":
            assert first.report.decision.args.claimed_outcome == "partial"
            assert first.report.evidence.candidate != last.report.evidence.candidate
            assert first.report.evidence.snapshot != last.report.evidence.snapshot
            assert first.report.request.session_id != last.report.request.session_id
            assert len(controller.review_children(receipt)) == 3
            assert (
                b"# Include the final element"
                in sandbox.calls[-1].files["calculator.py"]
            )
        assert service.bridge.delivery_target(owner, item_id) is None
        assert service.workspace.work_item(item_id).delivery_state != "done"
        events = service.request(other, "GET", "/v1/events")["data"]["events"]
        assert last.report.evidence.candidate.artifact_id not in json.dumps(events)
        with pytest.raises(APIError, match="scope_denied"):
            service.request(other, "GET", "/v1/evidence?work_item_id=" + item_id)
        assert (
            service.bridge.evidence_view(owner, item_id)["root_checks"][
                0
            ].root_final_validation
            == "not_accepted"
        )
        assert run_id == receipt.run_id
    with open_host() as restored:
        receipt = restored.bridge._receipt(restored.workspace.command_for_item(item_id))
        assert (
            review_stages.review_record(
                restored.bridge.controller, receipt, graph.round_index
            )
            == last
        )
        assert restored.workspace.work_item(item_id).delivery_state != "done"
        assert len(sandbox.calls) == checks


def test_review_not_released_on_failed_coding_stage(tmp_path, week02_no_network):
    sandbox = BoundaryDouble(code=1)
    with fixture_host._FixtureWorkspaceService(
        tmp_path / "db",
        tmp_path / "execution",
        sandbox,
        CheckOrigin(backend="test_double"),
        review_mode="accept",
    ) as service:
        post, start, _ = submit(
            service, next(iter(service.setup.tokens.values())), model_budget=7
        )
        result = post("start", **start)["command"]
        assert result["model_requests"] == 6 and len(sandbox.calls) == 1
        receipt = service.bridge._receipt(
            service.workspace.command_for_item(start["work_item_id"])
        )
        assert (
            review_stages.review_record(service.bridge.controller, receipt, 0) is None
        )
        assert (
            service.workspace.work_item(start["work_item_id"]).delivery_state != "done"
        )


def test_human_revision_during_reviewer_keeps_charge_and_discards_proposal(
    tmp_path, week02_no_network, monkeypatch
):
    from macp.workspace import review_pipeline

    sandbox = BoundaryDouble()
    with fixture_host._FixtureWorkspaceService(
        tmp_path / "db",
        tmp_path / "execution",
        sandbox,
        CheckOrigin(backend="test_double"),
        review_mode="accept",
    ) as service:
        post, start, _ = submit(
            service, next(iter(service.setup.tokens.values())), model_budget=7
        )
        work_id = start["work_item_id"]
        owner = service.setup.members[0]
        original = review_pipeline._ReviewHost.authorize_workspace_turn

        def revise(host, inputs, identity, index, retry, phase):
            if phase == "result":
                item = service.workspace.work_item(work_id)
                post(
                    "clarifications",
                    work_item_id=work_id,
                    expected_revision=item.revision,
                    idempotency_key="late-review-update",
                    body="Recheck empty inputs.",
                )
            return original(host, inputs, identity, index, retry, phase)

        monkeypatch.setattr(
            review_pipeline._ReviewHost, "authorize_workspace_turn", revise
        )
        result = post("start", **start)["command"]
        assert result["state"] == "uncertain" and result["model_requests"] == 7
        receipt = service.bridge._receipt(service.workspace.command_for_item(work_id))
        _, _, _, attempt = review_stages.reviewer(service.bridge.controller, receipt, 0)
        turn = service.workspace.review_turn_for(attempt.attempt_id)
        assert turn.model_request.request_attempts == 1 and turn.input_revision == 1
        assert turn.error_code and turn.error_code != "worker_error"
        with service.runtime.transaction() as tx:
            assert (
                tx.get_reservation(turn.identity.budget_reservation_id).state
                == "uncertain"
            )
        assert service.workspace.work_item(work_id).input_revision == 2
        assert service.workspace.work_item(work_id).waiting_reason == (
            "input_superseded_outcome_unresolved_cancel_then_linked_item"
        )
        assert (
            review_stages.review_record(service.bridge.controller, receipt, 0) is None
        )
        assert (
            service.bridge.review_resume_point(owner, work_id) is None
            and len(sandbox.calls) == 1
        )


def test_export_excludes_a_legacy_zero_attempt_reviewer_row_after_restart(
    tmp_path, week02_no_network, monkeypatch
):
    from macp.adapters.fake import FakeProvider
    from macp.contracts.domain import Usage
    from macp.runtime.engine import stable_id
    from macp.workspace import review_pipeline
    from macp.workspace.models import StartWorkItem, utc_now

    class UnavailableReviewer(FakeProvider):
        async def async_generate(self, *args, **kwargs):
            raise RuntimeError("The Reviewer adapter was unavailable before sending.")

    sandbox = BoundaryDouble()

    def open_host():
        return fixture_host._FixtureWorkspaceService(
            tmp_path / "db",
            tmp_path / "execution",
            sandbox,
            CheckOrigin(backend="test_double"),
            review_mode="accept",
        )

    with open_host() as service:
        owner = service.setup.members[0]
        token = service.setup.tokens[owner.user_id]
        _, start, binding = submit(service, token, model_budget=7)
        work_id = start["work_item_id"]
        command, first = service.workspace.begin_start(
            owner, StartWorkItem.model_validate(start)
        )
        assert first
        with monkeypatch.context() as hooks:
            hooks.setattr(review_pipeline, "FakeProvider", UnavailableReviewer)
            outcome = service._start_workflow(work_id)
        assert (outcome.state, outcome.model_requests) == ("uncertain", 6)
        assert service.workspace.start_command(command.command_id).state == "dispatched"
        _, reviewer = service.workspace.stage_bindings(work_id)
        assert reviewer.stage == "reviewer"
        turn = service.workspace.review_turn_for(reviewer.attempt_id)
        assert turn.model_request.request_attempts == 0
        req = turn.identity
        # Earlier hosts wrote a usage row even when this receipt recorded no send.
        with service.runtime.transaction() as tx:
            hold = tx.get_reservation(req.budget_reservation_id)
            tx.record_usage(
                Usage(
                    usage_id=stable_id("usage", req.request_id),
                    **req.model_dump(exclude={"budget_reservation_id"}),
                    request_attempt_index=0,
                    reservation_id=req.budget_reservation_id,
                    provider="fake",
                    model=turn.model_request.model,
                    started_at=hold.created_at,
                    finished_at=utc_now(),
                    error_code=turn.error_code,
                )
            )

    with open_host() as restored:
        report = restored.request(token, "GET", f"/v1/export?work_item_id={work_id}")
        assert report["data"]["summary"]["run_id"] == binding["run_id"]
        assert report["data"]["metrics"]["observed_model_requests"] == 6
        assert report["data"]["metrics"]["reported_model_requests"] is None
        assert len(sandbox.calls) == 1


@pytest.mark.parametrize(
    ("mode", "cap", "spent"), [("accept", 6, 6), ("request_changes", 7, 7)]
)
def test_missing_review_budget_fails_original_root_without_new_work(
    tmp_path, week02_no_network, mode, cap, spent
):
    sandbox = BoundaryDouble()
    with fixture_host._FixtureWorkspaceService(
        tmp_path / "db",
        tmp_path / "execution",
        sandbox,
        CheckOrigin(backend="test_double"),
        review_mode=mode,
    ) as service:
        post, start, _ = submit(
            service, next(iter(service.setup.tokens.values())), model_budget=cap
        )
        result = post("start", **start)["command"]
        assert (result["model_requests"], result["error_code"]) == (
            spent,
            "root_budget_exhausted",
        ), result
        assert len(sandbox.calls) == 1
        work_id = start["work_item_id"]
        receipt = service.bridge._receipt(service.workspace.command_for_item(work_id))
        graph = service.bridge.controller.load(receipt)
        assert (
            graph.run.state == "failed"
            and graph.root_attempt.error_code == "root_budget_exhausted"
        )
        visible = service.workspace.work_item(work_id)
        assert (visible.execution_outcome, visible.waiting_reason) == (
            "failed",
            "root_budget_exhausted",
        )
        assert (
            service.bridge.review_resume_point(service.setup.members[0], work_id)
            is None
        )
        assert service.bridge.delivery_target(service.setup.members[0], work_id) is None


@pytest.mark.parametrize(
    ("break_at", "known", "spent", "resume_cost"),
    [
        ("after_coding", True, 6, 1),
        ("after_review_commit", True, 7, 0),
        ("after_review_release", False, 6, None),
    ],
)
def test_explicit_review_resume_advances_only_proven_boundaries(
    tmp_path,
    week02_no_network,
    monkeypatch,
    break_at,
    known,
    spent,
    resume_cost,
):
    from macp.workspace import review_pipeline

    db = tmp_path / "db"
    sandbox = BoundaryDouble()

    def open_host():
        return fixture_host._FixtureWorkspaceService(
            db,
            tmp_path / "execution",
            sandbox,
            CheckOrigin(backend="test_double"),
            review_mode="accept",
        )

    with open_host() as service:
        token = next(iter(service.setup.tokens.values()))
        post, start, _ = submit(service, token, model_budget=7)
        with monkeypatch.context() as inject:
            if break_at == "after_coding":
                site = "_review"
            elif break_at == "after_review_release":
                site = "_model_turn"
            else:
                site = "_acknowledge"

            def crash(*_, **__):
                raise RuntimeError("Simulated stop at a durable boundary.")

            inject.setattr(review_pipeline, site, crash)
            started = post("start", **start)["command"]
        assert started["state"] == "uncertain" and started["model_requests"] == spent
        assert len(sandbox.calls) == 1
    with open_host() as restarted:
        work_id = start["work_item_id"]
        owner = restarted.setup.members[0]
        point = restarted.bridge.review_resume_point(owner, work_id)
        request = {
            "work_item_id": work_id,
            "expected_revision": restarted.workspace.work_item(work_id).revision,
            "idempotency_key": "advance-known-review-boundary",
        }

        def resume():
            return restarted.request(
                token, "POST", "/v1/resume", json.dumps(request).encode()
            )["data"]

        if known:
            assert point is not None
            settled = resume()
            assert (
                settled["command"]["state"],
                settled["command"]["model_requests"],
            ) == ("applied", resume_cost), settled
            assert resume()["command"] == settled["command"]
            assert len(sandbox.calls) == 2
        else:
            assert point is None
            with pytest.raises(APIError):
                resume()
            assert len(sandbox.calls) == 1


@pytest.mark.sandbox
@pytest.mark.parametrize(
    ("mode", "budget", "corrected"),
    [
        pytest.param("accept", 7, False, id="accept"),
        pytest.param("request_changes", 14, False, id="one-rework"),
        pytest.param("accept", 7, True, id="corrected-before-start"),
    ],
)
def test_real_reviewed_candidate_requires_explicit_hash_bound_human_acceptance(
    tmp_path,
    mode,
    budget,
    corrected,
    record_property,
    monkeypatch,
):
    try:
        service = fixture_host.open_fixture_service(
            tmp_path / "db",
            tmp_path / "execution",
            image=os.environ.get("MACP_SANDBOX_IMAGE", fixture_host.DEFAULT_IMAGE),
            review_mode=mode,
        )
    except fixture_host.FixtureUnavailable as exc:
        pytest.skip(f"real reviewed delivery not run: {exc}")
    with service:
        owner = service.setup.members[0]
        token = next(iter(service.setup.tokens.values()))
        post, start, binding = submit(service, token, model_budget=budget)
        work_id = start["work_item_id"]
        if corrected:
            from macp.workspace.review_pipeline import FakeProvider

            requirement = "The final input number must be counted exactly once."
            saved = post(
                "clarifications",
                work_item_id=work_id,
                expected_revision=start["expected_revision"],
                idempotency_key="clarify-candidate-before-first-turn",
                body=requirement,
            )
            assert (
                saved["input_revision"] == 2
                and saved["acknowledged_input_revision"] < 2
            )
            start["expected_revision"] = saved["revision"]
            receiver = FakeProvider.single_generate
            captured = []

            def capture(self, messages, **kwargs):
                captured.append(json.dumps(messages))
                return receiver(self, messages, **kwargs)

            monkeypatch.setattr(FakeProvider, "single_generate", capture)
        outcome = post("start", **start)["command"]
        assert outcome["state"] == "applied" and outcome["error_code"] is None, outcome
        assert outcome["model_requests"] == budget
        item = service.workspace.work_item(work_id)
        assert item.delivery_state == "in_review" and not item.delivery_accepted
        target = service.bridge.delivery_target(owner, work_id)
        assert target is not None and target.run_id == binding["run_id"]
        if corrected:
            assert (
                target.input_revision
                == item.input_revision
                == item.acknowledged_input_revision
                == 2
            )
            assert len(captured) == 1 and requirement in captured[0]
            coder_turns = service.workspace.coder_receipts(
                work_id, binding["attempt_id"]
            )
            assert (
                len(coder_turns[0].corrections) == 1
                and coder_turns[0].input_revision == 2
            )
        status = service.bridge.evidence_view(owner, work_id)
        (final,) = status["root_checks"]
        assert (
            final.check_origin.backend == "docker"
            and final.check_origin.image_id == service.origin.image_id
        )
        assert (
            final.root_final_validation == "accepted"
            and not status["delivery_accepted"]
        )
        body = {
            "work_item_id": work_id,
            "expected_revision": item.revision,
            "input_revision": target.input_revision,
            "candidate_sha256": target.candidate_sha256,
            "snapshot_sha256": target.snapshot_sha256,
            "check_operation_ids": [
                *target.coder_check_operation_ids,
                *target.root_check_operation_ids,
            ],
            "decision": "accept",
            "idempotency_key": "accept-reviewed-candidate",
        }
        with pytest.raises(APIError):
            post(
                "delivery-reviews",
                **{
                    **body,
                    "candidate_sha256": "0" * 64,
                    "idempotency_key": "reject-wrong-hash",
                },
            )
        if corrected:
            with pytest.raises(APIError):
                post(
                    "delivery-reviews",
                    **{
                        **body,
                        "input_revision": 1,
                        "idempotency_key": "reject-old-revision",
                    },
                )
        assert not service.workspace.work_item(work_id).delivery_accepted
        decision = post("delivery-reviews", **body)
        assert decision == post("delivery-reviews", **body)
        assert service.workspace.work_item(work_id).delivery_state == "done"
        assert service.bridge.evidence_view(owner, work_id)["delivery_accepted"]
        command = service.workspace.command_for_item(work_id)
        receipt = service.bridge._receipt(command)
        graph = service.bridge.controller.load(receipt)
        stage_map = service.workspace.stage_bindings(work_id)
        children = []
        with service.runtime.transaction() as tx:
            for stage in stage_map:
                attempt = tx.get_attempt(stage.attempt_id)
                assert attempt is not None and attempt.state == "ended"
                children.append(
                    {
                        **stage.model_dump(mode="json"),
                        "generation": attempt.generation,
                        "lease_owner": attempt.lease_owner,
                        "lease_expires_at": attempt.lease_expires_at.isoformat(),
                    }
                )
        for key, value in {
            **target.model_dump(mode="json"),
            "review_mode": mode,
            "image_id": service.origin.image_id,
            "model_requests": outcome["model_requests"],
            "check_duration_ms": final.observation.duration_ms,
            "human_review_id": decision["review_id"],
            "intake_key": command.intake_key,
            "root_task_id": receipt.root_task_id,
            "root_attempt_id": graph.root_attempt.attempt_id,
            "root_generation": graph.root_attempt.generation,
            "root_ledger_id": graph.run.root_ledger_id,
            "wall_deadline_at": graph.run.wall_deadline_at.isoformat(),
            "stages": json.dumps(children, sort_keys=True),
        }.items():
            record_property(key, str(value))
