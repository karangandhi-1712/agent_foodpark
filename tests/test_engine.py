from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.engine import Engine, daily_cap
from app.models import MenuItem
from app.planner import Basket, BasketLine


def test_daily_cap_divides_by_days_left() -> None:
    assert daily_cap(Decimal("2005"), date(2026, 12, 13)) == Decimal("2005") / 19
    assert daily_cap(Decimal("100"), date(2026, 12, 31)) == Decimal("100")


def item(name: str, price: str, stock: int = 5, item_id: str = "1") -> MenuItem:
    return MenuItem.from_api(
        {
            "meitid": item_id,
            "meitdes": name,
            "retrt": price,
            "StockQty": stock,
        }
    )


def basket() -> Basket:
    return Basket(
        meal="breakfast",
        lines=(
            BasketLine("main", item("Paneer Paratha", "120", item_id="10")),
            BasketLine("drink", item("Tea", "20", item_id="11")),
        ),
    )


def test_stock_recheck_accepts_unchanged_basket() -> None:
    menu = [item("Paneer Paratha", "120", item_id="10"), item("Tea", "20", item_id="11")]
    assert Engine._still_available(basket(), menu) is True


def test_stock_recheck_rejects_sold_out_item() -> None:
    menu = [
        item("Paneer Paratha", "120", stock=0, item_id="10"),
        item("Tea", "20", item_id="11"),
    ]
    assert Engine._still_available(basket(), menu) is False


def test_stock_recheck_rejects_price_change() -> None:
    menu = [
        item("Paneer Paratha", "125", item_id="10"),
        item("Tea", "20", item_id="11"),
    ]
    assert Engine._still_available(basket(), menu) is False
