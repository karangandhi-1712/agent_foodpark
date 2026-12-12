# Deploy on a VM

Runs as one container on any host with Docker. Needs outbound HTTPS to
`foodparkcc.fpcc.workers.dev` and `api.telegram.org`.

## 1. Host prep

```bash
sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2
sudo usermod -aG docker "$USER"    # log out and back in
docker compose version
```

Make sure the clock is synced. The agent trusts the host clock for meal windows:

```bash
timedatectl status | grep -i synchronized
```

## 2. Get the code

Private repo, so use a deploy key or `gh auth login` once:

```bash
git clone https://github.com/karangandhi-1712/agent_foodpark.git
cd agent_foodpark
```

## 3. Telegram bot

1. Message `@BotFather`, send `/newbot`, pick a name and username.
2. Copy the token.
3. Open your new bot and press Start.
4. Get your numeric chat id from `@userinfobot` (or any id bot).

## 4. Secrets

```bash
cp .env.example .env
chmod 600 .env
```

Fill in:

```
FOODPARK_REG_NO=2024171952
FOODPARK_PIN=...
TELEGRAM_BOT_TOKEN=123456:ABC...
TELEGRAM_CHAT_ID=123456789
FOODPARK_TZ=Asia/Kolkata
FOODPARK_MODE=PILOT
```

`PILOT` asks for approval before every payment. `AUTO` pays immediately. The
mode can also be changed at runtime with `/auto` and `/pilot`.

Never commit `.env`. It is already in `.gitignore` and `.dockerignore`.

## 5. Preferences

Edit `config/prefs.yaml` for ranked items. Edit `config/overrides.yaml` for
holidays, working days, paused days and skipped meals.

The `budget` block in `prefs.yaml` controls the cap. It is currently:

```yaml
budget:
  daily_cap: false   # no balance/days-left cap this month
  trim: false        # never drop items to fit a budget
```

With `trim: false` a basket is all-or-nothing: if the balance cannot cover it,
the meal is skipped and you are told. Set both back to `true` to restore the
daily cap and item trimming.

First live menu capture, once the caterer publishes:

```bash
docker compose run --rm agent python -m app.cli menu --session 2
docker compose run --rm agent python -m app.cli plan lunch
```

Pin exact spellings in `prefs.yaml` if a name differs from what you wrote.

## 6. Start

```bash
docker compose up -d --build
docker compose logs -f
```

The container restarts itself unless stopped. State lives in `./data/foodpark.db`.

## 7. Check it works

From Telegram:

- `/status` - mode, balance, today's orders
- `/balance`
- `/menu lunch`
- `/prefs`
- `/logs`

In the log you should see the startup balance and, at the meal window, menu
polls.

## 8. Pilot week

1. Keep `FOODPARK_MODE=PILOT`.
2. At the meal window the agent sends a basket with **Approve**, **Skip** and one
   **Remove** button per item.
3. It pins the message and reminds every 60 seconds until you answer or the
   window closes.
4. On approve it re-checks stock, inserts, pays, and sends the receipt plus the
   real QR image.
5. Send `/auto` when you trust it.

## 9. Operations

```bash
docker compose logs --tail=200
docker compose restart
docker compose down                 # stops ordering
sqlite3 data/foodpark.db "select day,meal,status,amount from orders order by day desc limit 20;"
```

Back up `data/foodpark.db` and `config/` before upgrades.

## Failure behaviour

- Insert fails 4x: no charge, Telegram alert, meal skipped.
- Insert succeeds, payment fails: retries payment only, never re-inserts, alerts
  you to pay manually.
- Stock changes after approval: re-baskets and asks again.
- Worker unreachable: backs off to 30s and keeps trying until the window closes.
- Credentials rejected at boot: orders halt, Telegram alerts.

## Troubleshooting

`sqlite3.OperationalError: unable to open database file` on first start means
the `data` directory is owned by a different uid than the container user (1000):

```bash
sudo chown -R 1000:1000 data
docker compose restart
```

Check the heartbeat (healthcheck reads it):

```bash
date +%s; cat data/heartbeat
```

The two numbers should be within 180 seconds of each other.
