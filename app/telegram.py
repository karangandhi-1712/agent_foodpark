from __future__ import annotations

import base64
import html
import json
import logging
import threading
import time as time_module
from collections.abc import Callable
from dataclasses import asdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx

from .engine import Approval, Decision
from .planner import Basket
from .state import State

log = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"


class TelegramError(RuntimeError):
    pass


class TelegramClient:
    """Minimal sync Telegram Bot API client; no asyncio, no extra deps."""

    def __init__(self, token: str, *, timeout: float = 40.0) -> None:
        self.token = token
        self._http = httpx.Client(base_url=f"{TELEGRAM_API}/bot{token}", timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def _call(self, method: str, payload: dict[str, Any] | None = None, files=None) -> Any:
        for attempt in range(2):
            try:
                if files:
                    response = self._http.post(method, data=payload, files=files)
                else:
                    response = self._http.post(method, json=payload or {})
            except httpx.HTTPError as exc:
                raise TelegramError(f"telegram transport error: {exc}") from exc

            try:
                data = response.json()
            except ValueError as exc:
                raise TelegramError(f"telegram returned non-json: {response.text[:200]}") from exc

            if data.get("ok"):
                return data.get("result")

            retry_after = (data.get("parameters") or {}).get("retry_after")
            if response.status_code == 429 and retry_after and attempt == 0:
                time_module.sleep(min(float(retry_after), 30.0))
                continue
            raise TelegramError(str(data.get("description") or data))

        raise TelegramError("telegram call failed")

    # ---------------------------------------------------------------- messages

    def send_message(
        self,
        chat_id: str,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        disable_notification: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "disable_notification": disable_notification,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return self._call("sendMessage", payload)

    def edit_message(
        self,
        chat_id: str,
        message_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> Any:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return self._call("editMessageText", payload)

    def edit_markup(self, chat_id: str, message_id: int, reply_markup: dict[str, Any]) -> Any:
        return self._call(
            "editMessageReplyMarkup",
            {"chat_id": chat_id, "message_id": message_id, "reply_markup": reply_markup},
        )

    def send_photo(self, chat_id: str, photo: bytes, caption: str) -> dict[str, Any]:
        return self._call(
            "sendPhoto",
            {"chat_id": chat_id, "caption": caption, "parse_mode": "HTML"},
            files={"photo": ("qr.png", photo, "image/png")},
        )

    def pin(self, chat_id: str, message_id: int) -> Any:
        return self._call(
            "pinChatMessage",
            {"chat_id": chat_id, "message_id": message_id, "disable_notification": True},
        )

    def answer_callback(self, callback_id: str, text: str = "") -> Any:
        return self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})

    def get_updates(self, offset: int, timeout: int = 25) -> list[dict[str, Any]]:
        result = self._call(
            "getUpdates",
            {
                "offset": offset,
                "timeout": timeout,
                "allowed_updates": ["message", "callback_query"],
            },
        )
        return result or []

    def get_me(self) -> dict[str, Any]:
        return self._call("getMe")


def _buttons(rows: list[list[tuple[str, str]]]) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [{"text": label, "callback_data": data} for label, data in row] for row in rows
        ]
    }


def _money(value: Decimal) -> str:
    return f"₹{value:,.2f}"


class TelegramNotifier:
    def __init__(self, client: TelegramClient, chat_id: str) -> None:
        self.client = client
        self.chat_id = chat_id

    def send(self, text: str) -> None:
        try:
            self.client.send_message(self.chat_id, text)
        except TelegramError as exc:
            log.warning("telegram send failed: %s", exc)

    def receipt(
        self,
        *,
        meal: str,
        order_no: str,
        amount: Decimal,
        balance_after: Decimal,
        items: list[str],
        qr_base64: str | None,
    ) -> None:
        body = "\n".join(items)
        caption = (
            f"<b>{html.escape(meal.title())} ordered</b>\n"
            f"{html.escape(body)}\n"
            f"<b>Paid {_money(amount)}</b>\n"
            f"Order <code>{html.escape(order_no)}</code>\n"
            f"Balance {_money(balance_after)}"
        )
        if qr_base64:
            try:
                self.client.send_photo(self.chat_id, base64.b64decode(qr_base64), caption)
                return
            except (TelegramError, ValueError) as exc:
                log.warning("qr photo failed: %s", exc)
        self.client.send_message(self.chat_id, caption)

    def holiday_prompt(self, day: date) -> None:
        markup = _buttons(
            [
                [("It's a holiday", f"hd|{day.isoformat()}|holiday")],
                [("Normal day", f"hd|{day.isoformat()}|normal")],
            ]
        )
        self.client.send_message(
            self.chat_id,
            f"No breakfast trigger by 07:15 on {day.isoformat()}.\n"
            "Using <b>holiday timings</b> (breakfast 07:30-09:30, lunch 12:30-14:30).\n"
            "Tap Normal day to revert.",
            reply_markup=markup,
        )


