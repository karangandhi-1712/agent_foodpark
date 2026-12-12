from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import httpx
import pytest

from app.client import FoodParkClient, FoodParkError
from app.models import MenuItem, api_date, api_weekday


def make_client(handler) -> FoodParkClient:
    return FoodParkClient("https://worker.test", transport=httpx.MockTransport(handler))


def test_login_parses_internal_id_and_name() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/GetOTPChecking"
        body = json.loads(request.content)
        assert body == {"MobileNo": "23BCE0000", "OtpNo": "1234"}
        return httpx.Response(
            200, json=[{"OtpSts": "Success|0||||Ada|INT-42", "logid": "7"}]
        )

    with make_client(handler) as client:
        creds = client.login("23BCE0000", "1234")

    assert creds.internal_id == "INT-42"
    assert creds.name == "Ada"
    assert creds.log_id == "7"


def test_login_rejects_failure() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"OtpSts": "Fail|0||||||"}])

    with make_client(handler) as client:
        with pytest.raises(FoodParkError, match="login rejected"):
            client.login("23BCE0000", "0000")


def test_balance_returns_decimal() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/getstudWBalinfo"
        assert request.url.params["rno"] == "23BCE0000"
        return httpx.Response(200, json=[{"bal": "9000.50", "name": "Ada"}])

    with make_client(handler) as client:
        amount, name = client.get_balance("23BCE0000")

    assert amount == Decimal("9000.50")
    assert name == "Ada"


def test_menu_maps_stock_and_prices() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["SessionNo"] == "2"
        assert body["odt"] == "12-Dec-2026"
        return httpx.Response(
            200,
            json=[
                {
                    "meitid": "101",
                    "meitdes": "Paneer Biryani",
                    "retrt": "180.00",
                    "skuid": "9",
                    "tb": "3",
                    "StockQty": "0",
                    "odtdes": "Main Stall",
                },
                {
                    "meitid": 102,
                    "meitdes": "Veg Biryani",
                    "retrt": 150,
                    "skuid": 10,
                    "tb": 3,
                },
            ],
        )

    with make_client(handler) as client:
        items = client.get_menu(2, "INT-42", date(2026, 12, 12))

    assert [i.name for i in items] == ["Paneer Biryani", "Veg Biryani"]
    assert items[0].available is False
    assert items[0].price == Decimal("180.00")
    assert items[0].item_id == "101"
    assert items[1].available is True
    assert items[1].stock == 999


def test_menu_zero_payload_means_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="0")

    with make_client(handler) as client:
        assert client.get_menu(1, "INT-42", date(2026, 12, 12)) == []


def test_payment_body_and_result() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/OnlineWPayment"
        body = json.loads(request.content)
        assert body == {
            "MobileNo": "INT-42",
            "OrderNumber": "ORD-9",
            "OrderAmount": "310.00",
            "ouid": "2",
            "Otp": "1234",
            "p1": "23BCE0000",
        }
        return httpx.Response(200, json="1|paid")

    with make_client(handler) as client:
        result = client.pay_order(
            internal_id="INT-42",
            order_number="ORD-9",
            amount=Decimal("310"),
            pin="1234",
            reg_no="23BCE0000",
        )

    assert result == "1|paid"


def test_order_list_uses_object_literal_body() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content.decode()
        return httpx.Response(200, json=[])

    with make_client(handler) as client:
        client.order_list("INT-42")

    assert seen["body"] == "{MobileNo:'INT-42'}"


def test_api_date_and_weekday() -> None:
    day = date(2026, 12, 12)
    assert api_date(day) == "12-Dec-2026"
    assert api_weekday(day) == "SATURDAY"


def test_html_response_is_rejected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<!DOCTYPE html><html>blocked</html>")

    with make_client(handler) as client:
        with pytest.raises(FoodParkError, match="html"):
            client.get_balance("23BCE0000")


def test_menu_item_from_api_handles_missing_fields() -> None:
    item = MenuItem.from_api({"pid": 5, "ides": "Tea", "rt": 20, "StockQty": 4})
    assert item.item_id == "5"
    assert item.name == "Tea"
    assert item.stock == 4
    assert item.stock_label == "4 left"
