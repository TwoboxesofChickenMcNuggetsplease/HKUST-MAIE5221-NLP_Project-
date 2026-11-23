"""A real human revision never reuses a terminal Coder or a charged effect."""

import hashlib
import json
import os

import pytest
from test_fixture_host import BoundaryDouble, submit

from macp.adapters.fake import FakeProvider
from macp.contracts.domain import derive_operation_id
from macp.runtime import review_stages as stages
from macp.runtime.engine import stable_id
from macp.runtime.evidence import CheckOrigin
from macp.workspace import fixture_host, review_pipeline
from macp.workspace.models import InputAcknowledgement
from macp.workspace.review_supersession import FRESH
from macp.workspace.service import APIError


def host(root, boundary, mode="accept"):
    return fixture_host._FixtureWorkspaceService(
        root / "db",
        root / "execution",
        boundary,
        CheckOrigin(backend="test_double"),
        review_mode=mode,
    )


def clarify(service, post, item):
    return post(
        "clarifications",
        work_item_id=item,
        expected_revision=service.workspace.work_item(item).revision,
        idempotency_key="update-after-finished-coder",
        body="Explain why the final element is included.",
    )


def stop(*_, **__):
    raise RuntimeError("Simulated host stop before the next external effect.")


@pytest.mark.parametrize("real_docker", [False, pytest.param(True, marks=pytest.mark.sandbox)])
def test_fresh_pair_receives_latest_eight_corrections_and_retains_full_history(
    tmp_path, monkeypatch, record_property, real_docker,
):
    service = (
        fixture_host.open_fixture_service(
            tmp_path / "db", tmp_path / "execution",
            image=os.environ.get("MACP_SANDBOX_IMAGE", fixture_host.DEFAULT_IMAGE), review_mode="accept",
        )
        if real_docker else host(tmp_path, BoundaryDouble())
    )
    with service:
        token = next(iter(service.setup.tokens.values()))
        post, start, binding = submit(service, token, model_budget=15)
        work_id = start["work_item_id"]
        workspace = service.workspace
        bodies = tuple(f"Preserve requirement {i}." for i in range(1, 10))

        def add(index):
            return post(
                "clarifications", work_item_id=work_id,
                expected_revision=workspace.work_item(work_id).revision,
                idempotency_key=f"clarify-{index}", body=bodies[index],
            )

        for index in range(8):
            add(index)
        with pytest.raises(APIError) as blocked:
            add(8)
        assert blocked.value.status == 409
        start["expected_revision"] = workspace.work_item(work_id).revision
        with monkeypatch.context() as hook:
            hook.setattr(review_pipeline, "_review", stop)
            interrupted = post("start", **start)["command"]
        assert interrupted["model_requests"] == 6
        assert workspace.work_item(work_id).acknowledged_input_revision == 9
        add(8)
        generate = FakeProvider.single_generate_async
        prompt_inputs = []

        async def capture_inputs(provider, messages, **kwargs):
            assignment = json.loads(messages[-1]["content"])["context"]["assignment"]
            objective = json.loads(assignment["objective"])
            prompt_inputs.append(tuple(msg["body"] for msg in objective["thread_messages"]))
            return await generate(provider, messages, **kwargs)

        with monkeypatch.context() as hook:
            hook.setattr(FakeProvider, "single_generate_async", capture_inputs)
            resumed = post(
                "resume", work_item_id=work_id, expected_revision=workspace.work_item(work_id).revision,
                idempotency_key="resume-with-latest-eight",
            )["command"]
        assert (resumed["state"], resumed["model_requests"]) == ("applied", 7), resumed
        retained = bodies[1:]
        assert prompt_inputs == [retained] * 7
        history = workspace.revision_inputs(service.setup.members[0], work_id, 1)
        assert [(revision, message.body) for revision, message in history] == list(
            enumerate(bodies, start=2)
        )
        coder, reviewer = workspace.stage_bindings(work_id)[-2:]
        turns = workspace.coder_receipts(work_id, coder.attempt_id)[0], workspace.review_turn_for(reviewer.attempt_id)
        for turn in turns:
            assert [m.source.input_revision for m in turn.corrections] == list(range(3, 11))
            assert all(m.included and not m.truncated for m in turn.corrections)
            ack = workspace._get("input_receipts", turn.identity.request_id, InputAcknowledgement)
            assert (ack.after_revision, ack.input_revision) == (2, 10)
            assert ack.message_hashes == tuple(hashlib.sha256(b.encode()).hexdigest() for b in retained)
            assert ack.projected_message_hashes == tuple(m.message_sha256 for m in turn.corrections)
        assert workspace.work_item(work_id).acknowledged_input_revision == 10
        record_property("work_item_id", work_id)
        record_property("run_id", binding["run_id"])
        if real_docker:
            target = service.bridge.delivery_target(service.setup.members[0], work_id)
            assert target and target.input_revision == 10
            assert set(target.root_check_operation_ids).isdisjoint(target.coder_check_operation_ids)
            record_property("candidate_sha256", target.candidate_sha256)
            record_property("root_check_operation_ids", ",".join(target.root_check_operation_ids))


