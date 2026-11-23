"""An explicit continuation consumes exact authorized input, never an unknown request."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from macp.runtime.engine import stable_id
from macp.workspace import continue_host
from macp.workspace.driver import CoderWorkflowStep
from macp.workspace.resume_control import ResumeWorkItem
from macp.workspace.service import APIError, WorkspaceService
from tests.macp.integration.test_workspace_workflow import (
    action,
    ask_response,
    claim,
    configuration,
    start_payload,
)


def read_item(host, token, work):
    return host.request(token, "GET", "/v1/item?work_item_id=" + work)["data"]


def command(item, key, **values):
    return {
        "work_item_id": item["work_item_id"],
        "expected_revision": item["revision"],
        "idempotency_key": key,
        **values,
    }


def test_reopen_only_consumes_answer_from_question_recipient_once(
    tmp_path, week02_no_network, record_property
):
    db = tmp_path / "human.sqlite"
    with WorkspaceService(db) as host:
        owner, item, admitted = claim(
            host, budget={"max_model_calls": 4, "max_tokens": 8192}
        )
        work, other = (
            item["work_item_id"],
            next(t for t in host.setup.tokens.values() if t != owner),
        )
        start = action(host, owner, "/v1/start", start_payload(item))
        assert start["item"]["execution_outcome"] == "waiting_for_human"
        initial = admitted["binding"]
        actor = host.workspace.authenticate(owner)
        other_answer = action(
            host,
            other,
            "/v1/clarifications",
            command(start["item"], "other", body="Just a suggestion."),
        )
        assert continue_host.resolve(host, actor, work) is None
        with pytest.raises(APIError) as denied:
            action(host, other, "/v1/resume", command(other_answer, "other-resume"))
        assert denied.value.status == 403
        corrected = action(
            host,
            owner,
            "/v1/clarifications",
            command(other_answer, "answer", body="Please retain the final element."),
        )
    with WorkspaceService(db) as host:
        assert not host.bridge.controller._workers
        req = command(read_item(host, owner, work), "resume-after-restart")
        result = action(host, owner, "/v1/resume", req)
        assert (
            result["command"]["state"] == "applied"
            and result["command"]["model_requests"] == 1
        )
        assert result["command"]["point"]["kind"] == "human"
        assert (
            result["item"]["acknowledged_input_revision"]
            == corrected["input_revision"]
            == 3
        )
        assert result["item"]["execution_outcome"] == "waiting_for_human"
        assert not result["item"]["delivery_accepted"]
        assert action(host, owner, "/v1/resume", req) == result
        receipts = host.workspace.coder_receipts(work, initial["attempt_id"])
        assert [r.input_revision for r in receipts] == [1, 3]
        assert len(receipts[-1].corrections) == 2
        assert all(r.included and not r.truncated for r in receipts[-1].corrections)
        for name, value in (
            ("run_id", initial["run_id"]),
            ("work_item_id", work),
            ("attempt_id", initial["attempt_id"]),
            ("observed_request", receipts[-1].identity.request_id),
        ):
            record_property(name, value)
        history = tuple(r.identity.budget_reservation_id for r in receipts)
        assert len(set(history)) == 2
        with host.runtime.transaction() as tx:
            holds = [tx.get_reservation(key) for key in history]
        assert len({r.root_ledger_id for r in holds}) == 1 and all(
            r.state == "uncertain" for r in holds
        )
    with WorkspaceService(db) as host:
        assert action(host, owner, "/v1/resume", req)["command"] == result["command"]
        assert not host.bridge.controller._workers
        with pytest.raises(APIError) as conflict:
            action(
                host,
                owner,
                "/v1/resume",
                command(read_item(host, owner, work), "no-new-input"),
            )
        assert conflict.value.status == 409


def test_dying_after_resume_intent_never_replays_unknown_request(
    tmp_path, week02_no_network
):
    db = tmp_path / "lost.sqlite"
    with WorkspaceService(db) as host:
        token, item, admitted = claim(host)
        started = action(host, token, "/v1/start", start_payload(item))
        updated = action(
            host,
            token,
            "/v1/clarifications",
            command(started["item"], "answer", body="Check the final element."),
        )
        req = command(updated, "lost")
        actor = host.workspace.authenticate(token)
        pending, first = host.workspace.begin_resume(
            actor,
            ResumeWorkItem.model_validate(req),
            resolve=lambda a, w: continue_host.resolve(host, a, w),
        )
        assert first and pending.state == "dispatched"
    with WorkspaceService(db) as host:
        result = action(host, token, "/v1/resume", req)
        assert (
            result["command"]["state"] == "uncertain"
            and result["command"]["model_requests"] is None
        )
        with pytest.raises(APIError) as conflict:
            action(host, token, "/v1/resume", command(result["item"], "replacement"))
        assert conflict.value.status == 409
        assert (
            len(
                host.workspace.coder_receipts(
                    item["work_item_id"], admitted["binding"]["attempt_id"]
                )
            )
            == 1
        )


@pytest.mark.parametrize("budget", (1, 4), ids=("no-headroom", "spare-headroom"))
def test_running_correction_charges_obsolete_request_without_applying_it(
    tmp_path, monkeypatch, week02_no_network, budget
):
    from macp.adapters.fake import FakeProvider
    from macp.runtime import engine

    host = WorkspaceService(tmp_path / "in-flight.sqlite")
    original_poll = engine.poll_controls
    import threading

    entered, release = threading.Event(), threading.Event()
    token, item, admission = claim(
        host, budget={"max_model_calls": budget, "max_tokens": 8192}
    )
    work = item["work_item_id"]
    original_generate = FakeProvider.single_generate

    def generate(provider, *args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original_generate(provider, *args, **kwargs)

    def correct():
        original_poll()
        if entered.is_set() and not release.is_set():
            try:
                action(
                    host,
                    token,
                    "/v1/clarifications",
                    command(
                        read_item(host, token, work),
                        "mid-call",
                        body="The upper endpoint must be inclusive.",
                    ),
                )
            finally:
                release.set()

    monkeypatch.setattr(FakeProvider, "single_generate", generate)
    monkeypatch.setattr(engine, "poll_controls", correct)
    with host:
        result = action(host, token, "/v1/start", start_payload(item))
        assert (
            result["command"]["error_code"] == "input_superseded"
            and result["command"]["model_requests"] == 1
        )
        binding = admission["binding"]
        assert host.runtime.get_attempt(binding["attempt_id"]).last_durable_turn is None
        assert not host.runtime.list_outbox(binding["run_id"])
        after = action(
            host,
            token,
            "/v1/resume",
            command(read_item(host, token, work), "new-request"),
        )
        assert (
            after["command"]["point"]["kind"] == "revised_input"
            and after["command"]["state"] == "applied"
        )
        receipts = host.workspace.coder_receipts(work, binding["attempt_id"])
        if budget == 1:
            assert (
                after["command"]["model_requests"] == 0
                and after["command"]["error_code"] == "model_budget_exhausted"
            )
            assert (
                after["item"]["execution_outcome"]
                == after["item"]["root_state"]
                == "failed"
            )
            assert after["item"]["waiting_reason"] == "model_budget_exhausted"
            assert (
                len(receipts) == 1
                and host.runtime.get_attempt(binding["attempt_id"]).last_durable_turn
                is None
            )
            assert not host.runtime.list_outbox(binding["run_id"])
            return
        assert [r.input_revision for r in receipts] == [1, 2]
        assert [r.error_code for r in receipts] == ["input_superseded", None]
        assert receipts[0].identity.request_id != receipts[1].identity.request_id
        assert host.runtime.get_attempt(binding["attempt_id"]).last_durable_turn == 0
        assert len(host.runtime.list_outbox(binding["run_id"])) == 1


def test_pinned_script_after_human_wait_resumes_at_next_effect(
    tmp_path, week02_no_network
):
    cfg = configuration()
    frames = []
    first = CoderWorkflowStep("ask-first", "v1", "ask_human", ask_response)

    def second(context):
        frames.append(context)
        return ask_response(context)

    final = CoderWorkflowStep("ask-again", "v1", "ask_human", second)
    workflow = replace(cfg.workflow, steps=(first, final))
    path = tmp_path / "script.sqlite"
    with WorkspaceService(path, tools=cfg.tools, workflow=workflow) as host:
        token, item, admission = claim(host)
        started = action(host, token, "/v1/start", start_payload(item))
        corrected = action(
            host,
            token,
            "/v1/clarifications",
            command(started["item"], "answer", body="Keep the endpoint."),
        )
    with WorkspaceService(path, tools=cfg.tools, workflow=workflow) as host:
        updated = action(
            host,
            token,
            "/v1/resume",
            command(read_item(host, token, corrected["work_item_id"]), "resume"),
        )
        assert (
            updated["command"]["state"] == "applied"
            and updated["command"]["model_requests"] == 1
        )
        assert len(frames) == 1 and frames[0].turn_index == 1
        context = json.loads(frames[0].context.assignment.objective)
        assert context["thread_input_revision"] == 2
        assert context["thread_messages"][-1]["body"] == "Keep the endpoint."
        assert not cfg.executor.submits
        with host.runtime.transaction() as tx:
            assert (
                tx.get_reservation(
                    stable_id(
                        "reservation", admission["binding"]["attempt_id"] + ":turn:1"
                    )
                )
                is not None
            )
