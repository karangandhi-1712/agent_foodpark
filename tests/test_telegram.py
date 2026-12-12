from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.engine import Decision
from app.models import MenuItem
from app.planner import Basket, BasketLine
from app.state import State
from app.telegram import TelegramApprover, TelegramBot, TelegramNotifier

TZ = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 14)
START = datetime(2026, 12, 14, 11, 45, tzinfo=TZ)


class FakeTelegram:
    def __init__(self) -> None:
        self.messages: list[dict] = []
        self.photos: list[dict] = []
        self.pins: list[int] = []
        self.answers: list[str] = []
        self.next_id = 100

    def send_message(self, chat_id, text, reply_markup=None, disable_notification=False):
        self.next_id += 1
        self.messages.append(
            {"chat_id": chat_id, "text": text, "markup": reply_markup, "id": self.next_id}
        )
        return {"message_id": self.next_id}

    def send_photo(self, chat_id, photo, caption):
        self.photos.append({"chat_id": chat_id, "bytes": photo, "caption": caption})
        return {"message_id": self.next_id}

    def pin(self, chat_id, message_id):
        self.pins.append(message_id)

    def edit_message(self, chat_id, message_id, text, reply_markup=None):
        self.messages.append({"text": text, "edit": message_id, "markup": reply_markup})

    def answer_callback(self, callback_id, text=""):
        self.answers.append(text)


def item(name: str, price: str, item_id: str = "1") -> MenuItem:
    return MenuItem.from_api(
        {"meitid": item_id, "meitdes": name, "retrt": price, "StockQty": 5}
    )


def basket() -> Basket:
    return Basket(
        meal="lunch",
        lines=(
            BasketLine("main", item("Paneer Biryani", "180", "10")),
            BasketLine("drink", item("Lassi", "40", "11")),
        ),
    )


def make_approver(fake, state, on_sleep) -> TelegramApprover:
    clock = {"now": START}

    def sleep(seconds):
        clock["now"] += timedelta(seconds=seconds)
        on_sleep(clock["now"], state)

    return TelegramApprover(
        fake,  # type: ignore[arg-type]
        "42",
        state,
        tz=TZ,
        sleep=sleep,
        clock=lambda: clock["now"],
        reminder_seconds=300,
    )


def test_approver_sends_basket_and_approves(tmp_path) -> None:
    fake = FakeTelegram()
    state = State(tmp_path / "s.db")
    deadline = START + timedelta(minutes=10)

    def on_sleep(now, st):
        st.set_approval_status(DAY, "lunch", "approved")

    approver = make_approver(fake, state, on_sleep)
    result = approver.ask(
        meal="lunch",
        basket=basket(),
        balance=Decimal("2005"),
        spend_limit=Decimal("105"),
        deadline=deadline,
    )

    assert result.decision is Decision.APPROVE
    text = fake.messages[0]["text"]
    assert "Paneer Biryani" in text
    assert "Lassi" in text
    assert "Total" in text
    assert fake.pins
    markup = fake.messages[0]["markup"]["inline_keyboard"]
    labels = [button["text"] for row in markup for button in row]
    assert "Approve" in labels and "Skip" in labels
    assert any(label.startswith("Remove") for label in labels)


def test_approver_returns_remove_slot(tmp_path) -> None:
    fake = FakeTelegram()
    state = State(tmp_path / "s.db")

    def on_sleep(now, st):
        st.set_approval_status(DAY, "lunch", "remove:drink")

    approver = make_approver(fake, state, on_sleep)
    result = approver.ask(
        meal="lunch",
        basket=basket(),
        balance=Decimal("2005"),
        spend_limit=Decimal("105"),
        deadline=START + timedelta(minutes=10),
    )
    assert result.decision is Decision.REMOVE
    assert result.slot == "drink"


def test_approver_times_out(tmp_path) -> None:
    fake = FakeTelegram()
    state = State(tmp_path / "s.db")

    def on_sleep(now, st):
        pass

    approver = make_approver(fake, state, on_sleep)
    result = approver.ask(
        meal="lunch",
        basket=basket(),
        balance=Decimal("2005"),
        spend_limit=Decimal("105"),
        deadline=START + timedelta(minutes=2),
    )
    assert result.decision is Decision.TIMEOUT


def test_receipt_sends_photo_when_qr_present(tmp_path) -> None:
    fake = FakeTelegram()
    notifier = TelegramNotifier(fake, "42")  # type: ignore[arg-type]
    import base64

    notifier.receipt(
        meal="lunch",
        order_no="ORD-1",
        amount=Decimal("220"),
        balance_after=Decimal("1785"),
        items=["1x Paneer Biryani"],
        qr_base64=base64.b64encode(b"png").decode(),
    )
    assert fake.photos and fake.photos[0]["bytes"] == b"png"
    assert "ORD-1" in fake.photos[0]["caption"]


def test_callback_approve_updates_state(tmp_path) -> None:
    fake = FakeTelegram()
    state = State(tmp_path / "s.db")
    state.set_approval(DAY, "lunch", "{}", "pending")
    bot = TelegramBot(client=fake, chat_id="42", state=state)  # type: ignore[arg-type]
    bot._handle_callback(
        {
            "id": "cb",
            "data": f"ap|{DAY.isoformat()}|lunch|ok",
            "message": {"chat": {"id": 42}},
        }
    )
    assert state.approval_status(DAY, "lunch") == "approved"
    assert fake.answers == ["Approved"]


def test_callback_remove_updates_state(tmp_path) -> None:
    fake = FakeTelegram()
    state = State(tmp_path / "s.db")
    state.set_approval(DAY, "lunch", "{}", "pending")
    bot = TelegramBot(client=fake, chat_id="42", state=state)  # type: ignore[arg-type]
    bot._handle_callback(
        {
            "id": "cb",
            "data": f"rm|{DAY.isoformat()}|lunch|drink",
            "message": {"chat": {"id": 42}},
        }
    )
    assert state.approval_status(DAY, "lunch") == "remove:drink"


def test_callback_from_other_chat_is_ignored(tmp_path) -> None:
    fake = FakeTelegram()
    state = State(tmp_path / "s.db")
    state.set_approval(DAY, "lunch", "{}", "pending")
    bot = TelegramBot(client=fake, chat_id="42", state=state)  # type: ignore[arg-type]
    bot._handle_callback(
        {
            "id": "cb",
            "data": f"ap|{DAY.isoformat()}|lunch|ok",
            "message": {"chat": {"id": 999}},
        }
    )
    assert state.approval_status(DAY, "lunch") == "pending"
    assert fake.answers == ["Not authorised"]