@pytest.mark.parametrize(
    ("stopped_at", "cap", "previously_spent"),
    [("_review", 14, 6), ("_acknowledge", 15, 7)],
)
def test_human_superseded_coder_reopens_as_one_fresh_pair_only_on_explicit_resume(
    tmp_path, week02_no_network, monkeypatch, stopped_at, cap, previously_spent
):
    sandbox = BoundaryDouble()
    with host(tmp_path, sandbox) as service:
        token, other_token = service.setup.tokens.values()
        post, start, _ = submit(service, token, model_budget=cap)
        work_id = start["work_item_id"]
        with monkeypatch.context() as hook:
            hook.setattr(review_pipeline, stopped_at, stop)
            begun = post("start", **start)
        assert (begun["command"]["state"], begun["command"]["model_requests"]) == (
            "uncertain",
            previously_spent,
        )
        engine = service.bridge.controller
        receipt = service.bridge._receipt(service.workspace.command_for_item(work_id))
        original = engine.load(receipt)
        (old_stage,) = engine.committed_stage_records(receipt)
        old_review = stages.review_record(engine, receipt, 0)
        assert old_stage.source_input_revision == 1
        assert (old_review is None) == (stopped_at == "_review")
        if old_review:
            assert old_review.report.decision.args.claimed_outcome == "completed"
        clarify(service, post, work_id)
        item = service.workspace.work_item(work_id)
        assert (item.input_revision, item.stage, item.waiting_reason) == (
            2,
            "blocked",
            FRESH,
        )
        with pytest.raises(APIError, match="scope_denied"):
            service.request(token, "GET", "/v1/evidence?work_item_id=" + work_id)
        assert service.bridge.delivery_target(service.setup.members[0], work_id) is None
        assert not service.workspace.resume_commands_for(work_id)
        assert service._resume_review(work_id).model_requests == 0
        assert (
            len(service.workspace.stage_bindings(work_id)) == 2
            and len(sandbox.calls) == 1
        )
    with host(tmp_path, sandbox) as reboot:
        actor = reboot.setup.members[0]
        engine = reboot.bridge.controller
        receipt = reboot.bridge._receipt(reboot.workspace.command_for_item(work_id))
        assert (
            len(sandbox.calls) == 1
            and len(reboot.workspace.stage_bindings(work_id)) == 2
        )
        assert reboot.workspace.work_item(work_id).waiting_reason == FRESH
        point = reboot.bridge.review_resume_point(actor, work_id)
        assert point and point.turn == 2 and point.input_revision == 2
        query = {
            "work_item_id": work_id,
            "expected_revision": reboot.workspace.work_item(work_id).revision,
            "idempotency_key": "run-one-new-human-pair",
        }
        with pytest.raises(APIError):
            reboot.request(
                other_token, "POST", "/v1/resume", json.dumps(query).encode()
            )

        def resume():
            return reboot.request(
                token, "POST", "/v1/resume", json.dumps(query).encode()
            )["data"]

        confirmed = resume()["command"]
        assert (
            confirmed["state"],
            confirmed["model_requests"],
            confirmed["error_code"],
        ) == ("applied", 7, None), confirmed
        assert resume()["command"] == confirmed
        assert (
            len(sandbox.calls) == 3
        )  # old & fresh coding check; independent fresh root check only once
        fresh = engine.load(receipt)
        assert (
            fresh.run.run_id,
            fresh.run.root_ledger_id,
            fresh.run.wall_deadline_at,
        ) == (
            original.run.run_id,
            original.run.root_ledger_id,
            original.run.wall_deadline_at,
        )
        assert fresh.round_index == 1
        maps = reboot.workspace.stage_bindings(work_id)
        assert [m.stage for m in maps] == [
            "coder",
            "reviewer",
            "rework_coder",
            "rework_reviewer",
        ]
        assert (
            len({m.attempt_id for m in maps}) == len({m.session_id for m in maps}) == 4
        )
        assert (
            len(reboot.workspace.coder_receipts(work_id, original.attempt.attempt_id))
            == 6
        )
        assert engine.committed_stage_records(receipt, initial=True) == (old_stage,)
        old_child = stages.reviewer(engine, receipt, 0)
        assert stages.review_record(engine, receipt, 0) == old_review
        if old_review is None:
            assert (
                old_child[0].state,
                old_child[3].exit_reason,
                old_child[3].error_code,
            ) == ("cancelled", "cancelled", "input_superseded_before_review")
            with reboot.runtime.transaction() as tx:
                assert (
                    tx.get_reservation(
                        stable_id("reservation", old_child[3].attempt_id + ":turn:0")
                    )
                    is None
                )
        (current,) = engine.committed_stage_records(receipt)
        (final,) = reboot.bridge.root_final_records(receipt)
        assert current.source_input_revision == final.source_input_revision == 2
        assert (
            current.candidate_snapshot != old_stage.candidate_snapshot
            and current.artifact_refs != old_stage.artifact_refs
            and set(current.required_check_ids).isdisjoint(old_stage.required_check_ids)
        )
        assert final.source_report_operation_id == current.report_operation_id
        assert (
            final.root_final_validation == "not_accepted"
        )  # a synthetic executable cannot establish delivery
        reviewer = stages.review_record(engine, receipt, 1)
        assert reviewer.report.evidence.snapshot == current.candidate_snapshot
        assert (
            reviewer.turn.input_revision
            == reviewer.turn.corrections[0].source.input_revision
            == 2
        )
        coder_turns = reboot.workspace.coder_receipts(work_id, fresh.attempt.attempt_id)
        assert len(coder_turns) == 6 and coder_turns[0].corrections
        assert all(t.input_revision == 2 for t in coder_turns)
        assert reboot.bridge.delivery_target(actor, work_id) is None
        assert len(reboot.workspace.resume_commands_for(work_id)) == 1


