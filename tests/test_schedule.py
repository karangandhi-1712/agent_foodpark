from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from app.schedule import (
    DayKind,
    Overrides,
    active_window,
    kind_for,
    load_overrides,
    next_poll_start,
    window_deadline,
    window_for_meal,
    windows_for,
)

TZ = ZoneInfo("Asia/Kolkata")


def dt(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=TZ)


def test_weekday_windows_match_the_brief() -> None:
    breakfast = window_for_meal(DayKind.WEEKDAY, "breakfast")
    assert (breakfast.poll_start, breakfast.poll_end) == (time(6, 30), time(8, 45))

    lunch = window_for_meal(DayKind.WEEKDAY, "lunch")
    assert (lunch.poll_start, lunch.poll_end) == (time(11, 30), time(13, 45))

    snacks = window_for_meal(DayKind.WEEKDAY, "snacks")
    assert (snacks.poll_start, snacks.poll_end) == (time(16, 30), time(18, 15))

    dinner = window_for_meal(DayKind.WEEKDAY, "dinner")
    assert (dinner.poll_start, dinner.poll_end) == (time(18, 30), time(20, 45))


def test_weekend_shifts_only_breakfast_and_lunch() -> None:
    breakfast = window_for_meal(DayKind.WEEKEND, "breakfast")
    assert (breakfast.poll_start, breakfast.poll_end) == (time(7, 0), time(9, 15))
    lunch = window_for_meal(DayKind.WEEKEND, "lunch")
    assert (lunch.poll_start, lunch.poll_end) == (time(12, 0), time(14, 15))

    weekday_snacks = window_for_meal(DayKind.WEEKDAY, "snacks")
    weekend_snacks = window_for_meal(DayKind.WEEKEND, "snacks")
    assert weekday_snacks == weekend_snacks

    weekday_dinner = window_for_meal(DayKind.WEEKDAY, "dinner")
    weekend_dinner = window_for_meal(DayKind.WEEKEND, "dinner")
    assert weekday_dinner == weekend_dinner


def test_holiday_uses_weekend_windows() -> None:
    assert windows_for(DayKind.HOLIDAY) == windows_for(DayKind.WEEKEND)


def test_weekend_detection() -> None:
    overrides = Overrides(frozenset(), frozenset(), frozenset(), frozenset())
    assert kind_for(date(2026, 12, 12), overrides) is DayKind.WEEKEND  # Saturday
    assert kind_for(date(2026, 12, 13), overrides) is DayKind.WEEKEND  # Sunday
    assert kind_for(date(2026, 12, 14), overrides) is DayKind.WEEKDAY  # Monday


def test_holiday_entry_beats_weekday() -> None:
    overrides = Overrides(
        holidays=frozenset({date(2026, 12, 25)}),
        working_days=frozenset(),
        paused_days=frozenset(),
        skipped=frozenset(),
    )
    assert kind_for(date(2026, 12, 25), overrides) is DayKind.HOLIDAY


def test_working_day_entry_beats_holiday() -> None:
    overrides = Overrides(
        holidays=frozenset({date(2026, 12, 25)}),
        working_days=frozenset({date(2026, 12, 25)}),
        paused_days=frozenset(),
        skipped=frozenset(),
    )
    assert kind_for(date(2026, 12, 25), overrides) is DayKind.WEEKDAY


def test_forced_holiday_and_forced_working_day() -> None:
    overrides = Overrides(frozenset(), frozenset(), frozenset(), frozenset())
    monday = date(2026, 12, 14)
    assert kind_for(monday, overrides, "holiday") is DayKind.HOLIDAY
    assert kind_for(monday, overrides, "weekday") is DayKind.WEEKDAY


def test_active_window_boundaries() -> None:
    assert active_window(dt(14, 6, 29), DayKind.WEEKDAY) is None
    assert active_window(dt(14, 6, 30), DayKind.WEEKDAY).meal == "breakfast"
    assert active_window(dt(14, 12, 0), DayKind.WEEKDAY).meal == "lunch"
    assert active_window(dt(14, 13, 45), DayKind.WEEKDAY).meal == "lunch"
    assert active_window(dt(14, 13, 46), DayKind.WEEKDAY) is None


def test_window_deadline() -> None:
    deadline = window_deadline(dt(14, 12, 0), DayKind.WEEKDAY, "lunch")
    assert deadline.time() == time(13, 45)


def test_next_poll_start_rolls_to_tomorrow() -> None:
    assert next_poll_start(dt(14, 12, 0), DayKind.WEEKDAY).time() == time(16, 30)
    assert next_poll_start(dt(14, 21, 0), DayKind.WEEKDAY).date() == date(2026, 12, 15)


def test_overrides_file_parses(tmp_path) -> None:
    path = tmp_path / "overrides.yaml"
    path.write_text(
        "holidays: [2026-12-25]\n"
        "working_days: [2026-12-26]\n"
        "paused_days: [2026-12-27]\n"
        "skipped:\n"
        "  - date: 2026-12-28\n"
        "    meal: Dinner\n",
        encoding="utf-8",
    )
    overrides = load_overrides(path)
    assert date(2026, 12, 25) in overrides.holidays
    assert overrides.is_paused(date(2026, 12, 27))
    assert overrides.is_skipped(date(2026, 12, 28), "dinner")
