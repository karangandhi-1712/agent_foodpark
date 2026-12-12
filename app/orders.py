from __future__ import annotations

from datetime import date
from typing import Any

from .models import api_date, api_weekday, money_str
from .planner import Basket

OUTLET_ID = "2"
TABLE_NO = "1"


def build_order_payload(
    basket: Basket, order_number: str, day: date, internal_id: str
) -> dict[str, Any]:
    """Exact shape the app sends to /api/GetOutletListInsert."""
    dt = api_date(day)
    weekday = api_weekday(day)
    items: list[dict[str, Any]] = []
    for line in basket.lines:
        product = line.item
        amount = product.price * line.quantity
        items.append(
            {
                "productId": f"{product.sku_id}_{product.item_id}_{product.table}",
                "quantity": line.quantity,
                "ides": product.name,
                "rt": float(product.price),
                "amt": float(amount),
                "tp": product.item_type or "P",
                "odt": dt,
                "odtdes": weekday,
                "tb": product.table,
                "pid": product.item_id,
                "dtstr": dt,
                "ldes": product.description,
                "cal": "",
                "sname": product.stall,
                "skid": product.sku_id,
                "flag": 1,
                "optcls": "",
            }
        )

    return {
        "items": items,
        "OrderNumber": str(order_number),
        "TableNo": TABLE_NO,
        "ItemTotal": money_str(basket.total),
        "OutLetId": OUTLET_ID,
        "MobileNo": str(internal_id),
        "RefNo": "",
    }
