# agent_foodpark

Headless ordering agent for FoodParkCC (VIT Chennai Proodle Foodpark).

It watches the menu for stock to open, builds a single basket from a ranked
preference list, pays from the campus credit balance, and reports to Telegram
with the order QR.

> This is a private project. It stores your login PIN, so treat the host and the
> `.env` file as secrets.

## Status

| Part | Scope | State |
|---|---|---|
| P1 | Worker API client + CLI (`login`, `balance`, `menu`) | done |
| P2 | Basket planner, rank matching, budget cap | done |
| P3 | Scheduler, meal windows, holiday logic, SQLite state | done |
| P4 | Telegram bot: receipts, pilot approvals, reminders | done |
| P5 | Docker Compose, deploy docs, live dry run | docs done, live run pending |

## How ordering works

The public site is a React Native web app. It talks to a Cloudflare Worker with
plain JSON and no auth token. The agent replays the same calls headlessly; there
is no browser, no CAPTCHA and no OTP per order.

1. `POST /api/GetOTPChecking` - credentials to internal id.
2. `GET /api/getstudWBalinfo?rno=<regNo>` - credit balance.
3. `POST /api/GetOptionMenuItems` - menu plus `StockQty` per item.
4. Wait for `StockQty > 0` on a preferred item (that is the "sold out" flip).
5. `POST /api/GetOrderIdDetails` - allocate an order number.
6. `POST /api/GetOutletListInsert` - insert the basket.
7. `POST /api/OnlineWPayment` - pay from credits. Success starts with `1|`.
8. `GET /api/orderQR?ordno=<order>` - QR payload for the Telegram receipt.

Full field-level notes: [docs/API.md](docs/API.md).

## Local use

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cp .env.example .env      # fill FOODPARK_REG_NO and FOODPARK_PIN
.venv/bin/python -m app.cli login
.venv/bin/python -m app.cli balance
.venv/bin/python -m app.cli menu --session 2
.venv/bin/python -m app.cli plan lunch      # preview a basket, no order
```

`menu` prints every row with price, stock state and the ids the order payload
needs. Run it once per session to capture exact item names before ranking them
in `config/prefs.yaml`.

## Run with Docker

```bash
cp .env.example .env && chmod 600 .env   # fill reg no, PIN, Telegram token and chat id
docker compose up -d --build
docker compose logs -f
```

Pilot mode asks for approval on Telegram before every payment. Send `/auto` to
switch to fully automatic. Full VM steps: [docs/DEPLOY.md](docs/DEPLOY.md).

## Tests

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q
```

The plugin-autoload switch avoids unrelated ROS pytest plugins on this host.

## Layout

```
app/client.py     worker endpoints, parsing, error handling
app/config.py     env settings
app/models.py     menu item, credentials, money and date helpers
app/cli.py        login / balance / menu / plan / run
config/prefs.yaml ranked preference lists (edit this)
tests/            contract tests against mocked worker responses
```

## Safety rules the build follows

- One order per meal session. After a successful payment the session is closed.
- No substitutions outside the configured item names.
- Budget cap is configurable in `config/prefs.yaml`. It is currently **off**:
  the basket is fixed and a meal is skipped only if the balance cannot cover it.
- Pilot mode asks for approval before every payment; `/auto` switches to auto.
- Never re-insert after a payment failure, only retry payment.
- Dedupe on `date + meal`, restart-safe via SQLite.
- Credentials live only in `.env`, never in the image or git history.
