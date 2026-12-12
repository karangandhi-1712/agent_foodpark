from __future__ import annotations

import base64
import calendar
import logging
import threading
import time as time_module
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol

from .client import FoodParkClient, FoodParkError
from .config import Settings
from .models import Credentials, MenuItem
from .orders import build_order_payload
from .planner import Basket, Planner
from .schedule import (
    GRACE_SECONDS,
    IDLE_INTERVAL_SECONDS,
    POLL_INTERVAL_SECONDS,
    DayKind,
    Overrides,
    kind_for,
    window_deadline,
    window_for_meal,
)
from .state import State

log = logging.getLogger(__name__)


class Decision(StrEnum):
    APPROVE = "approve"
    SKIP = "skip"
    REMOVE = "remove"
    TIMEOUT = "timeout"


@dataclass(frozen=True, slots=True)
class Approval:
    decision: Decision
    slot: str = ""


class Approver(Protocol):
    def ask(
        self,
        *,
        meal: str,
        basket: Basket,
        balance: Decimal,
        spend_limit: Decimal,
        deadline: datetime,
    ) -> Approval: ...


class Notifier(Protocol):
    def send(self, text: str) -> None: ...

    def receipt(
        self,
        *,
        meal: str,
        order_no: str,
        amount: Decimal,
        balance_after: Decimal,
        items: list[str],
        qr_base64: str | None,
    ) -> None: ...

    def holiday_prompt(self, day: date) -> None: ...


class AutoApprover:
    """AUTO mode: pay immediately, no question."""

    def ask(self, **_: Any) -> Approval:
        return Approval(Decision.APPROVE)


class ModeApprover:
    """Reads the live mode from state so /auto and /pilot take effect at once."""

    def __init__(
        self,
        *,
        state: State,
        auto: Approver,
        pilot: Approver,
        default_mode: str = "PILOT",
    ) -> None:
        self.state = state
        self.auto = auto
        self.pilot = pilot
        self.default_mode = default_mode

    def ask(self, **kwargs: Any) -> Approval:
        mode = self.state.get_kv("mode") or self.default_mode
        approver = self.auto if mode.upper() == "AUTO" else self.pilot
        return approver.ask(**kwargs)


class ConsoleNotifier:
    def send(self, text: str) -> None:
        print(f"[notify] {text}")

    def receipt(self, **kwargs: Any) -> None:
        print(f"[receipt] {kwargs['meal']} {kwargs['order_no']} ₹{kwargs['amount']}")

    def holiday_prompt(self, day: date) -> None:
        print(f"[notify] no breakfast by 07:15 on {day}; using holiday timings")


