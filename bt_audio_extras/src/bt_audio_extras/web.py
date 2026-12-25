"""Web server: the page shown through ingress and the API."""

import logging
import os
from pathlib import Path

from aiohttp import web

from .manager import ManagerClient
from .modules import Module, available
from .pulse import PulseError, address_of, list_speaker_sinks

logger = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
MODULES = web.AppKey("modules", list)


@web.middleware
async def _no_store(request: web.Request, handler):
    """An update must not be hidden by a cached page."""
    response = await handler(request)
    response.headers["Cache-Control"] = "no-store"
    return response


def create_app(options: dict, manager: ManagerClient | None = None) -> web.Application:
    manager = manager or ManagerClient(options.get("manager_host") or None)
    modules: list[Module] = [m(options, manager) for m in available() if options.get(m.name, True)]
    logger.info("Modules: %s", ", ".join(m.name for m in modules) or "none")

    async def index(request: web.Request) -> web.StreamResponse:
        return web.FileResponse(STATIC / "index.html")

    async def health(request: web.Request) -> web.Response:
        return web.json_response({"status": "ok"})

    async def info(request: web.Request) -> web.Response:
        """Version, modules, the manager in use and the connected speakers."""
        names = await manager.speaker_names()
        try:
            sinks, pulse = await list_speaker_sinks(), True
        except PulseError as e:
            logger.warning("PulseAudio: %s", e)
            sinks, pulse = [], False
        return web.json_response({
            "version": os.environ.get("BUILD_VERSION", "dev"),
            "modules": [m.name for m in modules],
            "pulseaudio": pulse,
            "manager": {"host": manager.host, "version": manager.version} if manager.host else None,
            "speakers": [
                {"sink": s, "address": address_of(s), "name": names.get(address_of(s), address_of(s))}
                for s in sinks
            ],
        })

    async def start_modules(app: web.Application) -> None:
        for module in modules:
            await module.start()

    async def stop_modules(app: web.Application) -> None:
        for module in modules:
            await module.stop()

    app = web.Application(middlewares=[_no_store])
    app[MODULES] = modules
    app.router.add_get("/", index)
    app.router.add_get("/api/health", health)
    app.router.add_get("/api/info", info)
    app.router.add_static("/static", STATIC)
    for module in modules:
        app.router.add_routes(module.routes())
    app.on_startup.append(start_modules)
    app.on_shutdown.append(stop_modules)
    return app
