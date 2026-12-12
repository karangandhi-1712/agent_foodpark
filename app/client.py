from __future__ import annotations

import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import httpx

from .config import DEFAULT_BASE_URL
from .models import Credentials, MenuItem, api_date, money, money_str

log = logging.getLogger(__name__)


class FoodParkError(RuntimeError):
    """Raised when the worker returns an unusable response."""

    def __init__(self, message: str, status: int | None = None, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


class FoodParkClient:
    """Thin client for the foodparkcc worker.

    Every method mirrors one call the React Native app makes. There is no auth
    token: the worker identifies the student by registration number and the PIN
    is only required at payment time.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        timeout: float = 60.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._http = httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            transport=transport,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/javascript, */*; q=0.01",
            },
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> FoodParkClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---------------------------------------------------------------- transport

    def _call(
        self,
        method: str,
        path: str,
        *,
        json_body: Any | None = None,
        text_body: str | None = None,
    ) -> Any:
        request_kwargs: dict[str, Any] = {}
        if text_body is not None:
            request_kwargs["content"] = text_body
        elif json_body is not None:
            request_kwargs["json"] = json_body

        try:
            response = self._http.request(method, path, **request_kwargs)
        except httpx.HTTPError as exc:
            raise FoodParkError(f"transport error on {path}: {exc}") from exc

        raw = response.text
        if not response.is_success:
            raise FoodParkError(
                f"server returned {response.status_code} on {path}",
                status=response.status_code,
                body=raw[:500],
            )
        stripped = raw.strip()
        if not stripped:
            return None
        if stripped.startswith("<"):
            raise FoodParkError(
                f"server returned html on {path} (blocked or captive portal?)",
                status=response.status_code,
                body=stripped[:200],
            )
        try:
            return response.json()
        except ValueError:
            return stripped

    # ------------------------------------------------------------------- calls

    def login(self, reg_no: str, pin: str) -> Credentials:
        """Validate credentials and recover the internal id used by orders.

        The worker answers with a single row whose OtpSts is a pipe separated
        string. The web app reads index 5 (name) and index 6 (internal id).
        """
        payload = self._call(
            "POST", "/api/GetOTPChecking", json_body={"MobileNo": reg_no, "OtpNo": pin}
        )
        if not isinstance(payload, list) or not payload:
            raise FoodParkError(f"unexpected login response: {payload!r}")

        row = payload[0]
        status = str(row.get("OtpSts") or "")
        if "Success" not in status and "duplicate" not in status:
            raise FoodParkError(f"login rejected: {status or 'no OtpSts'}")

        parts = status.split("|")
        if len(parts) <= 6 or not parts[6]:
            raise FoodParkError(f"login success but no internal id: {status!r}")

        return Credentials(
            reg_no=reg_no,
            pin=pin,
            internal_id=parts[6],
            name=parts[5] or reg_no,
            log_id=str(row.get("logid") or "1"),
        )

    def get_balance(self, reg_no: str) -> tuple[Decimal, str]:
        rows = self._call("GET", f"/api/getstudWBalinfo?rno={reg_no}")
        if not isinstance(rows, list) or not rows:
            raise FoodParkError(f"unexpected balance response: {rows!r}")
        row = rows[0]
        return money(row.get("bal") or 0), str(row.get("name") or "")

    def get_menu(self, session_no: int | str, internal_id: str, day: date) -> list[MenuItem]:
        rows = self._call(
            "POST",
            "/api/GetOptionMenuItems",
            json_body={
                "DocumentNo": "6",
                "SessionNo": str(session_no),
                "mobno": internal_id,
                "flg": "2",
                "oid": "2",
                "odt": api_date(day),
            },
        )
        if isinstance(rows, (int, float, str)) and str(rows).strip() in {"0", ""}:
            return []
        if not isinstance(rows, list):
            raise FoodParkError(f"unexpected menu response: {rows!r}")
        return [MenuItem.from_api(row) for row in rows if isinstance(row, dict)]

    def new_order_number(self, internal_id: str) -> str:
        rows = self._call(
            "POST", "/api/GetOrderIdDetails", json_body={"MobileNo": internal_id, "TableNo": "1"}
        )
        if not isinstance(rows, list) or not rows:
            raise FoodParkError(f"could not generate an order number: {rows!r}")
        row = rows[0]
        number = row.get("OrderNo") or row.get("OrderNumber")
        if not number:
            raise FoodParkError(f"order id response missing OrderNo: {row!r}")
        return str(number)

    def insert_order(self, payload: dict[str, Any]) -> Any:
        return self._call("POST", "/api/GetOutletListInsert", json_body=payload)

    def pay_order(
        self,
        *,
        internal_id: str,
        order_number: str,
        amount: Decimal,
        pin: str,
        reg_no: str,
    ) -> str:
        result = self._call(
            "POST",
            "/api/OnlineWPayment",
            json_body={
                "MobileNo": internal_id,
                "OrderNumber": str(order_number),
                "OrderAmount": money_str(amount),
                "ouid": "2",
                "Otp": pin,
                "p1": reg_no,
            },
        )
        return result if isinstance(result, str) else str(result)

    def order_list(self, internal_id: str) -> Any:
        # The app sends a JS object literal with single quotes, not JSON.
        return self._call("POST", "/api/GetOrderList", text_body=f"{{MobileNo:'{internal_id}'}}")

    def order_items(self, internal_id: str) -> Any:
        return self._call(
            "POST", "/api/GetStudordItemdet", text_body=f"{{MobileNo:'{internal_id}'}}"
        )

    def order_qr(self, order_number: str) -> Any:
        return self._call("GET", f"/api/orderQR?ordno={order_number}")


def meal_session_for(now: datetime) -> int:
    """Session guess used only for display; the scheduler owns real windows."""
    hour = now.hour
    if hour < 11:
        return 1
    if hour < 15:
        return 2
    if hour < 18:
        return 3
    return 4
