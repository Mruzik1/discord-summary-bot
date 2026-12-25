import asyncio
import shutil
from datetime import UTC, datetime
from uuid import uuid4

import aiohttp
import discord

from .config import DEFAULTS, day_window, validate_settings
from .providers import (
    Groq, ProviderError, QuotaPause, collect_messages, discord_session, fetch_channel,
)
from .storage import read_json, write_json
from .summarize import Summarizer, message_stats
from .traffic import DiscordPause, DiscordTraffic


class BusyError(Exception):
    pass


def timestamp():
    return datetime.now(UTC).isoformat()


class Jobs:
    def __init__(self, config):
        self.config = config
        self.data = config.data
        self.active = None
        self.active_run = None
        self.traffic = DiscordTraffic(self.data)

    def settings(self):
        return {**DEFAULTS, **read_json(self.data / "settings.json", {})}

    def save_settings(self, data):
        settings = validate_settings(data)
        write_json(self.data / "settings.json", settings)
        return settings

    def directory(self, run_id):
        return self.data / "runs" / run_id

    def get(self, run_id):
        return read_json(self.directory(run_id) / "run.json")

    def save(self, run):
        run["updated_at"] = timestamp()
        write_json(self.directory(run["id"]) / "run.json", run)

    def history(self):
        history = []
        for file in (self.data / "runs").glob("*/run.json"):
            run = read_json(file)
            channels = list(run["channels"].values())
            captured = [channel["stats"] for channel in channels if channel.get("stats") is not None]
            history.append({
                key: run[key] for key in ("id", "date", "status", "started_at", "updated_at", "progress")
            } | {
                "guild_id": run["settings"]["guild_id"],
                "timezone": run["settings"]["timezone"],
                "source_run_id": run.get("source_run_id"),
                "summaries": sum(channel["status"] == "complete" for channel in channels),
                "messages": sum(stats["message_count"] for stats in captured) if captured else None,
                "participants": len({person["id"] for stats in captured for person in stats["participants"]}) if captured else None,
                "channels": [
                    {"id": channel["id"], "name": channel["name"], "status": channel["status"],
                     "messages": (channel.get("stats") or {}).get("message_count"),
                     "topics": channel.get("topic_count"), "languages": channel.get("languages", [])}
                    for channel in channels
                ],
            })
        return sorted(history, key=lambda run: run["started_at"], reverse=True)

    def recover(self):
        for row in self.history():
            if row["status"] == "running":
                run = self.get(row["id"])
                run.update(status="paused", progress="Interrupted. Resume to continue from saved work.")
                self.save(run)

    def ensure_idle(self):
        if self.active and not self.active.done():
            raise BusyError("A run is already in progress.")

    def start(self, day):
        self.ensure_idle()
        settings = validate_settings(self.settings())
        day, start, end = day_window(day, settings["timezone"])
        run = {
            "id": uuid4().hex,
            "date": day,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "settings": settings,
            "started_at": timestamp(),
            "channels": {
                channel: {"id": channel, "name": "", "status": "pending", "archive": False}
                for channel in settings["channel_ids"]
            },
        }
        return self.launch(run)

    def resume(self, run):
        self.ensure_idle()
        if run["status"] not in ("failed", "partial", "paused"):
            raise ValueError("This run cannot be resumed.")
        return self.launch(run)

    def regenerate(self, source):
        self.ensure_idle()
        channels = {}
        run_id = uuid4().hex
        for channel_id, channel in source["channels"].items():
            path = self.channel_file(source["id"], channel_id, "messages")
            if not channel["archive"] or not path.is_file():
                continue
            destination = self.channel_file(run_id, channel_id, "messages")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, destination)
            channels[channel_id] = {
                **{key: channel[key] for key in ("id", "name", "stats")},
                "status": "archived", "archive": True,
            }
        if not channels:
            raise ValueError("This run has no saved message archives to summarize.")
        return self.launch({
            "id": run_id, "source_run_id": source["id"], "date": source["date"],
            "start": source["start"], "end": source["end"], "started_at": timestamp(),
            "settings": {**source["settings"], "model": self.settings()["model"], "channel_ids": list(channels)},
            "channels": channels,
        })

    async def pause(self, run):
        if not self.active or self.active.done() or run["id"] != self.active_run:
            raise ValueError("This run is no longer active.")
        self.active.cancel()
        await asyncio.gather(self.active, return_exceptions=True)
        paused = self.get(run["id"])
        if paused["status"] == "running":
            paused.update(status="paused", progress="Paused. Resume to continue from saved work.")
            self.save(paused)
        return paused

    def launch(self, run):
        run.update(status="running", progress="Starting")
        self.save(run)
        self.active_run = run["id"]
        self.active = asyncio.create_task(self.execute(run))
        return run

    def channel_file(self, run_id, channel_id, kind):
        return self.directory(run_id) / channel_id / f"{kind}.json"

    def detail(self, run):
        for channel in run["channels"].values():
            summary_file = self.channel_file(run["id"], channel["id"], "summary")
            summary = read_json(summary_file)
            if summary:
                channel["summary"] = summary
        return run

    async def close(self):
        if self.active and not self.active.done():
            self.active.cancel()
            await asyncio.gather(self.active, return_exceptions=True)

    async def execute(self, run):
        try:
            await self.collect(run)
            await self.summarize(run)
            statuses = [channel["status"] for channel in run["channels"].values()]
            if all(status == "complete" for status in statuses):
                run.update(status="complete", progress="All channel summaries are ready.")
            elif "complete" in statuses:
                run.update(status="partial", progress="Some channels need attention. See their status below.")
            else:
                run.update(status="failed", progress="See the channel results for details.")
        except (QuotaPause, DiscordPause) as error:
            run.update(status="paused", progress=str(error))
        except ProviderError as error:
            run.update(status="failed", progress=str(error))
        except asyncio.CancelledError:
            run.update(status="paused", progress="Paused. Resume to continue from saved work.")
            raise
        except Exception as error:
            run.update(status="failed", progress=f"Unexpected run failure ({type(error).__name__}).")
        finally:
            self.save(run)

    async def collect(self, run):
        pending = []
        for channel in run["channels"].values():
            file = self.channel_file(run["id"], channel["id"], "messages")
            if channel["archive"]:
                continue
            archived = read_json(file)
            if archived is None:
                pending.append(channel)
            else:
                self.mark_archived(run, channel, archived)
        if not pending:
            return

        start = datetime.fromisoformat(run["start"])
        end = datetime.fromisoformat(run["end"])
        guild_id = run["settings"]["guild_id"]
        members = {}
        self.progress(run, "Connecting to Discord")
        async with discord_session(self.config.discord_token, self.traffic) as client:
            for entry in pending:
                try:
                    self.progress(run, f"Collecting #{entry['name'] or entry['id']}")
                    channel = await fetch_channel(client, guild_id, entry["id"])
                    entry["name"] = channel.name
                    checkpoint = self.directory(run["id"]) / entry["id"] / "collection"
                    archive = {
                        "schema_version": 1,
                        "guild_id": guild_id,
                        "channel_id": entry["id"],
                        "channel_name": channel.name,
                        "date": run["date"],
                        "timezone": run["settings"]["timezone"],
                        "start": run["start"],
                        "end": run["end"],
                        "messages": await collect_messages(channel, start, end, members, checkpoint),
                    }
                    write_json(self.channel_file(run["id"], entry["id"], "messages"), archive)
                    self.mark_archived(run, entry, archive)
                    shutil.rmtree(checkpoint, ignore_errors=True)
                except DiscordPause:
                    raise
                except (ProviderError, discord.HTTPException, discord.InvalidData) as error:
                    message = str(error) if isinstance(error, ProviderError) else (
                        f"Discord returned HTTP {error.status}." if isinstance(error, discord.HTTPException)
                        else "Discord returned an unsupported channel."
                    )
                    entry.update(status="error", error=message)
                    self.save(run)

    def mark_archived(self, run, entry, archive):
        entry.update(
            name=archive["channel_name"], archive=True, status="archived",
            stats=message_stats(archive["messages"], archive["timezone"]),
        )
        entry.pop("error", None)
        self.save(run)

    def progress(self, run, text):
        run["progress"] = text
        self.save(run)

    async def summarize(self, run):
        current = self.settings()
        settings = {
            **run["settings"], "daily_requests": current["daily_requests"], "daily_tokens": current["daily_tokens"],
        }
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=70)) as http:
            groq = Groq(http, self.config.groq_token, self.data, settings)
            summarizer = Summarizer(groq, self.data / "cache")
            for entry in run["channels"].values():
                if not entry["archive"] or entry["status"] == "complete":
                    continue
                channel_id = entry["id"]
                output = self.channel_file(run["id"], channel_id, "summary")
                saved = read_json(output)
                if saved is None:
                    try:
                        archive = read_json(self.channel_file(run["id"], channel_id, "messages"))
                        result = await summarizer.summarize(
                            archive, lambda text: self.progress(run, f"#{entry['name']} · {text}")
                        )
                        saved = {
                            key: value for key, value in archive.items() if key != "messages"
                        } | {"model": settings["model"], **result}
                        write_json(output, saved)
                    except QuotaPause:
                        raise
                    except ProviderError as error:
                        entry.update(status="error", error=str(error))
                        self.save(run)
                        continue
                entry.update(status="complete", topic_count=len(saved["topics"]), languages=saved.get("languages", []))
                entry.pop("error", None)
                self.save(run)
