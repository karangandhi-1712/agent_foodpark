from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Default base url reversed from the web bundle. The site and the worker share
# the same JSON shapes; the worker is the one that talks to the Proodle backend.
DEFAULT_BASE_URL = "https://foodparkcc.fpcc.workers.dev"
DEFAULT_TZ = "Asia/Kolkata"


@dataclass(frozen=True, slots=True)
class Settings:
    reg_no: str
    pin: str
    tz: ZoneInfo
    base_url: str = DEFAULT_BASE_URL
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    mode: str = "PILOT"

    @property
    def has_telegram(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)


def load_settings(env_file: Path | None = None) -> Settings:
    """Load settings from the environment, optionally seeding from a .env file."""
    load_dotenv(env_file or PROJECT_ROOT / ".env", override=False)

    reg_no = os.getenv("FOODPARK_REG_NO", "").strip()
    pin = os.getenv("FOODPARK_PIN", "").strip()
    if not reg_no or not pin:
        raise SystemExit(
            "FOODPARK_REG_NO and FOODPARK_PIN must be set. Copy .env.example to .env."
        )

    tz_name = os.getenv("FOODPARK_TZ", DEFAULT_TZ).strip() or DEFAULT_TZ
    base_url = os.getenv("FOODPARK_BASE_URL", "").strip() or DEFAULT_BASE_URL

    mode = os.getenv("FOODPARK_MODE", "PILOT").strip().upper()
    if mode not in {"PILOT", "AUTO"}:
        raise SystemExit(f"FOODPARK_MODE must be PILOT or AUTO, got {mode!r}")

    return Settings(
        reg_no=reg_no,
        pin=pin,
        tz=ZoneInfo(tz_name),
        base_url=base_url.rstrip("/"),
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
        mode=mode,
    )
