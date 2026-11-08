"""Monotonic usage supplementation and evidence-backed cost reconciliation."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from test_store import (
    NOW,
    Seed,
    admit,
    entity_id,
    make_request_accounting,
    make_seed,
    start_attempt,
    table_counts,
)

from macp.contracts.domain import BudgetRequest, BudgetReservation, Usage
from macp.storage.sqlite_store import ConflictError, SQLiteStore, StoreError


def stored_usage(path: Path) -> Usage:
    """Read the sole durable observation without changing the writer state."""
    with closing(sqlite3.connect(path)) as connection:
        row = connection.execute("SELECT data FROM usage").fetchone()
    assert row is not None
    return Usage.model_validate_json(row[0])


def observed_usage(usage: Usage, **updates: object) -> Usage:
    """Supply one complete observed snapshot, retaining attribution and estimates."""
    return usage.model_copy(
        update={"total_tokens": 50, "usage_source": "fake", **updates}
    )


def reconciled(
    reservation: BudgetReservation,
    *,
    state: str = "settled",
    cost: Decimal | None = None,
    currency: str | None = None,
) -> BudgetReservation:
    """Build a host settlement that the store must compare to durable evidence."""
    return reservation.model_copy(
        update={
            "state": state,
            "actual_model_calls": 1,
            "actual_tokens": 50,
            "actual_cost": cost,
            "currency": currency if currency is not None else reservation.currency,
            "reconciled_at": NOW + timedelta(seconds=2),
            "released_at": NOW + timedelta(seconds=3) if state == "released" else None,
        }
    )


def allocation(
    seed: Seed, *, cost: Decimal | None = Decimal(1), currency: str | None = "USD"
) -> BudgetReservation:
    return BudgetReservation(
        reservation_id=entity_id("reservation", 9),
        root_ledger_id=seed.run.root_ledger_id,
        run_id=seed.run.run_id,
        task_id=seed.task.task_id,
        kind="child_allocation",
        reserved_maximum=BudgetRequest(max_model_calls=2, max_tokens=200),
        reserved_cost=cost,
        currency=currency,
        created_at=NOW,
    )


@pytest.mark.parametrize("fresh_usage_id", [False, True])
@pytest.mark.parametrize("state", ["settled", "released"])
def test_unknown_usage_can_be_completed_without_duplicate_accounting(
    tmp_path: Path, fresh_usage_id: bool, state: str
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    reservation, usage = make_request_accounting(seed)
    completed = observed_usage(usage)
    if fresh_usage_id:
        completed = completed.model_copy(update={"usage_id": entity_id("usage", 1)})
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(reservation)
            transaction.record_usage(usage)
        with store.transaction() as transaction:
            transaction.record_usage(completed)
            transaction.record_usage(completed)
            transaction.put_reservation(reconciled(reservation, state=state))
        with store.transaction() as transaction:
            transaction.record_usage(completed)
            transaction.record_usage(
                completed.model_copy(update={"usage_id": entity_id("usage", 2)})
            )
            saved = transaction.get_reservation(reservation.reservation_id)
        assert saved is not None and saved.state == state
        assert saved.actual_tokens == 50
    assert table_counts(path, "usage") == {"usage": 1}
    assert stored_usage(path) == completed.model_copy(
        update={"usage_id": usage.usage_id}
    )


def test_partial_observations_remain_unknown_until_explicitly_supplied(
    tmp_path: Path,
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    reservation, usage = make_request_accounting(seed)
    partial = usage.model_copy(update={"input_tokens": 10, "usage_source": "fake"})
    components = partial.model_copy(update={"output_tokens": 40})
    completed = components.model_copy(
        update={
            "total_tokens": 50,
            "finished_at": NOW + timedelta(seconds=1),
            "duration_ms": 1000,
        }
    )
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(reservation)
            transaction.record_usage(usage)
        for observation in (partial, components):
            with store.transaction() as transaction:
                transaction.record_usage(observation)
        assert stored_usage(path).total_tokens is None
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_reservation(reconciled(reservation))
        with store.transaction() as transaction:
            transaction.record_usage(completed)
            transaction.put_reservation(reconciled(reservation))
    assert stored_usage(path) == completed


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("total_tokens", 51),
        ("total_tokens", None),
        ("actual_cost", Decimal("0.6")),
        ("actual_cost", None),
        ("currency", "EUR"),
        ("duration_ms", 999),
        ("duration_ms", None),
        ("finished_at", NOW + timedelta(seconds=2)),
        ("model", "another-model"),
        ("started_at", NOW - timedelta(seconds=1)),
        ("run_id", entity_id("run", 1)),
        ("task_id", entity_id("task", 1)),
        ("attempt_id", entity_id("attempt", 1)),
        ("session_id", entity_id("session", 1)),
        ("agent_id", entity_id("agent", 1)),
        ("generation", 1),
        ("reservation_id", entity_id("reservation", 1)),
    ],
)
def test_usage_rejects_changed_known_values_and_rebound_attribution(
    tmp_path: Path, field: str, value: object
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    reservation, usage = make_request_accounting(seed)
    known = observed_usage(
        usage,
        actual_cost=Decimal("0.5"),
        currency="USD",
        finished_at=NOW + timedelta(seconds=1),
        duration_ms=1000,
    )
    changed = known.model_copy(update={field: value})
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(reservation)
            transaction.record_usage(known)
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.record_usage(changed)
    assert stored_usage(path) == known


def test_usage_provenance_and_estimate_metadata_cannot_be_rewritten(
    tmp_path: Path,
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    reservation, usage = make_request_accounting(seed)
    original = usage.model_copy(
        update={
            "usage_source": "fake",
            "estimated_total_tokens": 80,
            "estimate_source": "fixture",
            "estimate_method": "upper-bound",
            "estimate_version": "v1",
        }
    )
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(reservation)
            transaction.record_usage(original)
        for update in (
            {"usage_source": "unavailable"},
            {"estimated_total_tokens": 50},
            {"estimate_version": "v2"},
        ):
            with pytest.raises(ConflictError), store.transaction() as transaction:
                transaction.record_usage(original.model_copy(update=update))
        with store.transaction() as transaction:
            transaction.record_usage(observed_usage(original))
    assert stored_usage(path).estimated_total_tokens == 80


def test_usage_id_cannot_alias_another_physical_request_attempt(tmp_path: Path) -> None:
    seed = make_seed()
    reservation, usage = make_request_accounting(seed)
    other = usage.model_copy(
        update={"usage_id": entity_id("usage", 1), "request_attempt_index": 1}
    )
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(reservation)
            transaction.record_usage(usage)
            transaction.record_usage(other)
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.record_usage(observed_usage(usage, usage_id=other.usage_id))


def test_caught_conflict_rolls_back_an_earlier_usage_supplement(tmp_path: Path) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    reservation, usage = make_request_accounting(seed)
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(reservation)
            transaction.record_usage(usage)
        with pytest.raises(StoreError), store.transaction() as transaction:
            transaction.record_usage(observed_usage(usage))
            with pytest.raises(ConflictError):
                transaction.record_usage(observed_usage(usage, total_tokens=51))
    assert stored_usage(path) == usage


def test_terminal_reservation_allows_replay_but_not_late_supplements(
    tmp_path: Path,
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    reservation, usage = make_request_accounting(seed)
    known = observed_usage(usage)
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(reservation)
            transaction.record_usage(known)
            transaction.put_reservation(reconciled(reservation))
        with store.transaction() as transaction:
            transaction.record_usage(known)
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.record_usage(known.model_copy(update={"input_tokens": 10}))
    assert stored_usage(path) == known


def test_late_old_generation_usage_is_accounting_without_new_effect_authority(
    tmp_path: Path,
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    reservation, usage = make_request_accounting(seed)
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(reservation)
            transaction.record_usage(usage)
            attempt = transaction.get_attempt(seed.attempt.attempt_id)
            assert attempt is not None
            transaction.put_attempt(
                attempt.model_copy(
                    update={"state": "ended", "exit_reason": "host_restarted"}
                ),
                seed.fence,
            )
            transaction.put_task(
                seed.task.model_copy(update={"revision": 1, "current_generation": 1}),
                0,
                seed.fence,
            )
        with store.transaction() as transaction:
            transaction.record_usage(observed_usage(usage))
            transaction.put_reservation(reconciled(reservation))
        assert store.get_task(seed.task.task_id).current_generation == 1
    assert stored_usage(path).generation == 0
    assert table_counts(path, "operations", "outbox") == {"operations": 0, "outbox": 0}


@pytest.mark.parametrize("state", ["settled", "released"])
@pytest.mark.parametrize("cost", [Decimal(0), Decimal("0.5")])
@pytest.mark.parametrize("cost_hold", [False, True])
def test_parent_and_request_settlement_retain_real_cost_and_currency(
    tmp_path: Path, state: str, cost: Decimal, cost_hold: bool
) -> None:
    seed = make_seed()
    parent = (
        allocation(seed) if cost_hold else allocation(seed, cost=None, currency=None)
    )
    request, usage = make_request_accounting(seed)
    request = request.model_copy(
        update={
            "parent_reservation_id": parent.reservation_id,
            "reserved_cost": Decimal(1) if cost_hold else None,
            "currency": "USD" if cost_hold else None,
        }
    )
    known = observed_usage(usage, actual_cost=cost, currency="USD")
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(parent)
            transaction.put_reservation(request)
            transaction.record_usage(known)
        with store.transaction() as transaction:
            transaction.put_reservation(
                reconciled(request, state=state, cost=cost, currency="USD")
            )
            transaction.put_reservation(
                reconciled(parent, state=state, cost=cost, currency="USD")
            )
        with store.transaction() as transaction:
            saved = transaction.get_reservation(parent.reservation_id)
        assert (
            saved is not None and saved.actual_cost == cost and saved.currency == "USD"
        )


@pytest.mark.parametrize("bad_cost", [Decimal(0), Decimal("0.4"), Decimal("0.6")])
def test_parent_cost_must_equal_child_cost_and_failure_rolls_back(
    tmp_path: Path, bad_cost: Decimal
) -> None:
    seed = make_seed()
    parent = allocation(seed)
    request, usage = make_request_accounting(seed)
    request = request.model_copy(
        update={"parent_reservation_id": parent.reservation_id, "currency": "USD"}
    )
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(parent)
            transaction.put_reservation(request)
            transaction.record_usage(
                observed_usage(usage, actual_cost=Decimal("0.5"), currency="USD")
            )
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_reservation(
                reconciled(request, cost=Decimal("0.5"), currency="USD")
            )
            transaction.put_reservation(reconciled(parent, cost=bad_cost))
        with store.transaction() as transaction:
            assert transaction.get_reservation(parent.reservation_id) == parent
            assert transaction.get_reservation(request.reservation_id) == request


@pytest.mark.parametrize("target", ["request", "parent"])
@pytest.mark.parametrize("bad_cost", [None, Decimal(0)])
def test_fully_known_cost_cannot_be_dropped_even_without_a_cost_hold(
    tmp_path: Path, target: str, bad_cost: Decimal | None
) -> None:
    seed = make_seed()
    parent = allocation(seed, cost=None, currency="USD")
    request, usage = make_request_accounting(seed)
    request = request.model_copy(
        update={"parent_reservation_id": parent.reservation_id, "currency": "USD"}
    )
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(parent)
            transaction.put_reservation(request)
            transaction.record_usage(
                observed_usage(usage, actual_cost=Decimal("0.5"), currency="USD")
            )
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_reservation(
                reconciled(
                    request, cost=bad_cost if target == "request" else Decimal("0.5")
                )
            )
            if target == "parent":
                transaction.put_reservation(reconciled(parent, cost=bad_cost))


@pytest.mark.parametrize("target", ["request", "parent"])
def test_unknown_cost_stays_null_and_cannot_be_fabricated_as_zero(
    tmp_path: Path, target: str
) -> None:
    seed = make_seed()
    parent = allocation(seed, cost=None, currency="USD")
    request, usage = make_request_accounting(seed)
    request = request.model_copy(
        update={"parent_reservation_id": parent.reservation_id, "currency": "USD"}
    )
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(parent)
            transaction.put_reservation(request)
            transaction.record_usage(observed_usage(usage))
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_reservation(
                reconciled(request, cost=Decimal(0) if target == "request" else None)
            )
            if target == "parent":
                transaction.put_reservation(reconciled(parent, cost=Decimal(0)))
        with store.transaction() as transaction:
            transaction.put_reservation(reconciled(request))
            transaction.put_reservation(reconciled(parent))
        with store.transaction() as transaction:
            assert (
                transaction.get_reservation(parent.reservation_id).actual_cost is None
            )


def test_parent_cannot_claim_another_currency_for_known_child_cost(
    tmp_path: Path,
) -> None:
    seed = make_seed()
    parent = allocation(seed)
    request, usage = make_request_accounting(seed)
    request = request.model_copy(
        update={"parent_reservation_id": parent.reservation_id, "currency": "EUR"}
    )
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(parent)
            transaction.put_reservation(request)
            transaction.record_usage(
                observed_usage(usage, actual_cost=Decimal("0.5"), currency="EUR")
            )
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_reservation(reconciled(request, cost=Decimal("0.5")))
            transaction.put_reservation(reconciled(parent, cost=Decimal("0.5")))


def test_new_child_cannot_be_settled_under_an_already_settled_parent(
    tmp_path: Path,
) -> None:
    seed = make_seed()
    parent = allocation(seed, cost=None, currency=None)
    request, usage = make_request_accounting(seed)
    request = request.model_copy(
        update={"parent_reservation_id": parent.reservation_id}
    )
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(parent)
            transaction.put_reservation(
                reconciled(parent).model_copy(
                    update={"actual_model_calls": 0, "actual_tokens": 0}
                )
            )
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_reservation(request)
            transaction.record_usage(observed_usage(usage))
            transaction.put_reservation(reconciled(request))
        with store.transaction() as transaction:
            assert transaction.get_reservation(request.reservation_id) is None


@pytest.mark.parametrize("state", ["settled", "released"])
def test_unknown_child_cost_cannot_close_below_an_ancestor_cost_hold(
    tmp_path: Path, state: str
) -> None:
    seed = make_seed()
    ancestor = allocation(seed)
    parent = allocation(seed, cost=None, currency=None).model_copy(
        update={
            "reservation_id": entity_id("reservation", 10),
            "parent_reservation_id": ancestor.reservation_id,
        }
    )
    request, usage = make_request_accounting(seed)
    request = request.model_copy(
        update={"parent_reservation_id": parent.reservation_id}
    )
    known_tokens = observed_usage(usage)
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(ancestor)
            transaction.put_reservation(parent)
            transaction.put_reservation(request)
            transaction.record_usage(known_tokens)
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_reservation(reconciled(request, state=state))
        with store.transaction() as transaction:
            assert transaction.get_reservation(request.reservation_id) == request
            transaction.record_usage(
                known_tokens.model_copy(
                    update={"actual_cost": Decimal("0.5"), "currency": "USD"}
                )
            )
            transaction.put_reservation(
                reconciled(request, state=state, cost=Decimal("0.5"), currency="USD")
            )
            transaction.put_reservation(
                reconciled(parent, state=state, cost=Decimal("0.5"), currency="USD")
            )
            transaction.put_reservation(
                reconciled(ancestor, state=state, cost=Decimal("0.5"))
            )


@pytest.mark.parametrize("second_cost", [None, Decimal("0.3")])
def test_multiple_child_costs_are_aggregated_without_unknown_partial_totals(
    tmp_path: Path, second_cost: Decimal | None
) -> None:
    seed = make_seed()
    parent = allocation(seed, cost=None, currency="USD")
    request, usage = make_request_accounting(seed)
    first = request.model_copy(
        update={"parent_reservation_id": parent.reservation_id, "currency": "USD"}
    )
    second = first.model_copy(
        update={
            "reservation_id": entity_id("reservation", 1),
            "request_id": entity_id("request", 1),
        }
    )
    second_usage = usage.model_copy(
        update={
            "usage_id": entity_id("usage", 1),
            "reservation_id": second.reservation_id,
            "request_id": second.request_id,
        }
    )
    aggregate_cost = None if second_cost is None else Decimal("0.8")
    parent_result = reconciled(parent, cost=aggregate_cost).model_copy(
        update={"actual_model_calls": 2, "actual_tokens": 100}
    )
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(parent)
            transaction.put_reservation(first)
            transaction.put_reservation(second)
            transaction.record_usage(
                observed_usage(usage, actual_cost=Decimal("0.5"), currency="USD")
            )
            transaction.record_usage(
                observed_usage(second_usage, actual_cost=second_cost, currency="USD")
            )
            transaction.put_reservation(reconciled(first, cost=Decimal("0.5")))
            transaction.put_reservation(reconciled(second, cost=second_cost))
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_reservation(
                parent_result.model_copy(update={"actual_cost": Decimal("0.5")})
            )
        with store.transaction() as transaction:
            transaction.put_reservation(parent_result)
            saved = transaction.get_reservation(parent.reservation_id)
        assert saved.actual_cost == aggregate_cost


def test_mixed_child_currencies_cannot_be_implicitly_converted(tmp_path: Path) -> None:
    seed = make_seed()
    parent = allocation(seed, cost=None, currency="USD")
    request, usage = make_request_accounting(seed)
    first = request.model_copy(
        update={"parent_reservation_id": parent.reservation_id, "currency": "USD"}
    )
    second = first.model_copy(
        update={
            "reservation_id": entity_id("reservation", 1),
            "request_id": entity_id("request", 1),
            "currency": "EUR",
        }
    )
    second_usage = usage.model_copy(
        update={
            "usage_id": entity_id("usage", 1),
            "reservation_id": second.reservation_id,
            "request_id": second.request_id,
        }
    )
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(parent)
            transaction.put_reservation(first)
            transaction.put_reservation(second)
            transaction.record_usage(
                observed_usage(usage, actual_cost=Decimal("0.5"), currency="USD")
            )
            transaction.record_usage(
                observed_usage(second_usage, actual_cost=Decimal("0.5"), currency="EUR")
            )
            transaction.put_reservation(reconciled(first, cost=Decimal("0.5")))
            transaction.put_reservation(reconciled(second, cost=Decimal("0.5")))
        for amount in (None, Decimal("0.5"), Decimal(1)):
            with pytest.raises(ConflictError), store.transaction() as transaction:
                transaction.put_reservation(
                    reconciled(parent, cost=amount).model_copy(
                        update={"actual_model_calls": 2, "actual_tokens": 100}
                    )
                )


def test_reservation_currency_cannot_change_after_it_is_known(tmp_path: Path) -> None:
    seed = make_seed()
    reservation, usage = make_request_accounting(seed)
    reservation = reservation.model_copy(update={"currency": "USD"})
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(reservation)
            transaction.record_usage(
                observed_usage(usage, actual_cost=Decimal("0.5"), currency="EUR")
            )
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_reservation(
                reconciled(reservation, cost=Decimal("0.5"), currency="EUR")
            )


@pytest.mark.parametrize("fresh_usage_id", [False, True])
def test_closed_reservation_rejects_supplementation_through_new_usage_alias(
    tmp_path: Path, fresh_usage_id: bool
) -> None:
    seed = make_seed()
    reservation, usage = make_request_accounting(seed)
    known = observed_usage(usage)
    later = known.model_copy(update={"input_tokens": 10})
    if fresh_usage_id:
        later = later.model_copy(update={"usage_id": entity_id("usage", 1)})
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(reservation)
            transaction.record_usage(known)
            transaction.put_reservation(reconciled(reservation, state="released"))
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.record_usage(later)


def test_supplement_and_release_survive_reopen_and_return_unused_capacity(
    tmp_path: Path,
) -> None:
    path = tmp_path / "store.sqlite3"
    seed = make_seed()
    reservation, usage = make_request_accounting(seed)
    reservation = reservation.model_copy(
        update={"reserved_maximum": BudgetRequest(max_model_calls=2, max_tokens=1000)}
    )
    next_hold = reservation.model_copy(
        update={
            "reservation_id": entity_id("reservation", 1),
            "request_id": entity_id("request", 1),
            "reserved_maximum": BudgetRequest(max_model_calls=1, max_tokens=950),
        }
    )
    with SQLiteStore(path) as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(reservation)
            transaction.record_usage(usage)
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_reservation(next_hold)
    with SQLiteStore(path) as reopened, reopened.transaction() as transaction:
        transaction.record_usage(observed_usage(usage))
        transaction.put_reservation(reconciled(reservation, state="released"))
        transaction.put_reservation(next_hold)
    with SQLiteStore(path) as reopened, reopened.transaction() as transaction:
        saved = transaction.get_reservation(reservation.reservation_id)
        assert (
            saved is not None
            and saved.state == "released"
            and saved.actual_tokens == 50
        )
        assert transaction.get_reservation(next_hold.reservation_id) == next_hold
        transaction.record_usage(observed_usage(usage))
    assert table_counts(path, "usage") == {"usage": 1}
    assert stored_usage(path) == observed_usage(usage)


def test_settled_child_and_parent_can_be_released_without_changing_cost(
    tmp_path: Path,
) -> None:
    seed = make_seed()
    parent = allocation(seed)
    request, usage = make_request_accounting(seed)
    request = request.model_copy(
        update={"parent_reservation_id": parent.reservation_id, "currency": "USD"}
    )
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(parent)
            transaction.put_reservation(request)
            transaction.record_usage(
                observed_usage(usage, actual_cost=Decimal("0.5"), currency="USD")
            )
            transaction.put_reservation(reconciled(request, cost=Decimal("0.5")))
            transaction.put_reservation(reconciled(parent, cost=Decimal("0.5")))
        with store.transaction() as transaction:
            transaction.put_reservation(
                reconciled(request, state="released", cost=Decimal("0.5"))
            )
            transaction.put_reservation(
                reconciled(parent, state="released", cost=Decimal("0.5"))
            )
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_reservation(
                reconciled(parent, state="released", cost=Decimal(0))
            )


@pytest.mark.parametrize("state", ["settled", "released"])
@pytest.mark.parametrize(
    ("calls", "tokens", "cost"),
    [
        (1, 0, Decimal(0)),
        (0, 50, Decimal(0)),
        (0, 0, Decimal("0.75")),
        (1, 50, Decimal("0.75")),
    ],
)
def test_empty_allocation_rejects_fabricated_charges(
    tmp_path: Path, state: str, calls: int, tokens: int, cost: Decimal
) -> None:
    seed = make_seed()
    parent = allocation(seed)
    fabricated = reconciled(parent, state=state, cost=cost).model_copy(
        update={"actual_model_calls": calls, "actual_tokens": tokens}
    )
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(parent)
        with pytest.raises(ConflictError), store.transaction() as transaction:
            transaction.put_reservation(fabricated)
        with store.transaction() as transaction:
            assert transaction.get_reservation(parent.reservation_id) == parent


@pytest.mark.parametrize(
    ("held_cost", "currency", "actual_cost"),
    [
        (Decimal(1), "USD", Decimal(0)),
        (None, "USD", Decimal(0)),
        (None, None, None),
    ],
)
def test_empty_allocation_releases_zero_usage_without_inventing_cost_or_currency(
    tmp_path: Path,
    held_cost: Decimal | None,
    currency: str | None,
    actual_cost: Decimal | None,
) -> None:
    seed = make_seed()
    parent = allocation(seed, cost=held_cost, currency=currency)
    settled = reconciled(parent, cost=actual_cost).model_copy(
        update={"actual_model_calls": 0, "actual_tokens": 0}
    )
    released = settled.model_copy(
        update={"state": "released", "released_at": NOW + timedelta(seconds=3)}
    )
    with SQLiteStore(tmp_path / "store.sqlite3") as store:
        admit(store, seed)
        start_attempt(store, seed)
        with store.transaction() as transaction:
            transaction.put_reservation(parent)
            transaction.put_reservation(settled)
        with store.transaction() as transaction:
            transaction.put_reservation(released)
            saved = transaction.get_reservation(parent.reservation_id)
        assert saved == released
        assert saved.actual_cost == actual_cost and saved.currency == currency
