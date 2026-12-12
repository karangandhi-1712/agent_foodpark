from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from pathlib import Path

import yaml

POLL_INTERVAL_SECONDS = 1.0
IDLE_INTERVAL_SECONDS = 3600.0
GRACE_SECONDS = 60.0
HOLIDAY_CHECK = time(7, 15)


class DayKind(StrEnum):
    WEEKDAY = "weekday"
    WEEKEND = "weekend"
    HOLIDAY = "holiday"


@dataclass(frozen=True, slots=True)
class MealWindow:
    meal: str
    session: int
    poll_start: time
    poll_end: time
    meal_start: time
    meal_end: time

    def poll_open(self, now: datetime) -> bool:
        return self.poll_start <= now.time() <= self.poll_end


WEEKDAY_WINDOWS: tuple[MealWindow, ...] = (
    MealWindow("breakfast", 1, time(6, 30), time(8, 45), time(7, 0), time(9, 0)),
    MealWindow("lunch", 2, time(11, 30), time(13, 45), time(12, 0), time(14, 0)),
    MealWindow("snacks", 3, time(16, 30), time(18, 15), time(17, 0), time(18, 30)),
    MealWindow("dinner", 4, time(18, 30), time(20, 45), time(19, 0), time(21, 0)),
)

WEEKEND_WINDOWS: tuple[MealWindow, ...] = (
    MealWindow("breakfast", 1, time(7, 0), time(9, 15), time(7, 30), time(9, 30)),
    MealWindow("lunch", 2, time(12, 0), time(14, 15), time(12, 30), time(14, 30)),
    MealWindow("snacks", 3, time(16, 30), time(18, 15), time(17, 0), time(18, 30)),
    MealWindow("dinner", 4, time(18, 30), time(20, 45), time(19, 0), time(21, 0)),
)


@dataclass(frozen=True, slots=True)
class Overrides:
    holidays: frozenset[date]
    working_days: frozenset[date]
    paused_days: frozenset[date]
    skipped: frozenset[tuple[date, str]]

    def is_skipped(self, day: date, meal: str) -> bool:
        return (day, meal.casefold()) in self.skipped

    def is_paused(self, day: date) -> bool:
        return day in self.paused_days


def load_overrides(path: str | Path) -> Overrides:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    skipped = set()
    for entry in raw.get("skipped") or []:
        if isinstance(entry, dict):
            skipped.add((_parse_date(entry["date"]), str(entry["meal"]).casefold()))
    return Overrides(
        holidays=frozenset(_parse_date(v) for v in (raw.get("holidays") or [])),
        working_days=frozenset(_parse_date(v) for v in (raw.get("working_days") or [])),
        paused_days=frozenset(_parse_date(v) for v in (raw.get("paused_days") or [])),
        skipped=frozenset(skipped),
    )


def _parse_date(value: object) -> date:
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def kind_for(day: date, overrides: Overrides, forced: str | None = None) -> DayKind:
    """Resolve the day kind. Explicit file entries beat the 07:15 switch."""
    if day in overrides.working_days:
        return DayKind.WEEKDAY
    if forced == "weekday":
        return DayKind.WEEKDAY
    if day in overrides.holidays or forced == "holiday":
        return DayKind.HOLIDAY
    if day.weekday() >= 5:
        return DayKind.WEEKEND
    return DayKind.WEEKDAY


def windows_for(kind: DayKind) -> tuple[MealWindow, ...]:
    return WEEKDAY_WINDOWS if kind is DayKind.WEEKDAY else WEEKEND_WINDOWS


def active_window(now: datetime, kind: DayKind) -> MealWindow | None:
    for window in windows_for(kind):
        if window.poll_open(now):
            return window
    return None


def window_for_meal(kind: DayKind, meal: str) -> MealWindow:
    for window in windows_for(kind):
        if window.meal == meal:
            return window
    raise KeyError(meal)


def window_deadline(now: datetime, kind: DayKind, meal: str) -> datetime:
    window = window_for_meal(kind, meal)
    return datetime.combine(now.date(), window.poll_end, tzinfo=now.tzinfo)


def next_poll_start(now: datetime, kind: DayKind) -> datetime:
    candidates = [
        datetime.combine(now.date(), window.poll_start, tzinfo=now.tzinfo)
        for window in windows_for(kind)
        if window.poll_start > now.time()
    ]
    if candidates:
        return min(candidates)
    return datetime.combine(
        now.date() + timedelta(days=1),
        windows_for(kind)[0].poll_start,
        tzinfo=now.tzinfo,
    )