def test_ninth_clarification_reaches_fresh_coder_and_reviewer_after_restart(
    tmp_path, week02_no_network, monkeypatch
):
    sandbox = BoundaryDouble()
    with host(tmp_path, sandbox) as service:
        token = next(iter(service.setup.tokens.values()))
        post, start, _ = submit(service, token, model_budget=14)
        work_id = start["work_item_id"]
        for index in range(8):
            updated = post(
                "clarifications",
                work_item_id=work_id,
                expected_revision=service.workspace.work_item(work_id).revision,
                idempotency_key=f"before-start-{index}",
                body=f"Preserve fixture behavior as specified in note {index + 1}.",
            )
            assert updated["input_revision"] == index + 2
        with pytest.raises(APIError, match="revision_or_idempotency_conflict"):
            clarify(service, post, work_id)
        start["expected_revision"] = updated["revision"]
        with monkeypatch.context() as hook:
            hook.setattr(review_pipeline, "_review", stop)
            initial = post("start", **start)["command"]
        assert (initial["state"], initial["model_requests"]) == ("uncertain", 6)
        item = service.workspace.work_item(work_id)
        assert item.input_revision == item.acknowledged_input_revision == 9
        assert clarify(service, post, work_id)["input_revision"] == 10
        assert service.workspace.work_item(work_id).waiting_reason == FRESH

    with host(tmp_path, sandbox) as reopened:
        item = reopened.workspace.work_item(work_id)
        payload = {
            "work_item_id": work_id,
            "expected_revision": item.revision,
            "idempotency_key": "resume-ninth-clarification",
        }
        resumed = reopened.request(
            token, "POST", "/v1/resume", json.dumps(payload).encode()
        )["data"]["command"]
        assert (resumed["state"], resumed["model_requests"], resumed["error_code"]) == (
            "applied",
            7,
            None,
        ), resumed
        bridge = reopened.bridge
        engine = bridge.controller
        receipt = bridge._receipt(reopened.workspace.command_for_item(work_id))
        graph = engine.load(receipt)
        (current,) = engine.committed_stage_records(receipt)
        (final,) = bridge.root_final_records(receipt)
        recorded = stages.review_record(engine, receipt, 1)
        assert graph.round_index == 1
        assert current.source_input_revision == final.source_input_revision == 10
        assert recorded.report.evidence.snapshot == current.candidate_snapshot
        assert recorded.report.decision.args.claimed_outcome == "completed"
        assert len(sandbox.calls) == 3  # Original, rework, and independent root checks.

        owner = reopened.setup.members[0]
        originals = reopened.workspace.revision_inputs(owner, work_id, 1)
        assert [revision for revision, _ in originals] == list(range(2, 11))
        first_coder = reopened.workspace.coder_receipts(
            work_id, graph.attempt.attempt_id
        )[0]
        for turn in (first_coder, recorded.turn):
            ack = reopened.workspace._get(
                "input_receipts", turn.identity.request_id, InputAcknowledgement
            )
            assert turn.input_revision == ack.input_revision == 10
            # Only previously observed input can roll off.
            assert 1 < ack.after_revision <= 9
            assert tuple(m.source.input_revision for m in turn.corrections) == tuple(
                range(ack.after_revision + 1, 11)
            )
            assert all(m.included and not m.truncated for m in turn.corrections)
            assert ack.message_hashes == tuple(
                hashlib.sha256(message.body.encode("utf-8")).hexdigest()
                for revision, message in originals
                if revision > ack.after_revision
            )
            assert ack.projected_message_hashes == tuple(
                m.message_sha256 for m in turn.corrections
            )


