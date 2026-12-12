from __future__ import annotations

from datetime import date

from app.models import MenuItem
from app.orders import build_order_payload
from app.planner import Basket, BasketLine


def item(name: str, price: str, item_id: str = "101", sku: str = "9", tb: str = "3") -> MenuItem:
    return MenuItem.from_api(
        {
            "meitid": item_id,
            "meitdes": name,
            "dispname": f"{name} description",
            "retrt": price,
            "skuid": sku,
            "tb": tb,
            "StockQty": 5,
            "odtdes": "Main Stall",
            "type": "P",
        }
    )


def basket() -> Basket:
    return Basket(
        meal="lunch",
        lines=(
            BasketLine("main", item("Paneer Biryani", "180.00")),
            BasketLine("drink", item("Lassi", "40.50", item_id="202", sku="10")),
        ),
    )


def test_payload_matches_the_web_app_shape() -> None:
    payload = build_order_payload(basket(), "ORD-1", date(2026, 12, 12), "41424")

    assert payload["OrderNumber"] == "ORD-1"
    assert payload["ItemTotal"] == "220.50"
    assert payload["OutLetId"] == "2"
    assert payload["TableNo"] == "1"
    assert payload["MobileNo"] == "41424"
    assert payload["RefNo"] == ""

    first = payload["items"][0]
    assert first["productId"] == "9_101_3"
    assert first["ides"] == "Paneer Biryani"
    assert first["rt"] == 180.0
    assert first["amt"] == 180.0
    assert first["odt"] == "12-Dec-2026"
    assert first["odtdes"] == "SATURDAY"
    assert first["skid"] == "9"
    assert first["tb"] == "3"
    assert first["pid"] == "101"
    assert first["flag"] == 1
    assert first["optcls"] == ""
    assert first["cal"] == ""
    assert first["tp"] == "P"


def test_payload_uses_each_line_price_and_quantity() -> None:
    line = BasketLine("side", item("Aloo 65", "70.00"), quantity=2)
    payload = build_order_payload(
        Basket(meal="lunch", lines=(line,)), "ORD-2", date(2026, 12, 14), "41424"
    )
    entry = payload["items"][0]
    assert entry["quantity"] == 2
    assert entry["amt"] == 140.0
    assert payload["ItemTotal"] == "140.00"
    assert entry["odtdes"] == "MONDAY"
