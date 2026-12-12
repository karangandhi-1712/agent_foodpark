from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

WEEKDAYS = (
    "MONDAY",
    "TUESDAY",
    "WEDNESDAY",
    "THURSDAY",
    "FRIDAY",
    "SATURDAY",
    "SUNDAY",
)

# The web app treats a missing StockQty as unlimited. It renders "Out of Stock"
# only when stockQty <= 0 and "N left" when 0 < stockQty < 999.
UNLIMITED_STOCK = 999


def api_date(value: date) -> str:
    """Proodle date format, e.g. 12-Dec-2026."""
    return f"{value.day:02d}-{MONTHS[value.month - 1]}-{value.year}"


def api_weekday(value: date) -> str:
    return WEEKDAYS[value.weekday()]


def money(value: Any) -> Decimal:
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError) as exc:
        raise ValueError(f"not a money value: {value!r}") from exc


def money_str(value: Decimal) -> str:
    return f"{value:.2f}"


@dataclass(frozen=True, slots=True)
class Credentials:
    reg_no: str
    pin: str
    internal_id: str
    name: str
    log_id: str


@dataclass(frozen=True, slots=True)
class MenuItem:
    item_id: str
    name: str
    description: str
    price: Decimal
    sku_id: str
    table: str
    stall: str
    item_type: str
    stock: int
    raw: dict[str, Any]

    @property
    def available(self) -> bool:
        return self.stock > 0

    @property
    def stock_label(self) -> str:
        if self.stock <= 0:
            return "out of stock"
        if self.stock >= UNLIMITED_STOCK:
            return "unlimited"
        return f"{self.stock} left"

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> MenuItem:
        stock_raw = payload.get("StockQty")
        stock = UNLIMITED_STOCK if stock_raw is None else int(float(stock_raw))
        return cls(
            item_id=str(payload.get("meitid") or payload.get("pid") or ""),
            name=str(
                payload.get("meitdes") or payload.get("ides") or payload.get("dispname") or ""
            ),
            description=str(payload.get("dispname") or ""),
            price=money(payload.get("retrt") or payload.get("rt") or 0),
            sku_id=str(payload.get("skuid") or ""),
            table=str(payload.get("tb") or ""),
            stall=str(payload.get("odtdes") or ""),
            item_type=str(payload.get("type") or "P"),
            stock=stock,
            raw=payload,
        )
