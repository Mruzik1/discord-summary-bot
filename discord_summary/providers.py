import asyncio
import json
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from io import BytesIO

import aiohttp
import discord

from .config import DEFAULT_MODEL
from .storage import read_json, write_json
from .traffic import ProviderError

GROQ_URL = "https://api.groq.com/openai/v1"
MAX_COMPLETION_TOKENS = 2200


class QuotaPause(ProviderError):
    pass


class IncompleteResponse(ProviderError):
    pass


@asynccontextmanager
async def discord_session(token, traffic=None):
    if not token:
        raise ProviderError("DISCORD_TOKEN is missing from .env.")
    try:
        async with discord.Client(max_ratelimit_timeout=30) as client:
            if traffic is not None:
                client.http.request = traffic.wrap(client.http.request)
            await asyncio.wait_for(client.login(token), timeout=60)
            yield client
    except discord.LoginFailure:
        raise ProviderError("Discord rejected DISCORD_TOKEN. Update .env and restart.") from None
    except discord.HTTPException as error:
        raise ProviderError(f"Discord returned HTTP {error.status}.") from None
    except (TimeoutError, OSError):
        raise ProviderError("Discord could not be reached.") from None


CHANNEL_TYPES = {
    discord.ChannelType.text,
    discord.ChannelType.news,
    discord.ChannelType.voice,
    discord.ChannelType.stage_voice,
    discord.ChannelType.news_thread,
    discord.ChannelType.public_thread,
    discord.ChannelType.private_thread,
}
CHANNEL_TYPE_IDS = {kind.value for kind in CHANNEL_TYPES}


async def list_channels(token, guild_id, traffic=None):
    async with discord_session(token, traffic) as client:
        guild = await client.fetch_guild(int(guild_id), with_counts=False)
        # The library's bulk converter raises if Discord returns any unrecognized channel type.
        channels = await client.http.get_all_guild_channels(guild.id)
        return {
            "guild": guild.name,
            "channels": sorted(
                ({"id": str(channel["id"]), "name": channel["name"]}
                 for channel in channels if channel["type"] in CHANNEL_TYPE_IDS),
                key=lambda channel: channel["name"].casefold(),
            ),
        }


async def fetch_channel(client, guild_id, channel_id):
    channel = await client.fetch_channel(int(channel_id))
    if str(getattr(getattr(channel, "guild", None), "id", "")) != guild_id:
        raise ProviderError("This channel does not belong to the configured server.")
    if channel.type not in CHANNEL_TYPES or not hasattr(channel, "history"):
        raise ProviderError("This channel does not have a supported message history. Select its threads individually.")
    return channel


async def author_details(channel, message, cache):
    author = message.author
    member = author if isinstance(author, discord.Member) else None
    if member is None and not message.webhook_id:
        if author.id not in cache:
            try:
                cache[author.id] = await channel.guild.fetch_member(author.id)
            except (discord.NotFound, discord.Forbidden):
                cache[author.id] = None
        member = cache[author.id]
    return {
        "id": str(author.id),
        "username": author.name,
        "nickname": member.nick if member else None,
        "display_name": (member or author).display_name,
        "bot": author.bot,
    }


async def collect_messages(channel, start, end, member_cache, checkpoint=None):
    messages = []
    before = discord.Object(discord.utils.time_snowflake(end + timedelta(milliseconds=1)))
    pages = sorted(checkpoint.glob("*.json")) if checkpoint else []
    for path in pages:
        page = read_json(path)
        messages.extend(page["messages"])
        if page["done"]:
            return list(reversed(messages))
        before = discord.Object(page["before"])
    page_number = len(pages)
    while True:
        batch = [message async for message in channel.history(limit=100, before=before, oldest_first=False)]
        if any(message.id >= before.id for message in batch):
            raise ProviderError("Discord returned an unexpected history cursor. Collection stopped.")
        page_messages = [
            await archive_message(channel, message, member_cache)
            for message in batch if start <= message.created_at < end
        ]
        cursor = min((message.id for message in batch), default=before.id)
        done = len(batch) < 100 or any(message.created_at < start for message in batch)
        if checkpoint:
            write_json(checkpoint / f"{page_number:08}.json", {
                "before": cursor, "done": done, "messages": page_messages,
            })
        messages.extend(page_messages)
        if done:
            break
        before = discord.Object(cursor)
        page_number += 1
    return list(reversed(messages))


async def archive_message(channel, message, member_cache):
    reference = message.reference
    return {
        "id": str(message.id),
        "author": await author_details(channel, message, member_cache),
        "created_at": message.created_at.isoformat(),
        "edited_at": message.edited_at.isoformat() if message.edited_at else None,
        "content": message.content,
        "type": message.type.name,
        "system_content": message.system_content if message.is_system() else None,
        "url": message.jump_url,
        "reply_to": {
            "message_id": str(reference.message_id) if reference.message_id else None,
            "channel_id": str(reference.channel_id),
        } if reference else None,
        "attachments": [attachment.to_dict() for attachment in message.attachments],
        "embeds": [embed.to_dict() for embed in message.embeds],
        "stickers": [{"id": str(sticker.id), "name": sticker.name} for sticker in message.stickers],
    }


async def post_message(client, channel, text, nonce, *, suppress_embeds=False, attachment=None, attachment_label=""):
    if not hasattr(channel, "send"):
        raise ProviderError("This Discord channel cannot receive messages.")
    mentions = discord.AllowedMentions.none()
    flags = discord.MessageFlags(suppress_embeds=suppress_embeds)
    with BytesIO(attachment or b"") as stream:
        options = {"file": discord.File(stream, filename="discord-activity.png", description=attachment_label)} if attachment else {}
        with discord.http.handle_message_parameters(
            content=text, nonce=nonce, allowed_mentions=mentions, flags=flags, **options
        ) as params:
            if params.files:
                payload = json.loads(params.multipart[0]["data"])
                payload["enforce_nonce"] = True
                params.multipart[0]["data"] = json.dumps(payload)
                params.multipart[1]["content_type"] = "image/png"
            else:
                params.payload["enforce_nonce"] = True
            message = await client.http.send_message(channel.id, params=params)
    return f"https://discord.com/channels/{channel.guild.id}/{channel.id}/{int(message['id'])}"


