# FoodParkCC worker API

Reversed from the public web bundle
(`https://foodparkcc.pages.dev/_expo/static/js/web/entry-*.js`).
Base url: `https://foodparkcc.fpcc.workers.dev`.

There is **no auth token**. The worker accepts JSON, identifies the student by
registration number, and uses the PIN only for payment. All calls need
`Content-Type: application/json`.

## Endpoints

| Call | Method and path | Body |
|---|---|---|
| Login | `POST /api/GetOTPChecking` | `{"MobileNo": regNo, "OtpNo": pin}` |
| Balance | `GET /api/getstudWBalinfo?rno=<regNo>` | none |
| Menu | `POST /api/GetOptionMenuItems` | `{"DocumentNo":"6","SessionNo":"2","mobno":internalId,"flg":"2","oid":"2","odt":"12-Dec-2026"}` |
| Order number | `POST /api/GetOrderIdDetails` | `{"MobileNo": internalId, "TableNo": "1"}` |
| Insert basket | `POST /api/GetOutletListInsert` | see below |
| Pay | `POST /api/OnlineWPayment` | `{"MobileNo":internalId,"OrderNumber":"...","OrderAmount":"310.00","ouid":"2","Otp":pin,"p1":regNo}` |
| Order list | `POST /api/GetOrderList` | literal string `{MobileNo:'<internalId>'}` |
| Order items | `POST /api/GetStudordItemdet` | literal string `{MobileNo:'<internalId>'}` |
| QR | `GET /api/orderQR?ordno=<orderNo>` | none |

### Login response

```json
[{"OtpSts": "Success|0||||<name>|<internalId>", "logid": "1"}]
```

`OtpSts.split("|")`: index 5 is the display name, index 6 is the internal id
required by every order call. A failure looks like `Fail|0||||||`.

### Menu row

```json
{
  "meitid": 101,
  "meitdes": "Paneer Biryani",
  "dispname": "...",
  "retrt": "180.00",
  "skuid": "9",
  "tb": "3",
  "odtdes": "Main Stall",
  "type": "P",
  "StockQty": 4
}
```

- `StockQty <= 0` renders "Out of Stock".
- `0 < StockQty < 999` renders "N left in stock".
- Missing `StockQty` is treated as `999` (unlimited).
- `meitid` (or `pid`) becomes the item id; `retrt` (or `rt`) is the price.

### Insert basket

```json
{
  "items": [
    {
      "productId": "<skuid>_<pid>_<tb>",
      "quantity": 1,
      "ides": "Paneer Biryani",
      "rt": 180.0,
      "amt": 180.0,
      "tp": "P",
      "odt": "12-Dec-2026",
      "odtdes": "SATURDAY",
      "tb": "3",
      "pid": "101",
      "dtstr": "12-Dec-2026",
      "ldes": "",
      "cal": "",
      "sname": "Main Stall",
      "skid": "9",
      "flag": 1,
      "optcls": ""
    }
  ],
  "OrderNumber": "<from GetOrderIdDetails>",
  "TableNo": "1",
  "ItemTotal": "180.00",
  "OutLetId": "2",
  "MobileNo": "<internalId>",
  "RefNo": ""
}
```

The app retries the insert up to 4 times with 250ms, 1s, 2s, 2s delays and treats
any reply other than `0` as success.

### Payment

Response is a string. The app only accepts a value starting with `1|`.

## Scheduling notes

- `SessionNo`: 1 breakfast, 2 lunch, 3 snacks, 4 dinner.
- The app guesses the session by local hour; the agent uses explicit windows
  instead.
- The cart lives in client state only. Nothing is reserved server-side between
  building a basket and inserting it, so stock can vanish at payment time.
- README of the app lists `https://vit-proodle.expertsoftsys.com/default` as the
  original ordering site; the worker is a thin JSON layer over it.
