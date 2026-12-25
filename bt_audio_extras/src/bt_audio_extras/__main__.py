"""Entry point: read the options, start the enabled modules and the web server."""

import json
import logging
from pathlib import Path

from aiohttp import web

from .web import create_app

OPTIONS = Path("/data/options.json")
PORT = 8099


def load_options(path: Path = OPTIONS) -> dict:
    """The app options as the Supervisor wrote them ({} outside Home Assistant)."""
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def main() -> None:
    options = load_options()
    logging.basicConfig(
        level=str(options.get("log_level", "info")).upper(),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    web.run_app(create_app(options), port=PORT, access_log=None, print=None)


if __name__ == "__main__":
    main()
