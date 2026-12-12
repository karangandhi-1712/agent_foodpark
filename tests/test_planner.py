from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from app.models import MenuItem
from app.planner import Planner, load_preferences, normalize

PREFS = Path(__file__).resolve().parent.parent / "config" / "prefs.yaml"


@pytest.fixture(scope="module")
def planner() -> Planner:
    return Planner(load_preferences(PREFS))


def item(name: str, price: str = "100", stock: int = 5, item_id: str | None = None) -> MenuItem:
    return MenuItem.from_api(
        {
            "meitid": item_id or name.lower().replace(" ", "-"),
            "meitdes": name,
            "retrt": price,
            "skuid": "1",
            "tb": "1",
            "StockQty": stock,
            "odtdes": "Test Stall",
        }
    )


BIG = Decimal("10000")


def names(plan) -> list[str]:
    assert plan.basket is not None
    return [line.item.name for line in plan.basket.lines]


def test_breakfast_picks_top_ranked_main_plus_tea(planner: Planner) -> None:
    menu = [item("Paneer Paratha", "120"), item("Aloo Paratha", "100"), item("Tea", "20")]
    plan = planner.plan("breakfast", menu, spend_limit=BIG)
    assert names(plan) == ["Paneer Paratha", "Tea"]


def test_breakfast_orders_only_one_main(planner: Planner) -> None:
    menu = [
        item("Paneer Paratha", "120"),
        item("Aloo Paratha", "100"),
        item("Plain Dosa", "80"),
        item("Tea", "20"),
    ]
    plan = planner.plan("breakfast", menu, spend_limit=BIG)
    assert names(plan).count("Paneer Paratha") == 1
    assert "Aloo Paratha" not in names(plan)
    assert "Plain Dosa" not in names(plan)


def test_breakfast_falls_back_down_the_rank(planner: Planner) -> None:
    menu = [item("Aloo Paratha", "100"), item("Plain Dosa", "80")]
    plan = planner.plan("breakfast", menu, spend_limit=BIG)
    assert names(plan) == ["Aloo Paratha"]


def test_breakfast_without_tea_orders_main_only(planner: Planner) -> None:
    menu = [item("Paneer Paratha", "120")]
    plan = planner.plan("breakfast", menu, spend_limit=BIG)
    assert names(plan) == ["Paneer Paratha"]


def test_tea_alone_does_not_trigger_a_meal(planner: Planner) -> None:
    menu = [item("Tea", "20")]
    plan = planner.plan("breakfast", menu, spend_limit=BIG)
    assert plan.basket is None
    assert plan.reason == "main_unavailable"


def test_sold_out_main_is_ignored(planner: Planner) -> None:
    menu = [item("Paneer Paratha", "120", stock=0), item("Plain Dosa", "80", stock=2)]
    plan = planner.plan("breakfast", menu, spend_limit=BIG)
    assert names(plan) == ["Plain Dosa"]


def test_lunch_prefers_paneer_biryani_and_adds_side_and_lassi(planner: Planner) -> None:
    menu = [
        item("Veg Biryani", "150"),
        item("Paneer Biryani", "180"),
        item("Baby Corn 65", "90"),
        item("Aloo 65", "70"),
        item("Lassi", "40"),
    ]
    plan = planner.plan("lunch", menu, spend_limit=BIG)
    assert names(plan) == ["Paneer Biryani", "Baby Corn 65", "Lassi"]


def test_lunch_uses_veg_biryani_when_paneer_sold_out(planner: Planner) -> None:
    menu = [item("Veg Biryani", "150"), item("Baby Corn 65", "90"), item("Lassi", "40")]
    plan = planner.plan("lunch", menu, spend_limit=BIG)
    assert names(plan) == ["Veg Biryani", "Baby Corn 65", "Lassi"]


def test_lunch_fallback_replaces_the_whole_basket(planner: Planner) -> None:
    menu = [
        item("Plain Rice", "60"),
        item("Paneer Chatpata", "140"),
        item("Butter Phulka", "25"),
        item("Lassi", "40"),
        item("Baby Corn 65", "90"),
    ]
    plan = planner.plan("lunch", menu, spend_limit=BIG)
    assert plan.basket is not None
    assert plan.basket.used_fallback is True
    assert names(plan) == ["Plain Rice", "Paneer Chatpata", "Butter Phulka"]
    assert "Lassi" not in names(plan)