class TelegramApprover:
    """Pilot mode approver: message with buttons, remind until the window closes."""

    def __init__(
        self,
        client: TelegramClient,
        chat_id: str,
        state: State,
        *,
        tz,
        sleep: Callable[[float], None] = time_module.sleep,
        clock: Callable[[], datetime] | None = None,
        reminder_seconds: float = 60.0,
    ) -> None:
        self.client = client
        self.chat_id = chat_id
        self.state = state
        self.tz = tz
        self._sleep = sleep
        self._clock = clock or (lambda: datetime.now(tz))
        self.reminder_seconds = reminder_seconds

    def ask(
        self,
        *,
        meal: str,
        basket: Basket,
        balance: Decimal,
        spend_limit: Decimal,
        deadline: datetime,
    ) -> Approval:
        day = deadline.date()
        iso = day.isoformat()
        basket_json = json.dumps(
            {
                "meal": meal,
                "items": [
                    {"slot": line.slot, "name": line.item.name, "price": str(line.item.price)}
                    for line in basket.lines
                ],
                "total": str(basket.total),
            }
        )
        self.state.set_approval(day, meal, basket_json, "pending")

        text = self._message(meal, basket, balance, spend_limit, deadline)
        rows: list[list[tuple[str, str]]] = [
            [
                ("Approve", f"ap|{iso}|{meal}|ok"),
                ("Skip", f"ap|{iso}|{meal}|no"),
            ]
        ]
        for line in basket.lines:
            label = f"Remove {line.item.name}"
            rows.append([(label[:60], f"rm|{iso}|{meal}|{line.slot}")])

        message = self.client.send_message(self.chat_id, text, reply_markup=_buttons(rows))
        try:
            self.client.pin(self.chat_id, message["message_id"])
        except TelegramError:
            pass

        next_reminder = self._clock() + timedelta(seconds=self.reminder_seconds)
        while self._clock() < deadline:
            status = self.state.approval_status(day, meal)
            if status == "approved":
                self._edit(message, text + "\n\n<b>Approved.</b>", None)
                return Approval(Decision.APPROVE)
            if status == "skip":
                self._edit(message, text + "\n\n<b>Skipped.</b>", None)
                return Approval(Decision.SKIP)
            if status and status.startswith("remove:"):
                slot = status.split(":", 1)[1]
                self._edit(message, text + f"\n\nRemoved <b>{html.escape(slot)}</b>.", None)
                return Approval(Decision.REMOVE, slot)

            now = self._clock()
            if now >= next_reminder:
                try:
                    self.client.send_message(
                        self.chat_id,
                        f"⏰ Waiting for your approval on <b>{html.escape(meal)}</b> "
                        f"({_money(basket.total)}).",
                    )
                except TelegramError as exc:
                    log.warning("reminder failed: %s", exc)
                next_reminder = now + timedelta(seconds=self.reminder_seconds)

            self._sleep(1.0)

        self._edit(message, text + "\n\n<b>Window closed, skipped.</b>", None)
        return Approval(Decision.TIMEOUT)

    def _edit(self, message: dict[str, Any], text: str, markup) -> None:
        try:
            self.client.edit_message(
                self.chat_id, message["message_id"], text, reply_markup=markup
            )
        except TelegramError as exc:
            log.warning("approval edit failed: %s", exc)

    @staticmethod
    def _message(
        meal: str,
        basket: Basket,
        balance: Decimal,
        spend_limit: Decimal,
        deadline: datetime,
    ) -> str:
        lines = [
            f"{line.quantity}x {html.escape(line.item.name)} - {_money(line.amount)}"
            for line in basket.lines
        ]
        after = balance - basket.total
        return (
            f"<b>{html.escape(meal.title())} basket ready</b>\n"
            + "\n".join(lines)
            + f"\n<b>Total {_money(basket.total)}</b>\n"
            f"Balance {_money(balance)} -> {_money(after)}\n"
            f"Daily limit {_money(spend_limit)}\n"
            f"Window ends {deadline.strftime('%H:%M')} IST"
        )


