from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import yaml

from .models import MenuItem

_PUNCT = re.compile(r"[^a-z0-9]+")


def normalize(value: str) -> str:
    """Casefold and strip punctuation so 'Veg. Biryani' matches 'veg biryani'."""
    return _PUNCT.sub(" ", value.casefold()).strip()


@dataclass(frozen=True, slots=True)
class SlotPref:
    ranked: tuple[str, ...]
    pick: str = "one"


@dataclass(frozen=True, slots=True)
class FallbackPref:
    when: str
    exclude_other_slots: bool
    required: tuple[str, ...]
    optional: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MealPref:
    name: str
    session: int
    require_main: bool
    slots: dict[str, SlotPref]
    fallback: FallbackPref | None = None


@dataclass(frozen=True, slots=True)
class Preferences:
    match: str
    meals: dict[str, MealPref]
    daily_cap: bool = True
    trim: bool = True

    def meal(self, name: str) -> MealPref:
        try:
            return self.meals[name.casefold()]
        except KeyError as exc:
            raise KeyError(f"no preferences for meal {name!r}") from exc


def load_preferences(path: str | Path) -> Preferences:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    match = str(raw.get("match") or "casefold_substring")
    if match != "casefold_substring":
        raise ValueError(f"unsupported match mode: {match}")
    budget = raw.get("budget") or {}

    meals: dict[str, MealPref] = {}
    for name, meal_raw in (raw.get("meals") or {}).items():
        slots: dict[str, SlotPref] = {}
        for slot_name, slot_raw in (meal_raw.get("slots") or {}).items():
            ranked = slot_raw.get("ranked") or []
            if not ranked:
                raise ValueError(f"{name}.{slot_name}: ranked list is empty")
            slots[slot_name] = SlotPref(
                ranked=tuple(str(value) for value in ranked),
                pick=str(slot_raw.get("pick") or "one"),
            )
        if "main" not in slots:
            raise ValueError(f"{name}: every meal needs a main slot")

        fallback = None
        fb_raw = meal_raw.get("fallback")
        if fb_raw:
            required = tuple(str(v) for v in (fb_raw.get("required") or []))
            if not required:
                raise ValueError(f"{name}: fallback needs required items")
            fallback = FallbackPref(
                when=str(fb_raw.get("when") or "main_unavailable"),
                exclude_other_slots=bool(fb_raw.get("exclude_other_slots", True)),
                required=required,
                optional=tuple(str(v) for v in (fb_raw.get("optional") or [])),
            )

        meals[name.casefold()] = MealPref(
            name=name.casefold(),
            session=int(meal_raw.get("session") or 0),
            require_main=bool(meal_raw.get("require_main", True)),
            slots=slots,
            fallback=fallback,
        )

    return Preferences(
        match=match,
        meals=meals,
        daily_cap=bool(budget.get("daily_cap", True)),
        trim=bool(budget.get("trim", True)),
    )


@dataclass(frozen=True, slots=True)
class BasketLine:
    slot: str
    item: MenuItem
    quantity: int = 1

    @property
    def amount(self) -> Decimal:
        return self.item.price * self.quantity


@dataclass(frozen=True, slots=True)
class Basket:
    meal: str
    lines: tuple[BasketLine, ...]
    used_fallback: bool = False

    @property
    def total(self) -> Decimal:
        return sum((line.amount for line in self.lines), Decimal("0"))

    @property
    def main(self) -> MenuItem | None:
        for line in self.lines:
            if line.slot == "main":
                return line.item
        return None


@dataclass(frozen=True, slots=True)
class Plan:
    basket: Basket | None
    reason: str = "ok"
    missing_slots: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.basket is not None