def test_lunch_fallback_without_rice_orders_nothing(planner: Planner) -> None:
    menu = [item("Paneer Chatpata", "140"), item("Butter Phulka", "25"), item("Lassi", "40")]
    plan = planner.plan("lunch", menu, spend_limit=BIG)
    assert plan.basket is None
    assert plan.reason == "fallback_incomplete"


def test_lunch_fallback_without_optional_phulka_is_allowed(planner: Planner) -> None:
    menu = [item("Plain Rice", "60"), item("Paneer Chatpata", "140")]
    plan = planner.plan("lunch", menu, spend_limit=BIG)
    assert plan.basket is not None
    assert plan.basket.used_fallback is True
    assert names(plan) == ["Plain Rice", "Paneer Chatpata"]


def test_lunch_never_orders_unlisted_items(planner: Planner) -> None:
    menu = [item("Chicken Biryani", "220"), item("French Fries", "80"), item("Lassi", "40")]
    plan = planner.plan("lunch", menu, spend_limit=BIG)
    assert plan.basket is None
    assert plan.reason == "fallback_incomplete"


def test_dinner_has_no_drink_slot(planner: Planner) -> None:
    menu = [item("Paneer Dosa", "130"), item("Butter Phulka", "25"), item("Lassi", "40")]
    plan = planner.plan("dinner", menu, spend_limit=BIG)
    assert names(plan) == ["Paneer Dosa", "Butter Phulka"]


def test_snacks_basket(planner: Planner) -> None:
    menu = [
        item("Yellow Pudding Cake", "60"),
        item("Dahi Samosa", "50"),
        item("Tea", "20"),
    ]
    plan = planner.plan("snacks", menu, spend_limit=BIG)
    assert names(plan) == ["Yellow Pudding Cake", "Dahi Samosa", "Tea"]


def test_budget_drops_drink_then_side(planner: Planner) -> None:
    menu = [
        item("Paneer Biryani", "180"),
        item("Baby Corn 65", "90"),
        item("Lassi", "40"),
    ]
    plan = planner.plan("lunch", menu, spend_limit=Decimal("280"), trim=True)
    assert names(plan) == ["Paneer Biryani", "Baby Corn 65"]

    plan = planner.plan("lunch", menu, spend_limit=Decimal("220"), trim=True)
    assert names(plan) == ["Paneer Biryani"]


def test_main_over_budget_skips_the_meal(planner: Planner) -> None:
    menu = [item("Paneer Biryani", "180"), item("Lassi", "40")]
    plan = planner.plan("lunch", menu, spend_limit=Decimal("150"), trim=True)
    assert plan.basket is None
    assert plan.reason == "over_budget"


def test_fixed_basket_is_never_trimmed(planner: Planner) -> None:
    menu = [
        item("Paneer Biryani", "180"),
        item("Baby Corn 65", "90"),
        item("Lassi", "40"),
    ]
    # 310 total, limit 200: fixed mode must skip rather than drop the drink.
    plan = planner.plan("lunch", menu, spend_limit=Decimal("200"), trim=False)
    assert plan.basket is None
    assert plan.reason == "over_budget"

    plan = planner.plan("lunch", menu, spend_limit=Decimal("320"), trim=False)
    assert names(plan) == ["Paneer Biryani", "Baby Corn 65", "Lassi"]


def test_matching_normalizes_punctuation_and_case(planner: Planner) -> None:
    menu = [item("Veg. Biryani", "150"), item("LASSI", "40")]
    plan = planner.plan("lunch", menu, spend_limit=BIG)
    assert names(plan) == ["Veg. Biryani", "LASSI"]


def test_prefs_disable_cap_and_trim_for_this_month(planner: Planner) -> None:
    assert planner.prefs.daily_cap is False
    assert planner.prefs.trim is False


def test_normalize_strips_punctuation() -> None:
    assert normalize("Veg. Biryani!") == "veg biryani"
    assert normalize("Baby-Corn 65") == "baby corn 65"


def test_cheapest_match_wins_when_duplicated(planner: Planner) -> None:
    menu = [
        item("Paneer Paratha", "120"),
        item("Tea", "30", item_id="a"),
        item("Tea", "20", item_id="b"),
    ]
    plan = planner.plan("breakfast", menu, spend_limit=BIG)
    tea = [line.item for line in plan.basket.lines if line.item.name == "Tea"][0]
    assert tea.price == Decimal("20")
