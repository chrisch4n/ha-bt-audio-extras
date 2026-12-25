"""The functions of this app. Each is one module that can be switched off.

A module gets the app options and the manager's client, brings its own API
routes and is started and stopped with the app. To add one: write the class,
list it in available(), and add its switch to config.yaml and the translations.
"""

from aiohttp import web

from ..manager import ManagerClient


class Module:
    name = ""  # also the name of its switch in the app options

    def __init__(self, options: dict, manager: ManagerClient):
        self.options = options
        self.manager = manager

    def routes(self) -> list[web.RouteDef]:
        return []

    async def start(self) -> None:
        """The app has started; background tasks begin here."""

    async def stop(self) -> None:
        """The app is shutting down."""


def available() -> list[type[Module]]:
    from .gap_monitor import GapMonitorModule
    from .silence_watch import SilenceWatchModule
    from .stream_helper import StreamHelperModule

    return [GapMonitorModule, SilenceWatchModule, StreamHelperModule]