class ConsoleApprover:
    def ask(
        self,
        *,
        meal: str,
        basket: Basket,
        balance: Decimal,
        spend_limit: Decimal,
        deadline: datetime,
    ) -> Approval:
        print(f"\n[{meal}] basket ready, balance ₹{balance:.2f}, limit ₹{spend_limit:.2f}")
        for line in basket.lines:
            print(f"  {line.quantity}x {line.item.name} ₹{line.amount:.2f}")
        print(f"  total ₹{basket.total:.2f}")
        try:
            answer = input("approve / skip / remove <slot>? ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return Approval(Decision.SKIP)
        if answer.startswith("approve"):
            return Approval(Decision.APPROVE)
        if answer.startswith("remove"):
            parts = answer.split(maxsplit=1)
            return Approval(Decision.REMOVE, parts[1] if len(parts) > 1 else "")
        return Approval(Decision.SKIP)


def daily_cap(balance: Decimal, day: date) -> Decimal:
    days_left = calendar.monthrange(day.year, day.month)[1] - day.day + 1
    if days_left <= 0:
        return Decimal("0")
    return balance / days_left


class Engine:
    def __init__(
        self,
        *,
        client: FoodParkClient,
        planner: Planner,
        state: State,
        settings: Settings,
        overrides: Overrides,
        notifier: Notifier,
        approver: Approver,
        creds: Credentials | None = None,
        sleep=time_module.sleep,
        clock=None,
    ) -> None:
        self.client = client
        self.planner = planner
        self.state = state
        self.settings = settings
        self.overrides = overrides
        self.notifier = notifier
        self.approver = approver
        self.creds = creds
        self._sleep = sleep
        self._clock = clock or (lambda: datetime.now(settings.tz))
        self._workers: dict[tuple[str, str], threading.Thread] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._last_idle = 0.0
        self._last_holiday_check: date | None = None

    # ------------------------------------------------------------------ public

    def stop(self) -> None:
        self._stop.set()

    def run_forever(self) -> None:
        creds = self.creds or self.client.login(self.settings.reg_no, self.settings.pin)
        self.creds = creds
        self._log_balance("startup")
        self._announce_startup()
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as exc:  # keep the loop alive
                log.exception("tick failed")
                self.notifier.send(f"agent error: {exc}")
            self._stop.wait(5)

    def _announce_startup(self) -> None:
        day = self._clock().date().isoformat()
        if self.state.get_kv(f"started:{day}"):
            return
        self.state.set_kv(f"started:{day}", "1")
        try:
            balance, _ = self.client.get_balance(self.settings.reg_no)
        except FoodParkError:
            balance = None
        mode = self.state.get_kv("mode") or self.settings.mode
        kind = self.kind(self._clock().date()).value
        text = (
            f"<b>FoodPark agent started</b>\n"
            f"Mode <b>{mode}</b>, day type <b>{kind}</b>\n"
            + (f"Balance ₹{balance:,.2f}" if balance is not None else "Balance unavailable")
        )
        self.notifier.send(text)

    def tick(self) -> None:
        now = self._clock()
        day = now.date()
        self._heartbeat()
        if self.state.get_kv(f"paused:{day.isoformat()}") == "1":
            return
        kind = self.kind(day)

        if self.overrides.is_paused(day):
            return

        self._maybe_holiday_switch(now, kind)

        for window in self._windows(kind):
            if not window.poll_open(now):
                continue
            if self.state.is_paid(day, window.meal):
                continue
            if self.overrides.is_skipped(day, window.meal):
                continue
            if self._worker_running(day, window.meal):
                continue
            self._spawn_worker(day, window.meal)

        if now.timestamp() - self._last_idle >= IDLE_INTERVAL_SECONDS:
            self._last_idle = now.timestamp()
            if not any(w.poll_open(now) for w in self._windows(kind)):
                self._log_balance("idle")

    # ------------------------------------------------------------------- state

    def kind(self, day: date) -> DayKind:
        iso = day.isoformat()
        if self.state.get_kv(f"normal:{iso}") == "1":
            return DayKind.WEEKDAY
        if self.state.get_kv(f"holiday:{iso}") == "1":
            return DayKind.HOLIDAY
        forced = self.state.get_kv(f"forced:{iso}")
        return kind_for(day, self.overrides, forced)

    def order_now(self, meal: str) -> str:
        """Manual /order: skip the window, ask approval, then execute."""
        from datetime import timedelta

        now = self._clock()
        day = now.date()
        kind = self.kind(day)
        internal_id = self.creds.internal_id if self.creds else ""
        menu = self.client.get_menu(window_for_meal(kind, meal).session, internal_id, day)
        return self._prepare(day, meal, menu, deadline=now + timedelta(minutes=10))

    def _windows(self, kind: DayKind):
        from .schedule import windows_for

        return windows_for(kind)

    def _worker_running(self, day: date, meal: str) -> bool:
        with self._lock:
            thread = self._workers.get((day.isoformat(), meal))
            return bool(thread and thread.is_alive())

    def _spawn_worker(self, day: date, meal: str) -> None:
        thread = threading.Thread(
            target=self._worker, args=(day, meal), name=f"{day}-{meal}", daemon=True
        )
        with self._lock:
            self._workers[(day.isoformat(), meal)] = thread
        thread.start()

    def _maybe_holiday_switch(self, now: datetime, kind: DayKind) -> None:
        if kind is not DayKind.WEEKDAY:
            return
        if now.time() < self._holiday_check_time():
            return
        day = now.date()
        if self._last_holiday_check == day:
            return
        if self.state.is_paid(day, "breakfast"):
            self._last_holiday_check = day
            return
        seen = self.state.get_kv(f"seen_main:{day.isoformat()}:breakfast")
        self._last_holiday_check = day
        if seen:
            return
        if self.state.get_kv(f"forced:{day.isoformat()}"):
            return
        self.state.set_kv(f"forced:{day.isoformat()}", "holiday")
        self.state.log_event(day, "breakfast", "holiday_switch", "no trigger by 07:15")
        self.notifier.holiday_prompt(day)

    @staticmethod
    def _holiday_check_time():
        from .schedule import HOLIDAY_CHECK

        return HOLIDAY_CHECK

    # ------------------------------------------------------------------ worker

    def _worker(self, day: date, meal: str) -> None:
        try:
            self._poll_loop(day, meal)
        except Exception as exc:
            log.exception("meal worker crashed")
            self.state.log_event(day, meal, "error", str(exc))
            self.notifier.send(f"{meal}: worker crashed: {exc}")

    def _poll_loop(self, day: date, meal: str) -> None:
        kind = self.kind(day)
        menu: list[MenuItem] = []
        grace_until: datetime | None = None
        next_poll = 0.0
        interval = POLL_INTERVAL_SECONDS
        backoff = 2.0
        internal_id = self.creds.internal_id if self.creds else ""

        while not self._stop.is_set():
            now = self._clock()
            if now.date() != day:
                return
            kind = self.kind(day)
            deadline = window_deadline(now, kind, meal)
            if now > deadline:
                break
            if not window_for_meal(kind, meal).poll_open(now):
                self._sleep(5)
                continue

            if now.timestamp() < next_poll:
                self._sleep(min(0.25, max(0.0, next_poll - now.timestamp())))
                continue

            try:
                menu = self.client.get_menu(
                    window_for_meal(kind, meal).session, internal_id, day
                )
                interval = POLL_INTERVAL_SECONDS
                backoff = 2.0
            except FoodParkError as exc:
                log.warning("menu poll failed: %s", exc)
                interval = backoff
                backoff = min(backoff * 2, 30.0)
                menu = []

            main = self.planner.pick_main(meal, menu)
            if main is not None:
                self.state.set_kv(f"seen_main:{day.isoformat()}:{meal}", "1")
                if grace_until is None:
                    grace_until = now + _seconds(GRACE_SECONDS)
                    self.state.log_event(day, meal, "grace_start", main.name)

            if grace_until is not None and now >= grace_until:
                if main is None:
                    grace_until = None
                else:
                    outcome = self._prepare(day, meal, menu)
                    if outcome == "done":
                        return
                    if outcome == "over_budget":
                        self.state.record_status(day, meal, "skipped", "over daily cap")
                        self.notifier.send(f"{meal}: basket over the daily cap, skipping.")
                        return
                    grace_until = None

            next_poll = self._clock().timestamp() + interval

        if not self.state.is_paid(day, meal):
            self.state.record_status(day, meal, "skipped", "window closed with no order")
            self.notifier.send(f"{meal}: nothing ordered, window closed.")

    @staticmethod
    def _wait_until_deadline(deadline: datetime, clock) -> bool:
        return clock() < deadline

    # ----------------------------------------------------------------- planner

    def _prepare(
        self, day: date, meal: str, menu: list[MenuItem], deadline: datetime | None = None
    ) -> str:
        balance, _ = self.client.get_balance(self.settings.reg_no)
        if self.planner.prefs.daily_cap:
            cap = daily_cap(balance, day)
            spent = self.state.daily_spend(day)
            remaining = max(cap - spent, Decimal("0"))
            limit = min(remaining, balance)
        else:
            limit = balance
        if limit <= 0:
            self.state.record_status(day, meal, "skipped", "no balance")
            self.notifier.send(f"{meal}: no balance available, skipping.")
            return "done"

        plan = self.planner.plan(meal, menu, spend_limit=limit)
        if not plan.ok or plan.basket is None:
            self.state.log_event(day, meal, "no_plan", plan.reason)
            return plan.reason

        basket = plan.basket
        if deadline is None:
            deadline = window_deadline(self._clock(), self.kind(day), meal)

        while True:
            approval = self.approver.ask(
                meal=meal,
                basket=basket,
                balance=balance,
                spend_limit=limit,
                deadline=deadline,
            )
            if approval.decision is Decision.APPROVE:
                break
            if approval.decision is Decision.REMOVE:
                basket = self._remove_slot(basket, approval.slot, day, limit)
                if basket is None:
                    self.state.record_status(day, meal, "skipped", "all items removed")
                    self.notifier.send(f"{meal}: basket emptied, skipping.")
                    return "done"
                continue
            self.state.record_status(day, meal, "skipped", str(approval.decision))
            self.notifier.send(f"{meal}: skipped ({approval.decision}).")
            return "done"

        return self._execute(day, meal, basket, balance)

    def _remove_slot(
        self, basket: Basket, slot: str, day: date, limit: Decimal
    ) -> Basket | None:
        keep = [line for line in basket.lines if line.slot != slot.casefold()]
        if not keep or not any(line.slot == "main" for line in keep):
            return None
        if sum((line.amount for line in keep), Decimal("0")) > limit:
            return None
        return Basket(meal=basket.meal, lines=tuple(keep), used_fallback=basket.used_fallback)

    # ----------------------------------------------------------------- execute

    def _execute(self, day: date, meal: str, basket: Basket, balance: Decimal) -> str:
        # Re-verify stock right before inserting: nothing is reserved server-side.
        fresh = self.client.get_menu(
            window_for_meal(self.kind(day), meal).session,
            self.creds.internal_id if self.creds else "",
            day,
        )
        if not self._still_available(basket, fresh):
            self.notifier.send(f"{meal}: stock changed before payment, re-checking.")
            return "replan"

        try:
            order_no = self.client.new_order_number(self.creds.internal_id if self.creds else "")
        except FoodParkError as exc:
            self.state.record_status(day, meal, "failed", f"order id: {exc}")
            self.notifier.send(f"{meal}: could not allocate an order number: {exc}")
            return "done"

        payload = build_order_payload(
            basket, order_no, day, self.creds.internal_id if self.creds else ""
        )
        inserted = False
        for attempt, delay in enumerate((0.25, 1.0, 2.0, 2.0), start=1):
            self._sleep(delay)
            try:
                result = self.client.insert_order(payload)
            except FoodParkError as exc:
                log.warning("insert attempt %s failed: %s", attempt, exc)
                continue
            if result not in (0, "0", None):
                inserted = True
                break

        if not inserted:
            self.state.record_status(day, meal, "failed", "insert failed 4x")
            self.notifier.send(f"{meal}: insert failed after 4 attempts, not charged.")
            return "done"

        payment = ""
        for attempt in range(2):
            try:
                payment = self.client.pay_order(
                    internal_id=self.creds.internal_id if self.creds else "",
                    order_number=order_no,
                    amount=basket.total,
                    pin=self.settings.pin,
                    reg_no=self.settings.reg_no,
                )
            except FoodParkError as exc:
                payment = f"error: {exc}"
            if payment.startswith("1|"):
                break
            if attempt == 0:
                self._sleep(2)

        if not payment.startswith("1|"):
            self.state.record_status(day, meal, "unpaid", f"{order_no}: {payment}")
            self.notifier.send(
                f"{meal}: inserted {order_no} but payment failed ({payment}). Act manually."
            )
            return "done"

        qr = None
        try:
            qr = self.client.order_qr(order_no)
            if not isinstance(qr, str):
                qr = None
        except FoodParkError:
            qr = None

        balance_after, _ = self.client.get_balance(self.settings.reg_no)
        items = [f"{line.quantity}x {line.item.name}" for line in basket.lines]
        self.state.record_paid(
            day,
            meal,
            order_no=order_no,
            amount=basket.total,
            items=[
                {
                    "slot": line.slot,
                    "name": line.item.name,
                    "qty": line.quantity,
                    "price": str(line.item.price),
                    "item_id": line.item.item_id,
                }
                for line in basket.lines
            ],
            used_fallback=basket.used_fallback,
        )
        self.notifier.receipt(
            meal=meal,
            order_no=order_no,
            amount=basket.total,
            balance_after=balance_after,
            items=items,
            qr_base64=qr,
        )
        return "done"

    @staticmethod
    def _still_available(basket: Basket, menu: list[MenuItem]) -> bool:
        by_id = {item.item_id: item for item in menu if item.available}
        for line in basket.lines:
            current = by_id.get(line.item.item_id)
            if current is None:
                return False
            if current.price != line.item.price:
                return False
        return True

    # ------------------------------------------------------------------- misc

    def _log_balance(self, reason: str) -> None:
        try:
            balance, _ = self.client.get_balance(self.settings.reg_no)
            log.info("balance %s (%s)", balance, reason)
            self.state.set_kv(f"balance:{self._clock().date().isoformat()}", str(balance))
        except FoodParkError as exc:
            log.warning("balance check failed: %s", exc)

    def _heartbeat(self) -> None:
        try:
            path = self.state.path.parent / "heartbeat"
            path.write_text(str(int(time_module.time())), encoding="utf-8")
        except OSError as exc:
            log.warning("heartbeat write failed: %s", exc)


def _seconds(value: float):
    from datetime import timedelta

    return timedelta(seconds=value)


def qr_bytes(qr_base64: str) -> bytes:
    return base64.b64decode(qr_base64)
