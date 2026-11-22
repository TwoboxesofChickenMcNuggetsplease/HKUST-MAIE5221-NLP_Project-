"""Opt-in RFT-10 check for a second workspace client during active dispatch."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, wait
from threading import Event

import pytest

VERIFY_RUNNING_CANCEL = os.getenv("MACP_VERIFY_RUNNING_CANCEL") == "1"
pytestmark = pytest.mark.skipif(
    not VERIFY_RUNNING_CANCEL,
    reason="Set MACP_VERIFY_RUNNING_CANCEL=1 on an integrated host.",
)
if VERIFY_RUNNING_CANCEL:
    from macp.workspace.bridge import WorkspaceBridge
    from macp.workspace.service import CSRF_HEADER_VALUE
    from tests.macp.integration import test_workspace_service as workspace_api

    http_host = workspace_api.http_host


def test_second_client_can_read_revision_and_cancel_while_worker_is_running(
    http_host, monkeypatch, record_property
):
    item = workspace_api.http_claim(http_host)
    work = item["work_item_id"]
    headers = {"Content-Type": "application/json", "X-MACP-CSRF": CSRF_HEADER_VALUE}
    entered, release = Event(), Event()
    dispatch = WorkspaceBridge.dispatch_fake

    def hold(bridge, work_item_id):
        entered.set()
        if not release.wait(8):
            raise TimeoutError("The simulated worker was not released.")
        return dispatch(bridge, work_item_id)

    def read_and_cancel():
        read, _, view = workspace_api.http_request(
            http_host, path="/v1/item?work_item_id=" + work
        )
        assert read == 200
        revision = view["data"]["revision"]
        command = {
            "work_item_id": work,
            "expected_revision": revision,
            "idempotency_key": "concurrent-cancel",
        }
        status, _, result = workspace_api.http_request(
            http_host, "POST", "/v1/cancel", command, **headers
        )
        return revision, status, result.get("data", {}).get("cancel_requested")

    monkeypatch.setattr(WorkspaceBridge, "dispatch_fake", hold)
    start = {
        "work_item_id": work,
        "expected_revision": item["revision"],
        "idempotency_key": "concurrent-start",
    }
    with ThreadPoolExecutor(max_workers=2) as clients:
        starting = clients.submit(
            workspace_api.http_request, http_host, "POST", "/v1/start", start, **headers
        )
        try:
            assert entered.wait(3), "The simulated worker never entered dispatch."
            cancelling = clients.submit(read_and_cancel)
            completed, _ = wait([cancelling], timeout=2)
            completed_during_dispatch = cancelling in completed
        finally:
            release.set()
        revision, status, requested = cancelling.result(timeout=5)
        start_status, _, _ = starting.result(timeout=5)
    record_property("work_item_id", work)
    record_property("start_status", start_status)
    record_property("revision_used_for_cancel", revision)
    record_property("cancel_status", status)
    record_property("cancel_requested", requested)
    record_property("cancel_completed_during_dispatch", completed_during_dispatch)
    assert completed_during_dispatch, (
        "The second client's read and cancellation waited for dispatch to return."
    )
    assert status in {200, 202} and requested is True