@pytest.mark.parametrize(
    ("boundary", "cap", "cause"),
    [
        ("unreleased", 13, "budget_insufficient"),
        ("final_begun", 16, "outcome_unresolved"),
        ("second_coder", 20, "revision_limit"),
    ],
)
def test_stale_unknown_final_or_no_remaining_pair_requires_cancel_or_linked_successor(
    tmp_path, week02_no_network, monkeypatch, boundary, cap, cause
):
    mode = "request_changes" if boundary == "second_coder" else "accept"
    sandbox = BoundaryDouble()
    with host(tmp_path, sandbox, mode) as service:
        token = next(iter(service.setup.tokens.values()))
        post, start, _ = submit(service, token, model_budget=cap)
        work_id = start["work_item_id"]
        with monkeypatch.context() as hook:
            if boundary == "final_begun":
                begin = service._final._begin

                def revise_after_start(*args, **kwargs):
                    value = begin(*args, **kwargs)
                    clarify(service, post, work_id)
                    return value

                hook.setattr(service._final, "_begin", revise_after_start)
            else:
                review = review_pipeline._review

                def pause(service, execution, receipt, *args):
                    if (
                        boundary == "unreleased"
                        or service.bridge.controller.load(receipt).round_index
                    ):
                        stop()
                    return review(service, execution, receipt, *args)

                hook.setattr(review_pipeline, "_review", pause)
            initial = post("start", **start)["command"]
        assert initial["state"] == "uncertain", initial
        if boundary != "final_begun":
            clarify(service, post, work_id)
        old_count, old_stages = (
            len(sandbox.calls),
            service.workspace.stage_bindings(work_id),
        )
        reason = f"input_superseded_{cause}_cancel_then_linked_item"
        assert (
            service.workspace.work_item(work_id).stage,
            service.workspace.work_item(work_id).waiting_reason,
        ) == ("blocked", reason)
        assert service.workspace.resume_commands_for(work_id) == ()
        if boundary == "final_begun":
            receipt = service.bridge._receipt(
                service.workspace.command_for_item(work_id)
            )
            graph = service.bridge.controller.load(receipt)
            effect = service.runtime.get_operation(
                derive_operation_id(graph.root_attempt.attempt_id, 0, 0)
            )
            assert effect is not None and graph.root_attempt.active_job_ids
    with host(tmp_path, sandbox, mode) as reopened:
        actor = reopened.setup.members[0]
        item = reopened.workspace.work_item(work_id)
        assert (item.root_state, item.stage, item.waiting_reason) == (
            "active",
            "blocked",
            reason,
        )
        assert reopened.bridge.review_resume_point(actor, work_id) is None
        with pytest.raises(APIError):
            reopened.request(
                token,
                "POST",
                "/v1/resume",
                json.dumps(
                    {
                        "work_item_id": work_id,
                        "expected_revision": item.revision,
                        "idempotency_key": "must-not-run",
                    }
                ).encode(),
            )
        assert (
            len(sandbox.calls) == old_count
            and reopened.workspace.stage_bindings(work_id) == old_stages
        )
        assert reopened.bridge.delivery_target(actor, work_id) is None


