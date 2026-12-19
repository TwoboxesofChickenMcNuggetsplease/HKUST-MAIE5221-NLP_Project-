"""Physical indexes and matching per-request totals are different evidence for the same sends."""

import json

import pytest

from macp.adapters.provider_usage import RequestIdentity
from macp.workspace.request_accounting import _request_count

IDENTITY = {key: key for key in RequestIdentity.model_fields} | {"generation": 0}


def row(index, *, measured=False, coder=None, reviewer=None):
    return {
        **IDENTITY,
        "request_attempt_index": index,
        "source": "fake" if measured else "unavailable",
        "success": False,
        "coder": coder,
        "reviewer": reviewer,
    }


def receipt(n, *, outer=IDENTITY, inner=IDENTITY):
    return json.dumps(
        {"identity": outer, "model_request": {"identity": inner, "request_attempts": n}}
    )


def test_duplicate_receipts_and_physical_retry_rows_are_not_added_twice():
    both = {"coder": receipt(2), "reviewer": receipt(2)}
    # The same per-request total may be visible in both stage views and alongside each usage row.
    rows = [row(0, **both), row(1, **both)]
    assert _request_count(iter(rows)) == 2
    assert (
        _request_count(iter([row(None, **both)])) == 2
    )  # Receipt is independently sufficient.
    assert (
        _request_count(iter([row(0, measured=True), row(1)])) == 2
    )  # Distinct physical attempts.
    assert _request_count(iter([row(1, measured=True)])) is None  # Missing attempt 0.
    assert _request_count(iter([row(0, measured=True, coder=receipt(0))])) is None
    assert _request_count(iter([row(0, coder=receipt(0), reviewer=receipt(1))])) is None


@pytest.mark.parametrize("unusable", ["{", "null", "[]"])
def test_unreadable_optional_receipt_cannot_attest_a_send(unusable):
    assert _request_count(iter([row(0, coder=unusable)])) is None


@pytest.mark.parametrize("field", RequestIdentity.model_fields)
def test_unrelated_or_misbound_receipts_cannot_reclassify_a_legacy_error(field):
    wrong = {**IDENTITY, field: 1 if field == "generation" else "unrelated"}
    for mismatch in (
        receipt(0, outer=wrong),
        receipt(1, inner=wrong),
        receipt(1, outer=wrong, inner=wrong),
    ):
        assert _request_count(iter([row(0, coder=mismatch)])) is None
    unspecified = json.dumps(
        {"identity": IDENTITY, "model_request": {"identity": IDENTITY}}
    )
    assert _request_count(iter([row(0, reviewer=unspecified)])) is None
