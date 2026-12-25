import asyncio
import math
import time
from datetime import UTC, datetime

import discord

from .storage import read_json, write_json


class ProviderError(Exception):
    pass


class DiscordPause(ProviderError):
    pass


class DiscordTraffic:
    """Space Discord REST operations across all dashboard features."""

    def __init__(self, data, interval=2.5):
        self.path = data / "discord" / "traffic.json"
        self.interval = interval
        self.lock = asyncio.Lock()
        self.next_request = 0

    def snapshot(self):
        now = time.time()
        saved = read_json(self.path, {})
        day = datetime.fromtimestamp(now, UTC).date().isoformat()
        today = saved if saved.get("date") == day else {}
        return {
            "date": day,
            "reads": today.get("reads", 0),
            "writes": today.get("writes", 0),
            "errors": today.get("errors", 0),
            "history_pages": today.get("history_pages", 0),
            "minimum_interval": self.interval,
            "blocked_until": saved.get("blocked_until", 0),
            "reason": saved.get("reason", "") if saved.get("blocked_until", 0) > now else "",
        }

    def wrap(self, request):
        async def paced(route, **kwargs):
            async with self.lock:
                status = self.snapshot()
                if status["reason"]:
                    remaining = math.ceil(status["blocked_until"] - time.time())
                    raise DiscordPause(f"{status['reason']} Try again in about {max(1, remaining)} seconds.")
                await asyncio.sleep(max(0, self.next_request - time.monotonic()))
                counter = "reads" if route.method == "GET" else "writes"
                try:
                    async with asyncio.timeout(50):
                        result = await request(route, **kwargs)
                    if route.method == "GET" and route.path == "/channels/{channel_id}/messages":
                        status["history_pages"] += 1
                    return result
                except discord.CaptchaRequired:
                    self.hold(status, 900, "Discord requested account verification. Check Discord before retrying.")
                except discord.RateLimited as error:
                    self.hold(status, error.retry_after, "Discord rate limited the dashboard.")
                except discord.HTTPException as error:
                    if error.status == 429:
                        try:
                            retry_after = float(error.response.headers.get("Retry-After", "60"))
                        except (TypeError, ValueError):
                            retry_after = 60
                        self.hold(status, retry_after, "Discord rate limited the dashboard.")
                    status["errors"] += 1
                    raise
                except TimeoutError:
                    self.hold(status, 60, "A Discord request timed out. Check Discord for any unconfirmed send.")
                except Exception:
                    status["errors"] += 1
                    raise
                finally:
                    status[counter] += 1
                    self.next_request = time.monotonic() + self.interval
                    write_json(self.path, status)
        return paced

    @staticmethod
    def hold(status, seconds, reason):
        delay = max(30, math.ceil(seconds)) if math.isfinite(seconds) else 60
        status.update(errors=status["errors"] + 1, blocked_until=time.time() + delay, reason=reason)
        raise DiscordPause(f"{reason} Dashboard paused for {delay} seconds.") from None
