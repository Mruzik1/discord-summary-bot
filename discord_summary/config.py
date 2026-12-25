import os
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
DISCORD_ID = re.compile(r"[1-9][0-9]{16,19}")
DEFAULT_MODEL = "openai/gpt-oss-20b"
DEFAULTS = {
    "guild_id": "",
    "channel_ids": [],
    "timezone": "Europe/Bratislava",
    "model": DEFAULT_MODEL,
    "daily_requests": 90,
    "daily_tokens": 180_000,
}


@dataclass(frozen=True)
class Config:
    discord_token: str
    groq_token: str
    port: int = 4317
    data: Path = ROOT / "data"

    @classmethod
    def load(cls):
        path = ROOT / ".env"
        values = {}
        if path.exists():
            prefix = path.read_bytes()[:2]
            encoding = "utf-16" if prefix in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
            values = dotenv_values(path, encoding=encoding, interpolate=False)
        return cls(
            os.getenv("DISCORD_TOKEN", values.get("DISCORD_TOKEN") or "").strip(),
            os.getenv("GROQ_TOKEN", values.get("GROQ_TOKEN") or "").strip(),
            int(os.getenv("PORT", values.get("PORT") or "4317")),
        )


def valid_id(value):
    return isinstance(value, str) and DISCORD_ID.fullmatch(value) is not None


def validate_settings(value):
    guild_id = value.get("guild_id")
    channels = value.get("channel_ids")
    timezone = value.get("timezone")
    model = value.get("model")
    if not valid_id(guild_id):
        raise ValueError("Enter a Discord server ID.")
    if not isinstance(channels, list) or not channels or not all(map(valid_id, channels)):
        raise ValueError("Enter at least one valid Discord channel ID.")
    try:
        if not isinstance(timezone, str) or not timezone or len(timezone) > 100:
            raise ValueError
        ZoneInfo(timezone)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError("Enter an IANA time zone such as Europe/Bratislava.") from None
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9_./-]{1,120}", model):
        raise ValueError("Enter a valid Groq model ID.")
    for key in ("daily_requests", "daily_tokens"):
        if type(value.get(key)) is not int or value[key] < 1:
            raise ValueError("Groq budgets must be positive whole numbers.")
    return {
        "guild_id": guild_id,
        "channel_ids": list(dict.fromkeys(channels)),
        "timezone": timezone,
        "model": model,
        "daily_requests": value["daily_requests"],
        "daily_tokens": value["daily_tokens"],
    }


def day_window(day, timezone, now=None):
    zone = ZoneInfo(timezone)
    now = now or datetime.now(UTC)
    today = now.astimezone(zone).date()
    try:
        selected = date.fromisoformat(day) if day else today
    except (TypeError, ValueError):
        raise ValueError("Use a date in YYYY-MM-DD format.") from None
    if (day and selected.isoformat() != day) or not date(2015, 1, 2) <= selected <= today:
        raise ValueError("Select today or an earlier date since Discord launched.")
    start = datetime.combine(selected, time.min, zone).astimezone(UTC)
    end = datetime.combine(selected + timedelta(days=1), time.min, zone).astimezone(UTC)
    if start >= end:
        raise ValueError("That date did not occur in this time zone.")
    return selected.isoformat(), start, min(end, now)
