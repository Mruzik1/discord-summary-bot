import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

from discord_summary.activity_image import activity_card
from discord_summary.config import Config, DEFAULTS, day_window
from discord_summary.digest import digest_parts, message_size
from discord_summary.jobs import BusyError, Jobs
from discord_summary.outbox import Outbox
from discord_summary.providers import QuotaPause, collect_messages, list_channels, post_message
from discord_summary.server import create_app
from discord_summary.summarize import CHUNK_BYTES, EXTRACT, Summarizer, batch_rows, compact, transcript
from discord_summary.traffic import DiscordPause, DiscordTraffic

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
        async def login(*args):
            yield client

        with patch("discord_summary.providers.discord_session", login):
            results = await list_channels("test", GUILD)
        http.get_all_guild_channels.assert_awaited_once_with(int(GUILD))
        self.assertEqual(results, {
            "guild": "Test server",
            "channels": [{"id": "3", "name": "alpha"}, {"id": "1", "name": "zeta"}],
        })

    async def test_history_resumes_at_page_boundary_and_preserves_cutoff_and_nickname(self):
        start = datetime(2026, 12, 24, 0, tzinfo=UTC)
        end = start + timedelta(days=1)
        lookup_count = 0
        requests = []
        block_second_page = True

        async def member_lookup(author_id):
            nonlocal lookup_count
            lookup_count += 1
            return SimpleNamespace(nick="Ada", display_name="Ada")

        async def history(*, limit, before, oldest_first):
            self.assertEqual(limit, 100)
            self.assertFalse(oldest_first)
            requests.append(before.id)
            if len(requests) == 2 and block_second_page:
                raise DiscordPause("Paused")
            indexes = [index for index in range(132, -2, -1) if int(GUILD) + index < before.id]
            for index in indexes[:limit]:
                created_at = end if index == 132 else start + timedelta(minutes=index)
                yield SimpleNamespace(
                    id=int(GUILD) + index, created_at=created_at, edited_at=None, content="text",
                    author=SimpleNamespace(id=12, name="ada-l", display_name="Ada L.", bot=False),
                    webhook_id=None, type=SimpleNamespace(name="default"), is_system=lambda: False,
                    reference=None, jump_url="https://discord.com/channels/1/2/3",
                    attachments=[], embeds=[], stickers=[],
                )

        channel = SimpleNamespace(history=history, guild=SimpleNamespace(fetch_member=member_lookup))
        members = {}
        checkpoint = self.data / "collection"
        with self.assertRaises(DiscordPause):
            await collect_messages(channel, start, end, members, checkpoint)
        block_second_page = False
        result = await collect_messages(channel, start, end, members, checkpoint)
        self.assertEqual(requests[1], requests[2])
        self.assertEqual(len(result), 132)
        self.assertEqual(result[0]["id"], GUILD)
        self.assertEqual(result[-1]["author"]["nickname"], "Ada")
        self.assertEqual(lookup_count, 1)

    async def test_long_transcript_retains_content_and_source_links_on_merge(self):
        text = ('🍀"\\\n' * 1700)
        original = [message(1, text), message(2)]
        rows = list(transcript([{**item, "speaker": "[[person:a]]", "nickname": "Ada"} for item in original]))
        self.assertEqual("".join(row["text"] for row in rows if row["m"] == 1), text)
        self.assertTrue(all(len(compact(batch).encode()) <= CHUNK_BYTES for batch in batch_rows(rows)))
        calls = []

        async def complete(prompt, payload):
            rows = json.loads(payload)
            calls.append(prompt)
            if prompt == EXTRACT:
                return [{"language": "en", "title": "Deploy", "summary": "The team agreed on Friday.",
                         "speakers": ["[[person:a]]", 999], "references": [row["m"] for row in rows] + [999]}]
            return [{"language": "en", "title": "Friday deploy", "summary": "The team picked Friday.",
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
        async def login(*args):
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
        with patch("discord_summary.jobs.discord_session", side_effect=AssertionError("Fetched twice")):
            regenerated = jobs.regenerate(result)
            await jobs.active
        self.assertEqual(jobs.get(regenerated["id"])["source_run_id"], run["id"])
        self.assertEqual(jobs.get(regenerated["id"])["status"], "complete")

    async def test_participant_labels_resolve_to_one_name_across_all_fields(self):
        original = [message(1), message(2)]
        original[1]["author"] = {"id": CHANNEL, "display_name": "Lin Global", "nickname": "Lina"}
        groq = SimpleNamespace(settings={"model": DEFAULTS["model"]}, complete=AsyncMock(return_value=[{
            "language": "sk", "title": "Nasadenie 23",
            "summary": "[[person:a]] to skontrolovala a [[person:b]] súhlasila. Používateľ 99 reagoval.",
            "decisions": ["[[person:b]] súhlasila."], "next_steps": ["[[person:a]] spustí test o 14:00."],
            "open_questions": [], "speakers": [], "references": [1, 2],
        }]))
        archive = {"messages": original, "timezone": "Europe/Bratislava"}
        result = await Summarizer(groq, self.data).summarize(archive, lambda _: None)
        topic = result["topics"][0]
        self.assertEqual(result["languages"], ["sk"])
        self.assertEqual(topic["title"], "Nasadenie 23")
        self.assertEqual(topic["summary"], "Ada to skontrolovala a Lina súhlasila. Niekto reagoval.")
        self.assertEqual(topic["decisions"], ["Lina súhlasila."])
        self.assertEqual(topic["next_steps"], ["Ada spustí test o 14:00."])
        self.assertEqual([person["display_name"] for person in topic["participants"]], ["Ada", "Lina"])
        self.assertEqual(topic["references"][1]["author"], "Lina")
        self.assertEqual(topic["labels"]["participants"], "Účastníci")

    async def test_merge_preserves_separate_original_languages(self):
        topics = [
            {"language": language, "title": title, "summary": text, "speakers": ["[[person:a]]"],
             "references": [index + 1], "decisions": [], "next_steps": [], "open_questions": []}
            for index, (language, title, text) in enumerate([
                ("sk", "Nasadenie", "Zmenu nasadíme v piatok."), ("cs", "Nasazení", "Změnu nasadíme v pátek."),
            ])
        ]
        groq = SimpleNamespace(settings={"model": DEFAULTS["model"]}, complete=AsyncMock(return_value=[{
            "language": "en", "title": "Deploy", "summary": "Deployment on Friday", "inputs": [0, 1],
        }]))
        summarizer = Summarizer(groq, self.data)
        self.assertEqual(await summarizer.merge([{"id": 0}, {"id": 1}], topics), topics)

    async def test_discord_traffic_honors_server_hold_across_clients(self):
        route = SimpleNamespace(method="GET", path="/channels/{channel_id}/messages")
        request = AsyncMock(side_effect=[[], discord.RateLimited(45)])
        traffic = DiscordTraffic(self.data, interval=0)
        paced = traffic.wrap(request)
        await paced(route)
        with self.assertRaises(DiscordPause):
            await paced(route)
        other_client = DiscordTraffic(self.data, interval=0)
        with self.assertRaises(DiscordPause):
            await other_client.wrap(request)(route)
        self.assertEqual(request.await_count, 2)
        self.assertEqual(other_client.snapshot()["history_pages"], 1)
        self.assertEqual(other_client.snapshot()["errors"], 1)

    async def test_outbox_requires_preview_and_does_not_repeat_a_send(self):
        jobs = Jobs(Config("test", "test", data=self.data))
        jobs.save_settings(settings())
        outbox = Outbox(jobs)
        with self.assertRaises(ValueError):
            await outbox.send({"id": "arbitrary", "part": 0})
        with self.assertRaises(ValueError):
            outbox.preview({"kind": "message", "destination": GUILD, "text": "Hi"})

        payload = {"kind": "message", "destination": CHANNEL, "text": "Hi"}
        preview = outbox.preview(payload)
        self.assertFalse(outbox.data.exists())

        @asynccontextmanager
        async def login(*args):
            yield object()

        with patch("discord_summary.outbox.discord_session", login), \
                patch("discord_summary.outbox.fetch_channel", return_value=SimpleNamespace(name="general")), \
                patch("discord_summary.outbox.post_message", return_value=message(1)["url"]) as sent:
            command = {"id": preview["id"], "part": 0}
            receipt = await outbox.send(command)
            self.assertEqual(receipt["status"], "sent")
            self.assertEqual(await outbox.send(command), receipt)
            second = outbox.preview(payload)
            with self.assertRaises(BusyError):
                await outbox.send({"id": second["id"], "part": 0})
            sent.assert_awaited_once()

    async def test_post_disables_mentions_and_enforces_nonce(self):
        http = SimpleNamespace(send_message=AsyncMock(return_value={"id": "42"}))
        channel = SimpleNamespace(id=2, guild=SimpleNamespace(id=1), send=AsyncMock())
        url = await post_message(SimpleNamespace(http=http), channel, "@everyone Hi", "preview1")
        params = http.send_message.await_args.kwargs["params"].payload
        self.assertEqual(url, "https://discord.com/channels/1/2/42")
        self.assertEqual(params["allowed_mentions"]["parse"], [])
        self.assertEqual(params["nonce"], "preview1")
        self.assertTrue(params["enforce_nonce"])

    def test_digest_preview_splits_long_topics_with_references(self):
        reference = {**message(1), "author": "Ada"}
        digest = {"channel_name": "general", "date": "2026-12-24", "timezone": "Europe/Bratislava",
                  "languages": ["sk"], "topics": [{
            "language": "sk", "title": "Nasadenie", "summary": "🍀" * 2900, "references": [reference],
            "participants": [{"display_name": "Ada"}], "decisions": ["Go"],
        }]}
        parts = digest_parts(digest)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(message_size(part) <= 2000 for part in parts))
        self.assertEqual("".join(parts).count("🍀"), 2900)
        self.assertIn(f"[Ada · 12:50]({reference['url']})", parts[-1])
        self.assertIn("### Nasadenie · pokračovanie", parts[-1])
        self.assertIn("**Účastníci**\n- **Ada**", parts[-1])

    def test_digest_keeps_a_topic_together_when_it_fits_a_message(self):
        topics = [
            {"title": name, "summary": word * 340, "references": [],
             "participants": [{"display_name": name}], "decisions": ["Go"]}
            for name, word in [("First", "four"), ("Second", "five")]
        ]
        parts = digest_parts({"channel_name": "general", "date": "2026-12-24", "topics": topics})
        self.assertEqual(len(parts), 2)
        self.assertIn("### First", parts[0])
        self.assertNotIn("### Second", parts[0])
        self.assertIn("### Second", parts[1])
        self.assertNotIn("continued", "".join(parts))

    def test_digest_shares_representative_links_without_changing_full_references(self):
        refs = [{"url": message(index)["url"], "author": "Ada", "created_at": message(index)["created_at"]}
                for index in range(1, 21)]
        digest = {"channel_name": "general", "date": "2026-12-24", "languages": ["sk"], "topics": [{
            "language": "sk", "title": "Nasadenie", "summary": "Nasadíme v piatok.",
            "references": refs, "participants": [{"display_name": "Ada"}],
        }]}
        parts = digest_parts(digest)
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0].count("](https://discord.com/channels/"), 6)
        self.assertIn("+14 ďalších v prehľade", parts[0])
        self.assertIn(refs[0]["url"], parts[0])
        self.assertIn(refs[-1]["url"], parts[0])
        self.assertEqual(len(digest["topics"][0]["references"]), 20)

    async def test_activity_png_and_discord_multipart_keep_nonce_and_suppress_embeds(self):
        summary = {
            "channel_name": "skúšky", "date": "2026-12-24", "timezone": "Europe/Bratislava", "languages": ["sk"],
            "stats": {"message_count": 8, "participant_count": 2, "hourly_messages": [8] + [0] * 23},
            "topics": [{}],
        }
        png = activity_card(summary)
        with Image.open(BytesIO(png)) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.size, (1000, 510))
        channel = SimpleNamespace(id=2, guild=SimpleNamespace(id=1), send=AsyncMock())
        http = SimpleNamespace(send_message=AsyncMock(return_value={"id": "42"}))
        await post_message(SimpleNamespace(http=http), channel, "Súhrn", "preview1",
                           suppress_embeds=True, attachment=png, attachment_label="Aktivita podľa hodín")
        multipart = http.send_message.await_args.kwargs["params"].multipart
        payload = json.loads(multipart[0]["data"])
        self.assertTrue(payload["enforce_nonce"])
        self.assertEqual(payload["nonce"], "preview1")
        self.assertEqual(payload["flags"] & 4, 4)
        self.assertEqual(payload["allowed_mentions"]["parse"], [])
        self.assertEqual(payload["attachments"][0]["description"], "Aktivita podľa hodín")
        self.assertEqual(multipart[1]["content_type"], "image/png")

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