class Planner:
    """Turns a menu snapshot into one basket, or explains why it cannot."""

    def __init__(self, prefs: Preferences) -> None:
        self.prefs = prefs

    def pick_main(self, meal_name: str, menu: Iterable[MenuItem]) -> MenuItem | None:
        """The top-ranked available main, used to decide when a meal triggers."""
        meal = self.prefs.meal(meal_name)
        items = [item for item in menu if item.available]
        return self._pick(meal.slots["main"].ranked, items, set())

    def plan(
        self,
        meal_name: str,
        menu: Iterable[MenuItem],
        *,
        spend_limit: Decimal,
        trim: bool | None = None,
    ) -> Plan:
        meal = self.prefs.meal(meal_name)
        items = [item for item in menu if item.available]
        if trim is None:
            trim = self.prefs.trim

        primary = self._plan_slots(meal, items)
        has_main = primary is not None and any(line.slot == "main" for line in primary[0])

        if not has_main:
            if meal.fallback is not None:
                fallback = self._plan_fallback(meal.fallback, items)
                if fallback is None:
                    return Plan(None, reason="fallback_incomplete")
                primary = (fallback, True)
            elif meal.require_main:
                return Plan(None, reason="main_unavailable")
            elif primary is None:
                return Plan(None, reason="nothing_available")

        if primary is None:
            return Plan(None, reason="nothing_available")

        lines, used_fallback = primary
        if not lines:
            return Plan(None, reason="nothing_available")

        trimmed = self._fit_to_limit(lines, spend_limit) if trim else (
            lines if sum((line.amount for line in lines), Decimal("0")) <= spend_limit else None
        )
        if trimmed is None:
            return Plan(None, reason="over_budget")
        if not trimmed:
            return Plan(None, reason="over_budget")

        basket = Basket(meal=meal.name, lines=tuple(trimmed), used_fallback=used_fallback)
        return Plan(basket=basket)

    # ------------------------------------------------------------------ slots

    def _plan_slots(
        self, meal: MealPref, items: list[MenuItem]
    ) -> tuple[list[BasketLine], bool] | None:
        taken: set[str] = set()
        lines: list[BasketLine] = []
        for slot_name, slot in meal.slots.items():
            picked = self._pick(slot.ranked, items, taken)
            if picked is None:
                continue
            taken.add(picked.item_id or picked.name)
            lines.append(BasketLine(slot=slot_name, item=picked))
        return (lines, False) if lines else None

    def _plan_fallback(
        self, fallback: FallbackPref, items: list[MenuItem]
    ) -> list[BasketLine] | None:
        taken: set[str] = set()
        lines: list[BasketLine] = []
        for name in fallback.required:
            picked = self._pick((name,), items, taken)
            if picked is None:
                return None
            taken.add(picked.item_id or picked.name)
            lines.append(BasketLine(slot=name, item=picked))
        for name in fallback.optional:
            picked = self._pick((name,), items, taken)
            if picked is None:
                continue
            taken.add(picked.item_id or picked.name)
            lines.append(BasketLine(slot=name, item=picked))
        return lines

    def _pick(
        self, ranked: tuple[str, ...], items: list[MenuItem], taken: set[str]
    ) -> MenuItem | None:
        for wanted in ranked:
            needle = normalize(wanted)
            matches = [
                item
                for item in items
                if (item.item_id or item.name) not in taken
                and needle in normalize(item.name)
            ]
            if matches:
                return min(matches, key=lambda item: (item.price, item.name.casefold()))
        return None

    # ----------------------------------------------------------------- budget

    def _fit_to_limit(self, lines: list[BasketLine], limit: Decimal) -> list[BasketLine] | None:
        """Drop drink, then side, then optional extras until the basket fits.

        The main is never dropped. If the main alone is over the limit, the meal
        is skipped instead of buying something unaffordable.
        """
        if sum((line.amount for line in lines), Decimal("0")) <= limit:
            return lines

        priority = {"drink": 0, "side": 1}
        order = sorted(
            range(len(lines)),
            key=lambda index: (priority.get(lines[index].slot, 2), -index),
        )
        kept = list(lines)
        for index in order:
            line = lines[index]
            if line.slot == "main":
                continue
            if line not in kept:
                continue
            kept.remove(line)
            if sum((entry.amount for entry in kept), Decimal("0")) <= limit:
                return kept

        if sum((entry.amount for entry in kept), Decimal("0")) <= limit:
            return kept
        return None


def basket_summary(basket: Basket) -> str:
    rows = [
        f"{line.quantity}x {line.item.name} - ₹{line.amount:.2f}" for line in basket.lines
    ]
    rows.append(f"Total ₹{basket.total:.2f}")
    return "\n".join(rows)