def usage_today(data, now=None):
    day = datetime.fromtimestamp(now if now is not None else time.time(), UTC).date().isoformat()
    entries = read_json(data / "usage" / f"{day}.json", [])
    return {
        "date": day,
        "requests": len(entries),
        "tokens": sum(entry["tokens"] for entry in entries),
    }


class Groq:
    def __init__(self, http, token, data, settings):
        self.http = http
        self.token = token
        self.data = data
        self.settings = settings

    def reserve(self, estimate):
        now = time.time()
        today = usage_today(self.data, now)
        if today["requests"] >= self.settings["daily_requests"]:
            raise QuotaPause("The configured Groq daily request budget is exhausted. Resume after the UTC day changes.")
        if today["tokens"] + estimate > self.settings["daily_tokens"]:
            raise QuotaPause("The configured Groq daily token budget is too low for the next chunk. Adjust it or resume on a new UTC day.")
        file = self.data / "usage" / f"{today['date']}.json"
        entries = read_json(file, [])
        entries.append({"at": now, "tokens": estimate, "estimated": True})
        write_json(file, entries)
        return file, entries

    async def complete(self, prompt, payload):
        for attempt in range(3):
            estimate = len(prompt.encode("utf-8")) + len(payload.encode("utf-8")) + MAX_COMPLETION_TOKENS + 128
            file, entries = self.reserve(estimate)
            status, retry_after, result = await groq_request(
                self.http, self.token, self.settings["model"], prompt, payload
            )
            total = result.get("usage", {}).get("total_tokens")
            if type(total) is int and total >= 0:
                entries[-1].update(tokens=total, estimated=False)
            elif status == 429:
                entries[-1].update(tokens=0, estimated=False)
            write_json(file, entries)
            if status == 429:
                if attempt < 2 and retry_after <= 65:
                    await asyncio.sleep(retry_after + 0.25)
                    continue
                raise QuotaPause("Groq rate limited this run. Resume after the provider's limit resets.")
            if status != 200:
                raise ProviderError(f"Groq returned HTTP {status} for {self.settings['model']}.")
            choice = next(iter(result.get("choices", [])), {})
            if choice.get("finish_reason") != "stop":
                raise IncompleteResponse("Groq did not finish its JSON response.")
            try:
                value = json.loads(choice["message"]["content"])
                if not isinstance(value, dict) or not isinstance(value.get("topics"), list):
                    raise ValueError
                return value["topics"]
            except (KeyError, TypeError, ValueError):
                raise IncompleteResponse("Groq returned invalid topic JSON.") from None


async def groq_request(http, token, model, prompt, payload, check=False):
    if not token:
        raise ProviderError("GROQ_TOKEN is missing from .env.")
    headers = {"Authorization": f"Bearer {token}"}
    body = {
        "model": model,
        "messages": [{"role": "system", "content": prompt}, {"role": "user", "content": payload}],
        "max_completion_tokens": 64 if check else MAX_COMPLETION_TOKENS,
        "response_format": {"type": "json_object"},
        "temperature": 0.2,
    }
    if model.startswith("openai/gpt-oss-"):
        body["reasoning_effort"] = "low"
    try:
        async with http.post(f"{GROQ_URL}/chat/completions", headers=headers, json=body, allow_redirects=False) as response:
            try:
                retry_after = max(0, float(response.headers.get("retry-after", "5")))
            except ValueError:
                retry_after = 5
            if response.status != 200:
                return response.status, retry_after, {}
            return response.status, retry_after, await response.json()
    except (aiohttp.ClientError, TimeoutError, ValueError):
        raise ProviderError("Groq could not be reached or sent an invalid response.") from None


async def check_credentials(config, model=DEFAULT_MODEL, completion=False, traffic=None):
    async def check_discord():
        try:
            async with discord_session(config.discord_token, traffic):
                return {"ok": True, "message": "Authenticated with discord.py-self."}
        except ProviderError as error:
            return {"ok": False, "message": str(error)}
        except Exception as error:
            return {"ok": False, "message": f"Discord login failed ({type(error).__name__})."}

    async def check_groq():
        if not config.groq_token:
            return {"ok": False, "message": "GROQ_TOKEN is missing from .env."}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as http:
                if completion:
                    status, _, result = await groq_request(
                        http, config.groq_token, model, "Return a JSON object with an empty topics array.",
                        "Credential check.", check=True,
                    )
                    ok = status == 200 and bool(result.get("choices"))
                else:
                    headers = {"Authorization": f"Bearer {config.groq_token}"}
                    async with http.get(f"{GROQ_URL}/models", headers=headers, allow_redirects=False) as response:
                        status = response.status
                        ok = status == 200 and any(item["id"] == model for item in (await response.json())["data"])
            if ok:
                return {"ok": True, "message": "Test completion succeeded." if completion else "Key and model verified."}
            return {"ok": False, "message": f"Groq HTTP {status}. Check the configured key and model ({model})."}
        except (ProviderError, aiohttp.ClientError, TimeoutError, ValueError):
            return {"ok": False, "message": "Groq credential check could not reach the API."}

    discord_status, groq_status = await asyncio.gather(check_discord(), check_groq())
    return {"Discord": discord_status, "Groq": groq_status}
