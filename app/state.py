from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    day TEXT NOT NULL,
    meal TEXT NOT NULL,
    status TEXT NOT NULL,
    order_no TEXT,
    amount TEXT,
    items_json TEXT,
    used_fallback INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (day, meal)
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    meal TEXT,
    kind TEXT NOT NULL,
    message TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    day TEXT NOT NULL,
    meal TEXT NOT NULL,
    basket_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (day, meal)
);
"""


class State:
    """Restart-safe ordering state. One row per day and meal."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------ orders

    def is_paid(self, day: date, meal: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT status FROM orders WHERE day = ? AND meal = ?",
                (day.isoformat(), meal.casefold()),
            ).fetchone()
        return bool(row and row["status"] == "paid")

    def status_of(self, day: date, meal: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT status FROM orders WHERE day = ? AND meal = ?",
                (day.isoformat(), meal.casefold()),
            ).fetchone()
        return str(row["status"]) if row else None

    def record_paid(
        self,
        day: date,
        meal: str,
        *,
        order_no: str,
        amount: Decimal,
        items: list[dict[str, Any]],
        used_fallback: bool = False,
    ) -> None:
        self._upsert(
            day,
            meal,
            status="paid",
            order_no=order_no,
            amount=amount,
            items=items,
            used_fallback=used_fallback,
        )
        self.log_event(day, meal, "paid", f"{order_no} ₹{amount:.2f}")

    def record_status(self, day: date, meal: str, status: str, note: str = "") -> None:
        self._upsert(day, meal, status=status, note=note)
        self.log_event(day, meal, status, note)

    def _upsert(
        self,
        day: date,
        meal: str,
        *,
        status: str,
        order_no: str | None = None,
        amount: Decimal | None = None,
        items: list[dict[str, Any]] | None = None,
        used_fallback: bool = False,
        note: str = "",
    ) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO orders
                    (day, meal, status, order_no, amount, items_json, used_fallback,
                     note, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(day, meal) DO UPDATE SET
                    status = excluded.status,
                    order_no = COALESCE(excluded.order_no, orders.order_no),
                    amount = COALESCE(excluded.amount, orders.amount),
                    items_json = COALESCE(excluded.items_json, orders.items_json),
                    used_fallback = excluded.used_fallback,
                    note = excluded.note,
                    updated_at = excluded.updated_at
                """,
                (
                    day.isoformat(),
                    meal.casefold(),
                    status,
                    order_no,
                    str(amount) if amount is not None else None,
                    json.dumps(items) if items is not None else None,
                    int(used_fallback),
                    note,
                    now,
                    now,
                ),
            )

    def daily_spend(self, day: date) -> Decimal:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT amount FROM orders WHERE day = ? AND status = 'paid'",
                (day.isoformat(),),
            ).fetchall()
        return sum((Decimal(row["amount"]) for row in rows if row["amount"]), Decimal("0"))

    def day_orders(self, day: date) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM orders WHERE day = ? ORDER BY meal", (day.isoformat(),)
            ).fetchall()
        return [dict(row) for row in rows]

    # -------------------------------------------------------------------- misc

    def get_kv(self, key: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else None

    def set_kv(self, key: str, value: str) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kv (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, value, now),
            )

    def log_event(self, day: date, meal: str | None, kind: str, message: str = "") -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO events (day, meal, kind, message, created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    day.isoformat(),
                    meal.casefold() if meal else None,
                    kind,
                    message,
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )

    def recent_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    # --------------------------------------------------------------- approvals

    def set_approval(self, day: date, meal: str, basket_json: str, status: str) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO approvals (day, meal, basket_json, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(day, meal) DO UPDATE SET
                    basket_json = excluded.basket_json,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (day.isoformat(), meal.casefold(), basket_json, status, now, now),
            )

    def approval_status(self, day: date, meal: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT status FROM approvals WHERE day = ? AND meal = ?",
                (day.isoformat(), meal.casefold()),
            ).fetchone()
        return str(row["status"]) if row else None

    def set_approval_status(self, day: date, meal: str, status: str) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                "UPDATE approvals SET status = ?, updated_at = ? WHERE day = ? AND meal = ?",
                (status, now, day.isoformat(), meal.casefold()),
            )
