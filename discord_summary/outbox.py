import re
import time
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import discord

from .activity_image import activity_card
from .digest import MAX_MESSAGE_SIZE, digest_language, digest_parts, message_size
from .jobs import BusyError
from .language import language_labels
from .providers import ProviderError, discord_session, fetch_channel, post_message
from .storage import read_json, write_json

SEND_COOLDOWN = 30
DAILY_SEND_LIMIT = 20
PREVIEW_TTL = 600
PREVIEW_ID = re.compile(r"[0-9a-f]{32}")


class Outbox:
    def __init__(self, jobs):
        self.jobs = jobs
        self.data = jobs.data / "discord" / "outbox"
        self.previews = {}
        self.sending = False

    def ensure_idle(self):
        if self.sending:
            raise BusyError("A Discord message is already being sent.")

    def current_rows(self):
        today = datetime.now(UTC).date()
        rows = []
        for day in (today, today - timedelta(days=1)):
            rows.extend(read_json(path) for path in (self.data / day.isoformat()).glob("*.json"))
        return sorted(rows, key=lambda row: row["at"], reverse=True)

    def snapshot(self, history):
        settings = self.jobs.settings()
        names = {}
        for item in history:
            if item["guild_id"] == settings["guild_id"]:
                for channel in item["channels"]:
                    if channel.get("name"):
                        names.setdefault(channel["id"], channel["name"])
            if all(channel in names for channel in settings["channel_ids"]):
                break
        day = datetime.now(UTC).date().isoformat()
        rows = self.current_rows()
        today = [row for row in rows if row["date"] == day]
        recent = [self.receipt(row) for row in rows[:12]]
        if not self.sending:
            for entry in recent:
                if entry["status"] == "pending":
                    entry["status"] = "unconfirmed"
        return {
            "destinations": [{"id": key, "name": names.get(key, "")} for key in settings["channel_ids"]],
            "sending": self.sending,
            "sent_today": sum(row["status"] == "sent" for row in today),
            "send_attempts": len(today),
            "send_limit": DAILY_SEND_LIMIT,
            "available_at": rows[0]["at"] + SEND_COOLDOWN if rows else 0,
            "recent": recent,
        }

    def preview(self, value):
        settings = self.jobs.settings()
        destination = value.get("destination")
        if destination not in settings["channel_ids"]:
            raise ValueError("Select a destination from your configured Discord channels.")
        kind = value.get("kind")
        image = None
        image_label = ""
        if kind == "message":
            text = value.get("text")
            if not isinstance(text, str) or not text.strip() or message_size(text) > MAX_MESSAGE_SIZE:
                raise ValueError("Enter a Discord message between 1 and 2,000 characters.")
            parts = [text]
        elif kind == "digest":
            run_id, channel_id = value.get("run_id"), value.get("channel_id")
            run = self.jobs.get(run_id) if isinstance(run_id, str) and PREVIEW_ID.fullmatch(run_id) else None
            if (not run or run["settings"]["guild_id"] != settings["guild_id"] or
                    not isinstance(channel_id, str) or channel_id not in run["channels"]):
                raise ValueError("Choose a saved channel digest from the configured server.")
            summary = read_json(self.jobs.channel_file(run_id, channel_id, "summary"))
            if not summary:
                raise ValueError("That channel has no saved digest.")
            parts = digest_parts(summary)
            if value.get("activity_image") is True:
                image_label = language_labels(digest_language(summary))["activity"]
                image = activity_card(summary)
        else:
            raise ValueError("Choose a message or a channel digest.")
        self.expire_previews()
        if len(self.previews) >= 50:
            self.previews.pop(next(iter(self.previews)))
        preview_id = uuid4().hex
        self.previews[preview_id] = {
            "at": time.time(), "guild_id": settings["guild_id"], "destination": destination,
            "kind": kind, "parts": parts, "receipts": {}, "image": image, "image_label": image_label,
        }
        return {
            "id": preview_id, "destination": destination, "parts": parts, "kind": kind,
            "image": f"/api/discord/preview/{preview_id}/activity.png" if image else None,
            "image_label": image_label,
        }

    def preview_image(self, preview_id):
        self.expire_previews()
        return self.previews.get(preview_id, {}).get("image")

    def expire_previews(self):
        threshold = time.time() - PREVIEW_TTL
        self.previews = {key: value for key, value in self.previews.items() if value["at"] >= threshold}

    async def send(self, value):
        preview_id, part = value.get("id"), value.get("part")
        self.expire_previews()
        preview = self.previews.get(preview_id) if isinstance(preview_id, str) else None
        if not preview or type(part) is not int or not 0 <= part < len(preview["parts"]):
            raise ValueError("Create a fresh preview and choose a message to send.")
        prior = preview["receipts"].get(part)
        if prior and prior["status"] == "sent":
            return self.receipt(prior)
        self.ensure_idle()
        self.jobs.ensure_idle()
        settings = self.jobs.settings()
        destination = preview["destination"]
        if preview["guild_id"] != settings["guild_id"] or destination not in settings["channel_ids"]:
            raise ValueError("The destination changed. Create a fresh preview.")
        hold = self.jobs.traffic.snapshot()
        if hold["reason"]:
            raise BusyError(hold["reason"])
        now = time.time()
        day = datetime.fromtimestamp(now, UTC).date().isoformat()
        text = preview["parts"][part]
        if message_size(text) > MAX_MESSAGE_SIZE:
            raise ValueError("This preview is too long to post.")
        rows = self.current_rows()
        if rows and now < rows[0]["at"] + SEND_COOLDOWN:
            raise BusyError("Wait 30 seconds between Discord sends.")
        if sum(row["date"] == day for row in rows) >= DAILY_SEND_LIMIT:
            raise BusyError("The dashboard's daily Discord send limit has been reached.")
        fingerprint = sha256(f"{destination}\n{text}".encode()).hexdigest()
        if any(row["fingerprint"] == fingerprint and row["status"] != "failed" and now - row["at"] < PREVIEW_TTL
               for row in rows):
            raise BusyError("This message was already sent or attempted recently. Check Discord before repeating it.")

        key = f"{preview_id}-{part}"
        file = self.data / day / f"{key}.json"
        if file.exists():
            raise BusyError("Create a new preview to retry this send.")
        row = {
            "at": now, "date": day, "destination": destination, "kind": preview["kind"],
            "part": part + 1, "parts": len(preview["parts"]), "status": "pending", "fingerprint": fingerprint,
        }
        write_json(file, row)
        preview["receipts"][part] = row
        attempted = False
        self.sending = True
        try:
            async with discord_session(self.jobs.config.discord_token, self.jobs.traffic) as client:
                channel = await fetch_channel(client, settings["guild_id"], destination)
                row["channel_name"] = channel.name
                attempted = True
                nonce = sha256(key.encode()).hexdigest()[:24]
                try:
                    url = await post_message(
                        client, channel, text, nonce, suppress_embeds=preview["kind"] == "digest",
                        attachment=preview["image"] if part == 0 else None,
                        attachment_label=preview["image_label"],
                    )
                except discord.HTTPException as error:
                    if error.status < 500 and error.status != 429:
                        row["status"] = "failed"
                    raise
                row.update(status="sent", url=url)
        except ProviderError:
            if row["status"] == "pending":
                row["status"] = "unconfirmed" if attempted else "failed"
            raise
        except Exception as error:
            row["status"] = "unconfirmed" if attempted else "failed"
            raise ProviderError(f"Discord send could not be confirmed ({type(error).__name__}).") from None
        finally:
            if row["status"] == "pending":
                row["status"] = "unconfirmed" if attempted else "failed"
            self.sending = False
            write_json(file, row)
        return self.receipt(row)

    @staticmethod
    def receipt(row):
        return {key: value for key, value in row.items() if key != "fingerprint"}