def test_unobserved_human_rework_dispatch_after_restart_cannot_be_resent(
    tmp_path, week02_no_network, monkeypatch
):
    from macp.workspace.continue_host import resolve
    from macp.workspace.resume_control import ResumeWorkItem

    sandbox = BoundaryDouble()
    with host(tmp_path, sandbox) as service:
        owner = service.setup.members[0]
        token = service.setup.tokens[owner.user_id]
        post, start, _ = submit(service, token, model_budget=14)
        work_id = start["work_item_id"]
        with monkeypatch.context() as hook:
            hook.setattr(review_pipeline, "_review", stop)
            assert post("start", **start)["command"]["model_requests"] == 6
        clarify(service, post, work_id)
        request = ResumeWorkItem(
            work_item_id=work_id,
            expected_revision=service.workspace.work_item(work_id).revision,
            idempotency_key="lost-explicit-resume",
        )
        authorized, first = service.workspace.begin_resume(
            owner, request, resolve=lambda actor, work: resolve(service, actor, work)
        )
        assert first and authorized.state == "dispatched" and authorized.point.turn == 2
        # The next process must not infer whether the prior dispatch started.
    with host(tmp_path, sandbox) as reopened:
        assert (
            reopened.workspace.work_item(work_id).waiting_reason
            == "input_superseded_outcome_unresolved_cancel_then_linked_item"
        )
        action = reopened.request(
            token, "POST", "/v1/resume", request.model_dump_json().encode()
        )["data"]["command"]
        assert action["state"] == "uncertain" and action["model_requests"] is None
        assert (
            len(sandbox.calls) == 1
            and len(reopened.workspace.stage_bindings(work_id)) == 2
        )
        assert (
            reopened.bridge.review_resume_point(reopened.setup.members[0], work_id)
            is None
        )


