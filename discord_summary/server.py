import re
import sys

from aiohttp import web

from .config import ROOT, valid_id
from .jobs import BusyError, Jobs
from .outbox import Outbox
from .providers import ProviderError, check_credentials, list_channels, usage_today

DASHBOARD = ROOT / "dashboard"
RUN_ID = re.compile(r"[0-9a-f]{32}")
JOBS = web.AppKey("jobs", Jobs)


def create_app(config):
    hosts = {f"127.0.0.1:{config.port}", f"localhost:{config.port}"}
    if config.port == 80:
        hosts.update({"127.0.0.1", "localhost"})

    @web.middleware
    async def protect_local_dashboard(request, handler):
        origin = request.headers.get("Origin")
        if request.host not in hosts or (origin and origin not in {f"http://{host}" for host in hosts}):
            return web.json_response({"error": "Use the local dashboard address."}, status=403)
        try:
            response = await handler(request)
        except ValueError as error:
            response = web.json_response({"error": str(error)}, status=400)
        except BusyError as error:
            response = web.json_response({"error": str(error)}, status=409)
        except ProviderError as error:
            response = web.json_response({"error": str(error)}, status=502)
        response.headers.update({
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; style-src 'self'; img-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
        })
        return response

    app = web.Application(middlewares=[protect_local_dashboard], client_max_size=32 * 1024)
    jobs = app[JOBS] = Jobs(config)
    outbox = Outbox(jobs)
    app.cleanup_ctx.append(run_lifetime)

    async def index(request):
        return web.FileResponse(DASHBOARD / "index.html")

    async def assets(request):
        return web.FileResponse(DASHBOARD / request.match_info["file"])

    async def state(request):
        history = jobs.history()
        return web.json_response({
            "settings": jobs.settings(),
            "history": history,
            "usage": usage_today(config.data),
            "discord": {"traffic": jobs.traffic.snapshot(), **outbox.snapshot(history)},
        })

    async def settings(request):
        return web.json_response(jobs.save_settings(await json_object(request)))

    async def credentials(request):
        return web.json_response(await check_credentials(config, jobs.settings()["model"], traffic=jobs.traffic))

    async def channels(request):
        guild_id = request.query.get("guild_id")
        if not valid_id(guild_id):
            raise ValueError("Enter a Discord server ID.")
        return web.json_response(await list_channels(config.discord_token, guild_id, jobs.traffic))

    async def start(request):
        data = await json_object(request)
        outbox.ensure_idle()
        return web.json_response(jobs.start(data.get("date")), status=202)

    def get_run(request):
        run_id = request.match_info["run_id"]
        run = jobs.get(run_id) if RUN_ID.fullmatch(run_id) else None
        if run is None:
            raise web.HTTPNotFound()
        return run

    async def detail(request):
        return web.json_response(jobs.detail(get_run(request)))

    async def resume(request):
        outbox.ensure_idle()
        return web.json_response(jobs.resume(get_run(request)), status=202)

    async def pause(request):
        return web.json_response(await jobs.pause(get_run(request)))

    async def regenerate(request):
        outbox.ensure_idle()
        return web.json_response(jobs.regenerate(get_run(request)), status=202)

    async def preview(request):
        return web.json_response(outbox.preview(await json_object(request)))

    async def preview_image(request):
        image = outbox.preview_image(request.match_info["preview_id"])
        if image is None:
            raise web.HTTPNotFound()
        return web.Response(body=image, content_type="image/png")

    async def send(request):
        return web.json_response(await outbox.send(await json_object(request)), status=201)

    async def download(request):
        run = get_run(request)
        channel = request.match_info["channel_id"]
        kind = request.match_info["kind"]
        if channel not in run["channels"] or kind not in {"messages", "summary"}:
            raise web.HTTPNotFound()
        file = jobs.channel_file(run["id"], channel, kind)
        if not file.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(file, headers={
            "Content-Disposition": f'attachment; filename="{run["date"]}-{channel}-{kind}.json"',
        })

    app.add_routes([
        web.get("/", index),
        web.get("/{file:dashboard\\.js|dashboard\\.css|topic-map\\.js|outbox\\.js|history\\.js}", assets),
        web.get("/api/state", state),
        web.put("/api/settings", settings),
        web.post("/api/check", credentials),
        web.get("/api/channels", channels),
        web.post("/api/runs", start),
        web.get("/api/runs/{run_id}", detail),
        web.post("/api/runs/{run_id}/resume", resume),
        web.post("/api/runs/{run_id}/pause", pause),
        web.post("/api/runs/{run_id}/regenerate", regenerate),
        web.get("/api/runs/{run_id}/{channel_id}/{kind}.json", download),
        web.post("/api/discord/preview", preview),
        web.get("/api/discord/preview/{preview_id}/activity.png", preview_image),
        web.post("/api/discord/send", send),
    ])
    return app


async def json_object(request):
    if request.content_type != "application/json":
        raise ValueError("Expected an application/json request.")
    value = await request.json()
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object.")
    return value


async def run_lifetime(app):
    jobs = app[JOBS]
    jobs.data.mkdir(parents=True, exist_ok=True)
    with (jobs.data / ".dashboard.lock").open("a+b") as lock:
        if sys.platform == "win32":
            import msvcrt
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise RuntimeError("The dashboard already has this data directory open.") from None
        else:
            import fcntl
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise RuntimeError("The dashboard already has this data directory open.") from None
        jobs.recover()
        yield
        await jobs.close()