class TelegramBot:
    """Long-poll command and button handler."""

    def __init__(
        self,
        *,
        client: TelegramClient,
        chat_id: str,
        state: State,
        engine=None,
        prefs=None,
        settings=None,
    ) -> None:
        self.client = client
        self.chat_id = str(chat_id)
        self.state = state
        self.engine = engine
        self.prefs = prefs
        self.settings = settings
        self._offset = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="telegram", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        log.info("telegram bot thread started")
        while not self._stop.is_set():
            try:
                updates = self.client.get_updates(self._offset, timeout=25)
            except TelegramError as exc:
                log.warning("getUpdates failed: %s", exc)
                self._sleep(3)
                continue
            if updates:
                log.info("received %d update(s)", len(updates))
            for update in updates:
                self._offset = max(self._offset, int(update["update_id"]) + 1)
                try:
                    self._handle(update)
                except Exception:
                    log.exception("telegram update failed")

    def _sleep(self, seconds: float) -> None:
        self._stop.wait(seconds)

    # ---------------------------------------------------------------- dispatch

    def _handle(self, update: dict[str, Any]) -> None:
        if "callback_query" in update:
            self._handle_callback(update["callback_query"])
            return
        message = update.get("message") or {}
        chat_id = str((message.get("chat") or {}).get("id") or "")
        text = str(message.get("text") or "").strip()
        if not text.startswith("/"):
            return
        if self.chat_id and chat_id != self.chat_id:
            self.client.send_message(chat_id, f"Not authorised. Your chat id is {chat_id}.")
            return
        self._command(chat_id, text)

    def _handle_callback(self, callback: dict[str, Any]) -> None:
        callback_id = str(callback.get("id") or "")
        message = callback.get("message") or {}
        chat_id = str((message.get("chat") or {}).get("id") or "")
        data = str(callback.get("data") or "")
        if self.chat_id and chat_id != self.chat_id:
            self.client.answer_callback(callback_id, "Not authorised")
            return

        parts = data.split("|")
        try:
            if parts[0] == "ap" and len(parts) == 4:
                _, day_iso, meal, answer = parts
                status = "approved" if answer == "ok" else "skip"
                self.state.set_approval_status(date.fromisoformat(day_iso), meal, status)
                self.client.answer_callback(
                    callback_id, "Approved" if status == "approved" else "Skipped"
                )
                return
            if parts[0] == "rm" and len(parts) == 4:
                _, day_iso, meal, slot = parts
                self.state.set_approval_status(
                    date.fromisoformat(day_iso), meal, f"remove:{slot}"
                )
                self.client.answer_callback(callback_id, f"Removing {slot}")
                return
            if parts[0] == "hd" and len(parts) == 3:
                _, day_iso, choice = parts
                key = "normal" if choice == "normal" else "holiday"
                self.state.set_kv(f"{key}:{day_iso}", "1")
                forced = "weekday" if choice == "normal" else "holiday"
                self.state.set_kv(f"forced:{day_iso}", forced)
                self.client.answer_callback(callback_id, f"Set {key}")
                self.client.send_message(
                    self.chat_id, f"{day_iso}: switched to <b>{key}</b> timings."
                )
                return
        except Exception as exc:
            log.exception("callback failed")
            self.client.answer_callback(callback_id, f"Error: {exc}")

    def _command(self, chat_id: str, text: str) -> None:
        command, _, argument = text.partition(" ")
        command = command.split("@", 1)[0].lower()
        argument = argument.strip()
        log.info("command %s from %s", command, chat_id)

        if command == "/start":
            self.client.send_message(
                chat_id,
                "FoodPark agent online. Send /status for today's state.",
            )
        elif command == "/status":
            self.client.send_message(chat_id, self._status_text())
        elif command == "/balance":
            self.client.send_message(chat_id, self._balance_text())
        elif command == "/menu":
            self.client.send_message(chat_id, self._menu_text(argument or "lunch"))
        elif command == "/order":
            self.client.send_message(chat_id, self._order_now(argument or "lunch"))
        elif command == "/pause":
            day = self._today().isoformat()
            self.state.set_kv(f"paused:{day}", "1")
            self.client.send_message(chat_id, f"Paused all orders for {day}.")
        elif command == "/resume":
            day = self._today().isoformat()
            self.state.set_kv(f"paused:{day}", "0")
            self.client.send_message(chat_id, f"Resumed orders for {day}.")
        elif command in {"/holiday", "/normal"}:
            day_iso = argument or self._today().isoformat()
            key = "holiday" if command == "/holiday" else "normal"
            self.state.set_kv(f"{key}:{day_iso}", "1")
            self.state.set_kv(
                f"forced:{day_iso}", "holiday" if key == "holiday" else "weekday"
            )
            self.client.send_message(chat_id, f"{day_iso} set to <b>{key}</b> timings.")
        elif command in {"/auto", "/pilot"}:
            mode = "AUTO" if command == "/auto" else "PILOT"
            self.state.set_kv("mode", mode)
            self.client.send_message(chat_id, f"Mode set to <b>{mode}</b>.")
        elif command == "/prefs":
            self.client.send_message(chat_id, self._prefs_text())
        elif command == "/logs":
            self.client.send_message(chat_id, self._logs_text())
        else:
            self.client.send_message(
                chat_id,
                "Commands: /status /balance /menu <meal> /order <meal> /pause /resume "
                "/holiday [date] /normal [date] /auto /pilot /prefs /logs",
            )

    # ---------------------------------------------------------------- handlers

    def _today(self) -> date:
        if self.settings:
            return datetime.now(self.settings.tz).date()
        return date.today()

    def _status_text(self) -> str:
        day = self._today()
        mode = self.state.get_kv("mode") or (self.settings.mode if self.settings else "PILOT")
        kind = self.engine.kind(day).value if self.engine else "unknown"
        lines = [f"<b>Status</b> {day.isoformat()} ({kind})", f"Mode <b>{mode}</b>"]
        lines.append(self._balance_text())
        orders = self.state.day_orders(day)
        if orders:
            lines.append("Orders today:")
            for order in orders:
                lines.append(
                    f"  {order['meal']}: {order['status']} "
                    f"{order.get('order_no') or ''} {order.get('amount') or ''}"
                )
        else:
            lines.append("No orders today.")
        return "\n".join(lines)

    def _balance_text(self) -> str:
        if not self.engine:
            return "balance unavailable"
        try:
            balance, _ = self.engine.client.get_balance(self.engine.settings.reg_no)
            return f"Balance {_money(balance)}"
        except Exception as exc:
            return f"Balance error: {exc}"

    def _menu_text(self, meal: str) -> str:
        if not self.engine:
            return "menu unavailable"
        try:
            day = self._today()
            kind = self.engine.kind(day)
            from .schedule import window_for_meal

            window = window_for_meal(kind, meal)
            items = self.engine.client.get_menu(
                window.session, self.engine.creds.internal_id, day
            )
            if not items:
                return f"{meal}: menu not published yet."
            lines = [f"<b>{meal.title()} menu</b>"]
            for item in sorted(items, key=lambda i: (not i.available, i.name.lower()))[:30]:
                mark = "✅" if item.available else "❌"
                lines.append(
                    f"{mark} {html.escape(item.name)} - {_money(item.price)} ({item.stock_label})"
                )
            return "\n".join(lines)
        except Exception as exc:
            return f"Menu error: {exc}"

    def _order_now(self, meal: str) -> str:
        if not self.engine:
            return "engine unavailable"
        if meal not in {"breakfast", "lunch", "snacks", "dinner"}:
            return "Meal must be breakfast, lunch, snacks or dinner."
        threading.Thread(
            target=self._order_thread, args=(meal,), name=f"manual-{meal}", daemon=True
        ).start()
        return f"Working on {meal}; approval will arrive if a basket fits."

    def _order_thread(self, meal: str) -> None:
        try:
            outcome = self.engine.order_now(meal)
            if outcome != "done":
                self.client.send_message(self.chat_id, f"{meal}: no order ({outcome}).")
        except Exception as exc:
            self.client.send_message(self.chat_id, f"{meal}: order failed: {exc}")

    def _prefs_text(self) -> str:
        if not self.prefs:
            return "prefs unavailable"
        lines = ["<b>Preferences</b>"]
        for name, meal in self.prefs.meals.items():
            lines.append(f"\n<b>{name.title()}</b>")
            for slot, pref in meal.slots.items():
                lines.append(f"  {slot}: " + " > ".join(html.escape(v) for v in pref.ranked))
            if meal.fallback:
                lines.append(
                    "  fallback: "
                    + " + ".join(html.escape(v) for v in meal.fallback.required)
                    + (" (+ optional)" if meal.fallback.optional else "")
                )
        return "\n".join(lines)

    def _logs_text(self) -> str:
        events = self.state.recent_events(15)
        if not events:
            return "No events yet."
        return "<b>Recent events</b>\n" + "\n".join(
            f"{event['created_at']} {event['meal'] or '-'} {event['kind']} "
            f"{html.escape(event['message'] or '')}"
            for event in events
        )


def basket_to_dict(basket: Basket) -> dict[str, Any]:
    return asdict(basket)