@pytest.mark.sandbox
def test_real_docker_accepts_only_the_new_candidate_after_human_superseded_coder(
    tmp_path, monkeypatch, record_property
):
    def open_real():
        return fixture_host.open_fixture_service(
            tmp_path / "db",
            tmp_path / "execution",
            image=os.environ.get("MACP_SANDBOX_IMAGE", fixture_host.DEFAULT_IMAGE),
            review_mode="accept",
        )

    try:
        service = open_real()
    except fixture_host.FixtureUnavailable as exc:
        pytest.skip(f"Real Docker human supersession not run: {exc}")
    with service:
        actor = service.setup.members[0]
        token = service.setup.tokens[actor.user_id]
        post, start, _ = submit(service, token, model_budget=14)
        work_id = start["work_item_id"]
        receipt = service.bridge._receipt(service.workspace.command_for_item(work_id))
        with monkeypatch.context() as hook:
            hook.setattr(review_pipeline, "_review", stop)
            old_start = post("start", **start)["command"]
        assert (old_start["state"], old_start["model_requests"]) == ("uncertain", 6)
        (old,) = service.bridge.controller.committed_stage_records(receipt)
        assert old.verdict == "accepted" and old.check_origin.backend == "docker"
        assert stages.review_record(service.bridge.controller, receipt, 0) is None
        clarify(service, post, work_id)
        assert service.workspace.work_item(work_id).waiting_reason == FRESH
        assert service.bridge.delivery_target(actor, work_id) is None
    with open_real() as restored:

        def call(route, **body):
            return restored.request(
                token, "POST", "/v1/" + route, json.dumps(body).encode()
            )["data"]

        assert len(restored.workspace.stage_bindings(work_id)) == 2
        assert restored.workspace.work_item(work_id).waiting_reason == FRESH
        resume = {
            "work_item_id": work_id,
            "expected_revision": restored.workspace.work_item(work_id).revision,
            "idempotency_key": "one-explicit-human-docker-rework",
        }
        data = call("resume", **resume)["command"]
        assert (data["state"], data["model_requests"], data["error_code"]) == (
            "applied",
            7,
            None,
        ), data
        assert call("resume", **resume)["command"] == data
        controller = restored.bridge.controller
        graph = controller.load(receipt)
        (current,) = controller.committed_stage_records(receipt)
        (final,) = restored.bridge.root_final_records(receipt)
        review = stages.review_record(controller, receipt, 1)
        assert (
            graph.round_index == 1
            and current.check_origin == final.check_origin == old.check_origin
        )
        assert final.root_final_validation == "accepted" and final.verdict == "passed"
        assert old.candidate_snapshot != current.candidate_snapshot
        assert set(current.required_check_ids).isdisjoint(old.required_check_ids)
        assert final.source_report_operation_id == current.report_operation_id
        target = restored.bridge.delivery_target(actor, work_id)
        assert target and target.input_revision == current.source_input_revision == 2
        assert (
            target.candidate_sha256
            == current.artifact_refs[0].content_hash
            != old.artifact_refs[0].content_hash
        )
        assert target.snapshot_sha256 == current.candidate_snapshot.content_hash
        expected_hash = hashlib.sha256(
            b"Explain why the final element is included."
        ).hexdigest()
        coder_turns = restored.workspace.coder_receipts(
            work_id, graph.attempt.attempt_id
        )
        for turn in (coder_turns[0], review.turn):
            (seen,) = turn.corrections
            ack = restored.workspace._get(
                "input_receipts", turn.identity.request_id, InputAcknowledgement
            )
            assert (ack.after_revision, ack.input_revision) == (1, 2)
            assert seen.included and not seen.truncated
            assert ack.message_hashes == (expected_hash,)
            # Each stage has a private, different v1 message envelope for the
            # same original human text: its envelope digest is not a body hash.
            assert ack.projected_message_hashes == (seen.message_sha256,)
        item = restored.workspace.work_item(work_id)
        assert item.delivery_state == "in_review" and not item.delivery_accepted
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
            "idempotency_key": "accept-current-human-rework",
        }
        with pytest.raises(APIError):
            call(
                "delivery-reviews",
                **{
                    **body,
                    "input_revision": 1,
                    "candidate_sha256": old.artifact_refs[0].content_hash,
                    "idempotency_key": "reject-superseded-candidate",
                },
            )
        decision = call("delivery-reviews", **body)
        assert decision == call("delivery-reviews", **body)
        assert restored.workspace.work_item(work_id).delivery_state == "done"
        for key, value in {
            **target.model_dump(mode="json"),
            "image_id": current.check_origin.image_id,
            "initial_model_requests": 6,
            "resumed_model_requests": 7,
            "root_ledger_id": graph.run.root_ledger_id,
            "wall_deadline_at": graph.run.wall_deadline_at.isoformat(),
            "human_acceptance_id": decision["review_id"],
            "old_report": old.report_operation_id,
            "new_report": current.report_operation_id,
            "superseded_hash": old.artifact_refs[0].content_hash,
            "root_final": final.root_final_validation,
            "source_correction_sha256": expected_hash,
        }.items():
            record_property(key, str(value))
