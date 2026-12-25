import argparse
import asyncio

from aiohttp import web

from .config import Config
from .providers import check_credentials
from .server import create_app


def main():
    parser = argparse.ArgumentParser(description="Discord summary dashboard")
    parser.add_argument("--check-tokens", action="store_true", help="Test both APIs without reading chat")
    args = parser.parse_args()
    config = Config.load()
    if args.check_tokens:
        statuses = asyncio.run(check_credentials(config, completion=True))
        for name, result in statuses.items():
            print(f"{name}: {result['message']}")
        return 0 if all(result["ok"] for result in statuses.values()) else 1
    web.run_app(create_app(config), host="127.0.0.1", port=config.port, access_log=None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
