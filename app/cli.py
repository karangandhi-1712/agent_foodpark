from __future__ import annotations

import argparse
import calendar
import json
import logging
import os
import sys
from datetime import date, datetime
from decimal import Decimal

from .client import FoodParkClient, FoodParkError
from .config import PROJECT_ROOT, load_settings
from .engine import AutoApprover, ConsoleApprover, ConsoleNotifier, Engine, ModeApprover
from .models import MenuItem
from .planner import Planner, basket_summary, load_preferences
from .schedule import load_overrides
from .state import State
from .telegram import (
    TelegramApprover,
    TelegramBot,
    TelegramClient,
    TelegramNotifier,
)


def _print_menu(items: list[MenuItem], session: int, day: date) -> None:
    print(f"Session {session} menu for {day.isoformat()} - {len(items)} item(s)")
    if not items:
        print("  (no rows returned; window closed or nothing offered yet)")
        return
    width = max((len(item.name) for item in items), default=10)
    for item in sorted(items, key=lambda i: (not i.available, i.name.lower())):
        state = "AVAILABLE" if item.available else "sold out"
        print(
            f"  {item.name[:width]:<{width}}  ₹{item.price:>7.2f}  "
            f"{state:<10} {item.stock_label:<12} "
            f"pid={item.item_id} sku={item.sku_id} tb={item.table}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="foodpark", description="FoodParkCC agent CLI")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("login", help="validate credentials and show the internal id")

    p_balance = sub.add_parser("balance", help="show the current credit balance")
    p_balance.add_argument("--json", action="store_true")

    p_menu = sub.add_parser("menu", help="dump a session menu with stock state")
    p_menu.add_argument(
        "--session", type=int, default=None, help="1 breakfast, 2 lunch, 3 snacks, 4 dinner"
    )
    p_menu.add_argument("--date", type=date.fromisoformat, default=None)
    p_menu.add_argument("--json", action="store_true")

    p_plan = sub.add_parser("plan", help="build a basket for a meal without ordering")
    p_plan.add_argument("meal", choices=["breakfast", "lunch", "snacks", "dinner"])
    p_plan.add_argument(
        "--limit",
        type=Decimal,
        default=None,
        help="override the daily cap (default: balance / days left this month)",
    )
    p_plan.add_argument("--date", type=date.fromisoformat, default=None)

    p_run = sub.add_parser("run", help="start the scheduler (foreground)")
    p_run.add_argument("--auto", action="store_true", help="skip approval, pay immediately")

    args = parser.parse_args(argv)
    level = "DEBUG" if args.verbose else os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    settings = load_settings()
    if not settings.has_telegram:
        print("warning: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set", file=sys.stderr)

    try:
        with FoodParkClient(settings.base_url) as client:
            creds = client.login(settings.reg_no, settings.pin)

            if args.command == "login":
                print(f"logged in as {creds.name} (internal id {creds.internal_id})")
                return 0

            if args.command == "balance":
                bal, name = client.get_balance(settings.reg_no)
                if args.json:
                    print(json.dumps({"balance": str(bal), "name": name}))
                else:
                    print(f"{name or creds.name}: ₹{bal:,.2f}")
                return 0

            if args.command == "menu":
                session = args.session or _session_for(datetime.now(settings.tz))
                day = args.date or datetime.now(settings.tz).date()
                items = client.get_menu(session, creds.internal_id, day)
                if args.json:
                    print(
                        json.dumps(
                            [
                                {
                                    "id": i.item_id,
                                    "name": i.name,
                                    "price": str(i.price),
                                    "stock": i.stock,
                                    "sku": i.sku_id,
                                    "tb": i.table,
                                    "stall": i.stall,
                                }
                                for i in items
                            ],
                            indent=2,
                        )
                    )
                else:
                    _print_menu(items, session, day)
                return 0

            if args.command == "plan":
                prefs = load_preferences(PROJECT_ROOT / "config" / "prefs.yaml")
                meal = prefs.meal(args.meal)
                day = args.date or datetime.now(settings.tz).date()
                items = client.get_menu(meal.session, creds.internal_id, day)
                balance, _ = client.get_balance(settings.reg_no)
                days_left = calendar.monthrange(day.year, day.month)[1] - day.day + 1
                if prefs.daily_cap:
                    daily_cap = (
                        args.limit if args.limit is not None else balance / days_left
                    )
                    cap_label = f"cap ₹{daily_cap:.2f}"
                else:
                    daily_cap = args.limit if args.limit is not None else balance
                    cap_label = "cap off"
                limit = min(daily_cap, balance)
                plan = Planner(prefs).plan(args.meal, items, spend_limit=limit)
                print(f"balance ₹{balance:.2f}  {cap_label}  limit ₹{limit:.2f}")
                if plan.ok and plan.basket is not None:
                    if plan.basket.used_fallback:
                        print("using lunch fallback")
                    print(basket_summary(plan.basket))
                else:
                    print(f"no basket: {plan.reason}")
                return 0

            if args.command == "run":
                prefs = load_preferences(PROJECT_ROOT / "config" / "prefs.yaml")
                overrides = load_overrides(PROJECT_ROOT / "config" / "overrides.yaml")
                state = State(PROJECT_ROOT / "data" / "foodpark.db")

                tg_client: TelegramClient | None = None
                bot: TelegramBot | None = None
                if settings.has_telegram:
                    tg_client = TelegramClient(settings.telegram_bot_token)
                    notifier = TelegramNotifier(tg_client, settings.telegram_chat_id)
                    pilot = TelegramApprover(
                        tg_client, settings.telegram_chat_id, state, tz=settings.tz
                    )
                    approver = ModeApprover(
                        state=state,
                        auto=AutoApprover(),
                        pilot=pilot,
                        default_mode=settings.mode,
                    )
                else:
                    print("telegram not configured; using console approvals", file=sys.stderr)
                    notifier = ConsoleNotifier()
                    approver = (
                        AutoApprover()
                        if args.auto or settings.mode == "AUTO"
                        else ConsoleApprover()
                    )

                engine = Engine(
                    client=client,
                    planner=Planner(prefs),
                    state=state,
                    settings=settings,
                    overrides=overrides,
                    notifier=notifier,
                    approver=approver,
                    creds=creds,
                )
                if tg_client is not None:
                    bot = TelegramBot(
                        client=tg_client,
                        chat_id=settings.telegram_chat_id,
                        state=state,
                        engine=engine,
                        prefs=prefs,
                        settings=settings,
                    )
                    bot.start()

                print("scheduler started; ctrl-c to stop")
                try:
                    engine.run_forever()
                except KeyboardInterrupt:
                    engine.stop()
                    if bot:
                        bot.stop()
                    if tg_client:
                        tg_client.close()
                return 0
    except FoodParkError as exc:
        print(f"error: {exc}", file=sys.stderr)
        if exc.body:
            print(f"body: {exc.body}", file=sys.stderr)
        return 2

    return 1


def _session_for(now: datetime) -> int:
    hour = now.hour
    if hour < 11:
        return 1
    if hour < 15:
        return 2
    if hour < 18:
        return 3
    return 4


if __name__ == "__main__":
    raise SystemExit(main())
