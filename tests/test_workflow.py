import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from aiohttp.test_utils import TestClient, TestServer

from discord_summary.config import Config, DEFAULTS, day_window
from discord_summary.jobs import Jobs
from discord_summary.providers import QuotaPause, collect_messages, list_channels
from discord_summary.server import create_app
from discord_summary.summarize import CHUNK_BYTES, EXTRACT, Summarizer, batch_rows, compact, transcript

GUILD = "119000000000000001"
CHANNEL = "119000000000000002"


def message(index, content="The team agreed to deploy Friday."):
    return {
        "id": str(int(CHANNEL) + index),
        "created_at": "2026-12-24T11:50:00+00:00",
        "author": {"id": GUILD, "display_name": "Ada", "nickname": "Ada"},
        "url": f"https://discord.com/channels/{GUILD}/{CHANNEL}/{int(CHANNEL) + index}",
        "content": content,
        "attachments": [],
        "embeds": [],
        "reply_to": None,
    }


def settings():
    return {**DEFAULTS, "guild_id": GUILD, "channel_ids": [CHANNEL]}


class WorkflowTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)

    def test_calendar_window_preserves_dst_and_current_cutoff(self):
        now = datetime(2026, 12, 25, 16, tzinfo=UTC)
        _, start, end = day_window("2026-03-29", "Europe/Bratislava", now)
        self.assertEqual(end - start, timedelta(hours=23))
        _, start, end = day_window("2026-10-25", "Europe/Bratislava", now)
        self.assertEqual(end - start, timedelta(hours=25))
        day, _, end = day_window(None, "Europe/Bratislava", now)
        self.assertEqual((day, end), ("2026-12-25", now))

    async def test_channel_discovery_skips_unknown_discord_types(self):
        guild = SimpleNamespace(id=int(GUILD), name="Test server")
        http = SimpleNamespace(get_all_guild_channels=AsyncMock(return_value=[
            {"id": "1", "name": "zeta", "type": 0},
            {"id": "2", "name": "unknown", "type": 20},
            {"id": "3", "name": "alpha", "type": 5},
            {"id": "4", "name": "category", "type": 4},
        ]))
        client = SimpleNamespace(fetch_guild=AsyncMock(return_value=guild), http=http)

        @asynccontextmanager
        async def login(_):
            yield client

        with patch("discord_summary.providers.discord_session", login):
            results = await list_channels("test", GUILD)
        http.get_all_guild_channels.assert_awaited_once_with(int(GUILD))
        self.assertEqual(results, {
            "guild": "Test server",
            "channels": [{"id": "3", "name": "alpha"}, {"id": "1", "name": "zeta"}],
        })

    async def test_history_has_no_message_limit_and_preserves_cutoff_and_nickname(self):
        start = datetime(2026, 12, 24, 0, tzinfo=UTC)
        end = start + timedelta(days=1)
        lookup_count = 0

        async def member_lookup(author_id):
            nonlocal lookup_count
            lookup_count += 1
            return SimpleNamespace(nick="Ada", display_name="Ada")

        async def history(*, limit, before, oldest_first):
            self.assertIsNone(limit)
            self.assertFalse(oldest_first)
            self.assertGreater(before.id, discord.utils.time_snowflake(end))
            for index in range(132, -2, -1):
                created_at = end if index == 132 else start + timedelta(minutes=index)
                yield SimpleNamespace(
                    id=index, created_at=created_at, edited_at=None, content="text",
                    author=SimpleNamespace(id=12, name="ada-l", display_name="Ada L.", bot=False),
                    webhook_id=None, type=SimpleNamespace(name="default"), is_system=lambda: False,
                    reference=None, jump_url="https://discord.com/channels/1/2/3",
                    attachments=[], embeds=[], stickers=[],
                )

        channel = SimpleNamespace(history=history, guild=SimpleNamespace(fetch_member=member_lookup))
        result = await collect_messages(channel, start, end, {})
        self.assertEqual(len(result), 132)
        self.assertEqual(result[0]["id"], "0")
        self.assertEqual(result[-1]["author"]["nickname"], "Ada")
        self.assertEqual(lookup_count, 1)

    async def test_long_transcript_retains_content_and_source_links_on_merge(self):
        text = ('🍀"\\\n' * 1700)
        original = [message(1, text), message(2)]
        rows = list(transcript([{**item, "speaker": 1} for item in original]))
        self.assertEqual("".join(row["text"] for row in rows if row["m"] == 1), text)
        self.assertTrue(all(len(compact(batch).encode()) <= CHUNK_BYTES for batch in batch_rows(rows)))
        calls = []

        async def complete(prompt, payload):
            rows = json.loads(payload)
            calls.append(prompt)
            if prompt == EXTRACT:
                return [{"title": "Deploy", "summary": "The team agreed on Friday.",
                         "speakers": [1, 999], "references": [row["m"] for row in rows] + [999]}]
            return [{"title": "Friday deploy", "summary": "The team picked Friday.",
                     "inputs": [row["id"] for row in rows]}]

        groq = SimpleNamespace(complete=complete, settings={"model": DEFAULTS["model"]})
        summarizer = Summarizer(groq, self.data)
        archive = {"messages": original, "timezone": "Europe/Bratislava"}
        result = await summarizer.summarize(archive, lambda _: None)
        self.assertGreater(result["chunks"], 1)
        self.assertEqual(len(result["topics"]), 1)
        self.assertEqual([item["url"] for item in result["topics"][0]["references"]],
                         [item["url"] for item in original])
        self.assertEqual(result["topics"][0]["participants"][0]["nickname"], "Ada")
        call_count = len(calls)
        self.assertEqual(await summarizer.summarize(archive, lambda _: None), result)
        self.assertEqual(len(calls), call_count)

    async def test_archive_survives_quota_pause_and_resume(self):
        jobs = Jobs(Config("test", "test", data=self.data))
        jobs.save_settings(settings())

        @asynccontextmanager
        async def login(_):
            yield object()

        async def channel(*args):
            return SimpleNamespace(name="general")

        async def collect(*args):
            return [message(1)]

        with patch("discord_summary.jobs.discord_session", login), \
                patch("discord_summary.jobs.fetch_channel", channel), \
                patch("discord_summary.jobs.collect_messages", collect), \
                patch("discord_summary.providers.Groq.complete", side_effect=QuotaPause("Wait")):
            run = jobs.start("2026-12-24")
            await jobs.active
        run = jobs.get(run["id"])
        self.assertEqual(run["status"], "paused")
        self.assertTrue(jobs.channel_file(run["id"], CHANNEL, "messages").is_file())
        self.assertFalse(jobs.channel_file(run["id"], CHANNEL, "summary").exists())

        with patch("discord_summary.jobs.discord_session", side_effect=AssertionError("Fetched twice")), \
                patch("discord_summary.providers.Groq.complete", return_value=[
                    {"title": "Deploy", "summary": "Friday", "speakers": [1], "references": [1]},
                ]):
            jobs.resume(run)
            await jobs.active
        result = jobs.detail(jobs.get(run["id"]))
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["channels"][CHANNEL]["summary"]["stats"]["message_count"], 1)

    async def test_dashboard_saves_configuration_and_rejects_foreign_origin(self):
        app = create_app(Config("", "", data=self.data))
        async with TestClient(TestServer(app), headers={"Host": "127.0.0.1:4317"}) as browser:
            response = await browser.get("/")
            self.assertIn("Daily digest", await response.text())
            self.assertEqual((await browser.get("/dashboard.js")).status, 200)
            response = await browser.put("/api/settings", json=settings())
            self.assertEqual(response.status, 200)
            response = await browser.get("/api/state")
            self.assertEqual((await response.json())["settings"]["channel_ids"], [CHANNEL])
            response = await browser.post("/api/runs", headers={"Origin": "https://example.com"}, json={})
            self.assertEqual(response.status, 403)
