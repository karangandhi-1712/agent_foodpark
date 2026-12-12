from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.state import State

DAY = date(2026, 12, 14)


def test_paid_state_and_dedupe(tmp_path) -> None:
    state = State(tmp_path / "state.db")
    assert not state.is_paid(DAY, "lunch")

    state.record_paid(
        DAY,
        "lunch",
        order_no="ORD-1",
        amount=Decimal("310"),
        items=[{"name": "Paneer Biryani"}],
    )
    assert state.is_paid(DAY, "lunch")
    assert state.status_of(DAY, "lunch") == "paid"
    assert not state.is_paid(DAY, "dinner")


def test_paid_row_survives_restart(tmp_path) -> None:
    path = tmp_path / "state.db"
    State(path).record_paid(
        DAY, "breakfast", order_no="ORD-9", amount=Decimal("120"), items=[]
    )

    reopened = State(path)
    assert reopened.is_paid(DAY, "breakfast")
    assert reopened.daily_spend(DAY) == Decimal("120")


def test_daily_spend_counts_paid_only(tmp_path) -> None:
    state = State(tmp_path / "state.db")
    state.record_paid(DAY, "lunch", order_no="1", amount=Decimal("100"), items=[])
    state.record_paid(DAY, "dinner", order_no="2", amount=Decimal("50"), items=[])
    state.record_status(DAY, "snacks", "skipped")
    assert state.daily_spend(DAY) == Decimal("150")


def test_latest_status_wins_but_order_no_is_kept(tmp_path) -> None:
    state = State(tmp_path / "state.db")
    state.record_status(DAY, "lunch", "unpaid", "ORD-5 payment failed")
    state.record_paid(DAY, "lunch", order_no="ORD-5", amount=Decimal("200"), items=[])
    assert state.is_paid(DAY, "lunch")

    state.record_status(DAY, "lunch", "skipped")
    assert state.status_of(DAY, "lunch") == "skipped"


def test_meal_names_are_casefolded(tmp_path) -> None:
    state = State(tmp_path / "state.db")
    state.record_paid(DAY, "Lunch", order_no="1", amount=Decimal("1"), items=[])
    assert state.is_paid(DAY, "lunch")


def test_kv_roundtrip(tmp_path) -> None:
    state = State(tmp_path / "state.db")
    assert state.get_kv("forced:2026-12-14") is None
    state.set_kv("forced:2026-12-14", "holiday")
    assert state.get_kv("forced:2026-12-14") == "holiday"


def test_approval_status(tmp_path) -> None:
    state = State(tmp_path / "state.db")
    assert state.approval_status(DAY, "lunch") is None
    state.set_approval(DAY, "lunch", "{}", "pending")
    assert state.approval_status(DAY, "lunch") == "pending"
    state.set_approval(DAY, "lunch", "{}", "approved")
    assert state.approval_status(DAY, "lunch") == "approved"
