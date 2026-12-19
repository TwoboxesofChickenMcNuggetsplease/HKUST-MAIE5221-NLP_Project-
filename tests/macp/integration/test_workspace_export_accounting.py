"""Workspace reports use durable request evidence across start recovery."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from macp.adapters.fake import FakeProvider
from macp.contracts.domain import Usage
from macp.runtime.engine import stable_id
from macp.workspace.models import StartWorkItem
from macp.workspace.service import WorkspaceService
from tests.macp.integration import test_workspace_service as api


def _report(host, token, work_item_id):
    return host.request(token, "GET", f"/v1/export?work_item_id={work_item_id}")["data"]


def _evidence(record_property, case, metrics):
    # Safe to transfer: the actual exported values, never a prompt, token, or database.
    record_property(
        "legacy_request_count",
        json.dumps(
            {
                "case": case,
                "observed_model_requests": metrics["observed_model_requests"],
                "reported_model_requests": metrics["reported_model_requests"],
            },
            separators=(",", ":"),
        ),
    )


def _record_legacy_usage(host, record):
    # The earlier writer recorded unavailable usage for any request record,
    # even if the adapter reported zero outbound attempts.
    identity = record.identity
    finished = datetime.now(UTC)
    duration_ms = int(record.elapsed_ms)
    with host.runtime.transaction() as tx:
        tx.record_usage(
            Usage(
                usage_id=stable_id("usage", identity.request_id),
                **identity.model_dump(exclude={"budget_reservation_id"}),
                request_attempt_index=0,
                reservation_id=identity.budget_reservation_id,
                provider="fake",
                model=record.model,
                started_at=finished - timedelta(milliseconds=duration_ms),
                finished_at=finished,
                duration_ms=duration_ms,
                usage_source="unavailable",
                error_code=record.error_code,
            )
        )


def test_export_counts_durable_requests_by_run_after_restart(
    tmp_path, monkeypatch, record_property
):
    database = tmp_path / "model-accounting.sqlite3"
    with WorkspaceService(database) as host:
        item, _, admission = api.claim_item(host)
        owner, peer = api.token_for(host), api.token_for(host, 1)
        item_id, run_id = item["work_item_id"], admission["binding"]["run_id"]
        payload = api.start_request(item)
        command, first = host.workspace.begin_start(
            host.setup.members[0], StartWorkItem.model_validate(payload)
        )
        assert first

        # Stop after the durable usage, before even the host turn receipt commits.
        attempted = []

        def interrupt_before_receipt(_work_id, receipt, **_kwargs):
            assert receipt.model_request.request_attempts == 1
            attempted.append(receipt.identity.request_id)
            raise RuntimeError("Simulated interruption before the Coder receipt.")

        with monkeypatch.context() as crash:
            crash.setattr(
                host.workspace, "remember_coder_receipt", interrupt_before_receipt
            )
            with pytest.raises(RuntimeError, match="before the Coder receipt"):
                host.bridge.dispatch_fake(item_id)

        (request_id,) = attempted
        assert not host.workspace.coder_receipts(
            item_id, admission["binding"]["attempt_id"]
        )
        assert host.workspace.start_command(command.command_id).state == "dispatched"
        with closing(sqlite3.connect(database)) as db:
            assert db.execute(
                "SELECT request_id FROM usage WHERE run_id=?", (run_id,)
            ).fetchall() == [(request_id,)]

        other_source = api.post_message(host, idempotency_key="second-source")
        other = api.api_action(
            host,
            "/v1/items",
            {
                "source_message_id": other_source["message_id"],
                "objective": "Check a separate item.",
                "idempotency_key": "second-submit",
            },
        )
        other_id = other["work_item_id"]
        api.api_action(
            host,
            "/v1/claims",
            dict(api.start_request(other), idempotency_key="second-claim"),
        )
        queued = host.request(owner, "GET", f"/v1/item?work_item_id={other_id}")["data"]
        started = api.api_action(
            host,
            "/v1/start",
            dict(api.start_request(queued), idempotency_key="second-start"),
        )
        assert started["command"]["model_requests"] == 1

    def forbid_dispatch(*_args):
        raise AssertionError("A recovered start or an export must not dispatch.")

    monkeypatch.setattr(type(host.bridge), "dispatch_fake", forbid_dispatch)
    with WorkspaceService(database) as host:
        replay = api.api_action(host, "/v1/start", payload, token=owner)["command"]
        assert replay["state"] == "uncertain" and replay["model_requests"] is None
        recovered = _report(host, owner, item_id)
        assert recovered["summary"]["run_id"] == run_id
        assert recovered["metrics"]["observed_model_requests"] == 1
        assert recovered["metrics"]["reported_model_requests"] is None
        assert recovered["metrics"]["total_tokens"] is None
        assert recovered["metrics"]["actual_cost"] is None
        assert "- observed_model_requests: `1`" in recovered["markdown"]

        # The separate Run's usage and command receipt report the same request.
        completed = _report(host, owner, other_id)
        assert completed["summary"]["run_id"] != run_id
        assert completed["metrics"]["observed_model_requests"] == 1
        assert completed["metrics"]["reported_model_requests"] == 1
        assert _report(host, peer, item_id)["metrics"] is None
        _evidence(
            record_property, "successful_usage_no_turn_receipt", recovered["metrics"]
        )
        _evidence(record_property, "usage_and_receipts_one_send", completed["metrics"])


def test_export_does_not_count_a_turn_that_failed_before_dispatch(
    tmp_path, monkeypatch
):
    async def unavailable(*_args, **_kwargs):
        raise RuntimeError("The adapter became unavailable before dispatch.")

    monkeypatch.setattr(FakeProvider, "async_generate", unavailable)
    with WorkspaceService(tmp_path / "undispatched.sqlite3") as host:
        item, _, admission = api.claim_item(host)
        item_id = item["work_item_id"]
        started = api.api_action(host, "/v1/start", api.start_request(item))
        receipts = host.workspace.coder_receipts(
            item_id, admission["binding"]["attempt_id"]
        )
        assert receipts[0].model_request.request_attempts == 0
        assert started["command"]["model_requests"] == 0
        metrics = _report(host, api.token_for(host), item_id)["metrics"]
        assert metrics["observed_model_requests"] == 0
        assert metrics["reported_model_requests"] == 0


@pytest.mark.parametrize("attempts", [0, 1], ids=["before-send", "after-send"])
def test_export_distinguishes_legacy_zero_attempt_usage_after_restart(
    tmp_path, monkeypatch, attempts, record_property
):
    generate = FakeProvider.async_generate

    async def unavailable(provider, *args, **kwargs):
        if attempts:
            await generate(provider, *args, **kwargs)
        raise RuntimeError("The adapter became unavailable.")

    database = tmp_path / "legacy-provider-error.sqlite3"
    monkeypatch.setattr(FakeProvider, "async_generate", unavailable)
    with WorkspaceService(database) as host:
        item, _, admission = api.claim_item(host)
        owner = api.token_for(host)
        item_id, run_id = item["work_item_id"], admission["binding"]["run_id"]
        payload = api.start_request(item)
        command, first = host.workspace.begin_start(
            host.setup.members[0], StartWorkItem.model_validate(payload)
        )
        assert first

        turn = host.bridge.dispatch_fake(item_id)
        record, identity = turn.request_record, turn.identity
        (receipt,) = host.workspace.coder_receipts(item_id, identity.attempt_id)
        assert receipt.model_request == record and record.request_attempts == attempts
        assert turn.error_code == record.error_code == record.status == "provider_error"
        if not attempts:
            _record_legacy_usage(host, record)
        # Simulate the interruption before the start receipt can be finalized.
        assert host.workspace.start_command(command.command_id).state == "dispatched"

    with WorkspaceService(database) as host:
        replay = api.api_action(host, "/v1/start", payload, token=owner)["command"]
        assert replay["state"] == "uncertain" and replay["model_requests"] is None
        metrics = _report(host, owner, item_id)["metrics"]
        assert metrics["observed_model_requests"] == attempts
        assert metrics["reported_model_requests"] is None
        _evidence(
            record_property, f"legacy_error_with_{attempts}_attempt_receipt", metrics
        )
        with closing(sqlite3.connect(database)) as db:
            assert db.execute(
                "SELECT request_id, request_attempt_index, "
                "json_extract(data, '$.error_code'), json_extract(data, '$.usage_source') "
                "FROM usage WHERE run_id=?",
                (run_id,),
            ).fetchall() == [(identity.request_id, 0, "provider_error", "unavailable")]


@pytest.mark.parametrize("attempts", [0, 1], ids=["before-send", "after-send"])
def test_interruption_before_any_turn_receipt_cannot_disambiguate_legacy_errors(
    tmp_path, monkeypatch, attempts, record_property
):
    database = tmp_path / "ambiguous.sqlite3"
    generate = FakeProvider.async_generate

    async def unavailable(provider, *args, **kwargs):
        if attempts:
            await generate(provider, *args, **kwargs)
        raise RuntimeError("Adapter unavailable")

    with WorkspaceService(database) as host:
        item, _, admission = api.claim_item(host)
        owner = api.token_for(host)
        work_id, run_id = item["work_item_id"], admission["binding"]["run_id"]
        payload = api.start_request(item)
        command, first = host.workspace.begin_start(
            host.setup.members[0], StartWorkItem.model_validate(payload)
        )
        assert first
        interrupted = []

        def crash_before_receipt(_work_id, turn, **_kwargs):
            record = turn.model_request
            assert (
                record.request_attempts == attempts
                and record.error_code == "provider_error"
            )
            if not attempts:
                _record_legacy_usage(
                    host, record
                )  # Old writer committed this before the receipt.
            interrupted.append(turn.identity.request_id)
            raise RuntimeError("Process stopped before receipt commit")

        with monkeypatch.context() as crash:
            crash.setattr(FakeProvider, "async_generate", unavailable)
            crash.setattr(
                host.workspace, "remember_coder_receipt", crash_before_receipt
            )
            with pytest.raises(RuntimeError, match="before receipt commit"):
                host.bridge.dispatch_fake(work_id)
        (request_id,) = interrupted
        assert host.workspace.start_command(command.command_id).state == "dispatched"

    with WorkspaceService(database) as restored:

        def forbid_dispatch(*args, **kwargs):
            pytest.fail("Recovery/export must never resend a request.")

        monkeypatch.setattr(restored.bridge, "dispatch_fake", forbid_dispatch)
        replay = api.api_action(restored, "/v1/start", payload, token=owner)["command"]
        assert replay["state"] == "uncertain" and replay["model_requests"] is None
        assert not restored.workspace.coder_receipts(
            work_id, admission["binding"]["attempt_id"]
        )
        with closing(sqlite3.connect(database)) as db:
            assert db.execute(
                "SELECT request_id, request_attempt_index, json_extract(data, '$.error_code'), "
                "json_extract(data, '$.usage_source') FROM usage WHERE run_id=?",
                (run_id,),
            ).fetchall() == [(request_id, 0, "provider_error", "unavailable")]
        report = _report(restored, owner, work_id)
        assert report["metrics"]["observed_model_requests"] is None
        assert report["metrics"]["reported_model_requests"] is None
        assert "- observed_model_requests: `unknown`" in report["markdown"]
        _evidence(
            record_property,
            f"legacy_error_no_receipt_actual_sends_{attempts}",
            report["metrics"],
        )


@pytest.mark.parametrize(
    "measured", [False, True], ids=["ambiguous-last-send", "measured-last-send"]
)
def test_mixed_run_counts_only_when_every_request_is_resolved(
    tmp_path, week02_no_network, monkeypatch, measured, record_property
):
    from test_fixture_host import BoundaryDouble, submit

    from macp.runtime.evidence import CheckOrigin
    from macp.workspace import fixture_host, review_pipeline

    class ProcessInterrupted(BaseException):
        pass

    class FailedAfterSend(FakeProvider):
        async def async_generate(self, *args, **kwargs):
            await super().async_generate(*args, **kwargs)
            raise RuntimeError("Provider became unavailable after sending")

    database, sandbox = tmp_path / "mixed.sqlite3", BoundaryDouble()

    def open_host():
        return fixture_host._FixtureWorkspaceService(
            database,
            tmp_path / "scratch",
            sandbox,
            CheckOrigin(backend="test_double"),
            review_mode="accept",
        )

    with open_host() as host:
        owner = host.setup.members[0]
        token = host.setup.tokens[owner.user_id]
        _, start, binding = submit(host, token, model_budget=7)
        work_id = start["work_item_id"]
        command, first = host.workspace.begin_start(
            owner, StartWorkItem.model_validate(start)
        )
        assert first

        def crash_before_review_receipt(_work_id, turn):
            assert (
                turn.model_request.request_attempts == 1
                and turn.error_code == "provider_error"
            )
            if measured:
                # The independent adapter observation identifies this exact physical attempt.
                with closing(sqlite3.connect(database)) as db:
                    (row,) = db.execute(
                        "SELECT data FROM usage WHERE request_id=?",
                        (turn.identity.request_id,),
                    )
                usage = Usage.model_validate_json(row[0])
                with host.runtime.transaction() as tx:
                    tx.record_usage(
                        usage.model_copy(
                            update={"usage_source": "fake", "total_tokens": 5}
                        )
                    )
            raise ProcessInterrupted

        with monkeypatch.context() as crash:
            crash.setattr(review_pipeline, "FakeProvider", FailedAfterSend)
            crash.setattr(
                host.workspace, "remember_review_turn", crash_before_review_receipt
            )
            with pytest.raises(ProcessInterrupted):
                host._start_workflow(work_id)
        assert host.workspace.start_command(command.command_id).state == "dispatched"

    with open_host() as restored:
        assert (
            len(restored.workspace.coder_receipts(work_id, binding["attempt_id"])) == 6
        )
        _, reviewer = restored.workspace.stage_bindings(work_id)
        assert restored.workspace.review_turn_for(reviewer.attempt_id) is None
        with closing(sqlite3.connect(database)) as db:
            assert db.execute(
                "SELECT COUNT(*) FROM usage WHERE run_id=?", (binding["run_id"],)
            ).fetchone() == (7,)
        report = _report(restored, token, work_id)
        assert report["metrics"]["observed_model_requests"] == (7 if measured else None)
        assert report["metrics"]["reported_model_requests"] is None
        assert len(sandbox.calls) == 1
        _evidence(
            record_property,
            f"six_confirmed_plus_{'measured' if measured else 'ambiguous'}",
            report["metrics"],
        )


@pytest.mark.parametrize(
    "sent", [False, True], ids=["just-reserved", "sent-before-usage-commit"]
)
def test_request_hold_alone_after_interruption_is_not_zero_or_one(
    tmp_path, monkeypatch, sent
):
    database = tmp_path / "hold-only.sqlite3"
    with WorkspaceService(database) as host:
        item, _, admission = api.claim_item(host)
        token, work_id = api.token_for(host), item["work_item_id"]
        assert _report(host, token, work_id)["metrics"]["observed_model_requests"] == 0
        command, _ = host.workspace.begin_start(
            host.setup.members[0], StartWorkItem.model_validate(api.start_request(item))
        )
        controller = host.bridge.controller
        generate = FakeProvider.single_generate
        reserve = controller.reserve_turn
        with host.runtime.transaction() as tx:
            unit = type(tx)
        sends = []

        def witness(provider, *args, **kwargs):
            sends.append(1)
            return generate(provider, *args, **kwargs)

        def crash_after_hold(*args, **kwargs):
            reserve(*args, **kwargs)
            raise RuntimeError("Process stopped with only a hold")

        def crash_before_usage(_tx, _usage):
            raise RuntimeError("Process stopped with only a hold")

        with monkeypatch.context() as crash:
            crash.setattr(FakeProvider, "single_generate", witness)
            if sent:
                crash.setattr(unit, "record_usage", crash_before_usage)
            else:
                crash.setattr(controller, "reserve_turn", crash_after_hold)
            with pytest.raises(RuntimeError, match="only a hold"):
                host.bridge.dispatch_fake(work_id)
        assert (
            len(sends) == int(sent)
            and host.workspace.start_command(command.command_id).state == "dispatched"
        )

    with WorkspaceService(database) as restored:
        run_id = admission["binding"]["run_id"]
        assert not restored.workspace.coder_receipts(
            work_id, admission["binding"]["attempt_id"]
        )
        with closing(sqlite3.connect(database)) as db:
            assert db.execute(
                "SELECT COUNT(*) FROM usage WHERE run_id=?", (run_id,)
            ).fetchone() == (0,)
            assert db.execute(
                "SELECT json_extract(data,'$.state') FROM reservations WHERE run_id=? AND request_id IS NOT NULL",
                (run_id,),
            ).fetchall() == [("reserved",)]
        assert (
            _report(restored, token, work_id)["metrics"]["observed_model_requests"]
            is None
        )
