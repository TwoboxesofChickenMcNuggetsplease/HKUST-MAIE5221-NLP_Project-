"""Read-only reconciliation of durable workspace request observations, including old writers."""

from __future__ import annotations

import json
import sqlite3
from itertools import chain, groupby
from operator import itemgetter

from macp.adapters.provider_usage import RequestIdentity


def _receipt_count(raw: str | None, identity: dict) -> int | None:
    if raw is None:
        return None
    try:
        receipt = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(receipt, dict):
        return None
    record = receipt.get("model_request")
    if (
        not isinstance(record, dict)
        or receipt.get("identity") != identity
        or record.get("identity") != identity
    ):
        return None
    # Do not let the model's default request_attempts=1 fabricate evidence for an old receipt.
    count = record.get("request_attempts")
    return count if type(count) is int and count >= 0 else None


def _request_count(rows) -> int | None:
    first = next(rows)
    identity = {key: first[key] for key in RequestIdentity.model_fields}
    counts = {
        n
        for key in ("coder", "reviewer")
        if (n := _receipt_count(first[key], identity)) is not None
    }
    witnessed, ambiguous = set(), False
    for row in chain((first,), rows):
        index = row["request_attempt_index"]
        if index is None:  # Allocating a hold does not send a request.
            continue
        # The old host's only synthetic usage was attempt index 0, unavailable,
        # after a failed turn. A successful post-response row, an explicit
        # adapter measurement or a separately recorded retry still witnesses a send.
        if (
            index > 0
            or row["source"] in {"provider", "fake"}
            or (row["source"] == "unavailable" and row["success"])
        ):
            witnessed.add(index)
        else:
            ambiguous = True
    if counts:
        # Receipts are totals for this request, not additional physical sends.
        # Two disagreeing receipts/observations do not establish an exact total.
        if len(counts) != 1:
            return None
        count = counts.pop()
        return count if max(witnessed, default=-1) < count else None
    # The caller selects only physical request holds. If the process stopped
    # before *either* observation could commit, the hold alone proves neither
    # a send nor a non-send (unlike a Run with no request holds at all).
    # A later retry with missing earlier indexes attests to a send, not an exact total.
    if ambiguous or not witnessed or max(witnessed) + 1 != len(witnessed):
        return None
    return len(witnessed)


def observed_requests(
    db: sqlite3.Connection, work_item_id: str, *, has_coder: bool, has_reviewer: bool
) -> int | None:
    """Count each authenticated Run's physical sends once, or null if indeterminate."""
    # Indexes identify the host's physical request and admission. Neither JSON from a
    # different attempt/member nor colliding outer receipt keys can witness a send.
    coder = "c.data" if has_coder else "NULL"
    reviewer = "v.data" if has_reviewer else "NULL"
    coder_join = (
        """LEFT JOIN collab_coder_turn_inputs c ON c.request_id=h.request_id
                    AND c.attempt_id=h.attempt_id AND c.work_item_id=b.work_item_id"""
        if has_coder
        else ""
    )
    reviewer_join = (
        """LEFT JOIN collab_review_turn_receipts v ON v.request_id=h.request_id
                       AND v.attempt_id=h.attempt_id"""
        if has_reviewer
        else ""
    )
    rows = db.execute(
        f"""SELECT h.run_id, h.task_id, a.attempt_id, a.session_id, s.agent_id,
                   a.generation, h.request_id, h.reservation_id AS budget_reservation_id,
                   u.request_attempt_index, json_extract(u.data, '$.usage_source') AS source,
                   json_type(u.data, '$.error_code')='null' AS success,
                   {coder} AS coder, {reviewer} AS reviewer
            FROM collab_bindings b JOIN runs r ON r.run_id=b.run_id
            JOIN reservations h ON h.root_ledger_id=r.root_ledger_id AND h.run_id=b.run_id
            JOIN attempts a ON a.attempt_id=h.attempt_id AND a.task_id=h.task_id
            JOIN sessions s ON s.session_id=a.session_id AND s.run_id=h.run_id
            LEFT JOIN usage u ON u.request_id=h.request_id AND u.run_id=h.run_id
                   AND u.attempt_id=h.attempt_id AND u.reservation_id=h.reservation_id
            {coder_join} {reviewer_join}
            WHERE b.work_item_id=? AND h.request_id IS NOT NULL
                  AND json_extract(h.data, '$.kind')='model_request'
            ORDER BY h.reservation_id, u.request_attempt_index""",
        (work_item_id,),
    )
    total = 0
    for _, group in groupby(rows, key=itemgetter("budget_reservation_id")):
        count = _request_count(group)
        if count is None:
            return None  # Never publish a known subset as an exact Run-wide total.
        total += count
    return total
