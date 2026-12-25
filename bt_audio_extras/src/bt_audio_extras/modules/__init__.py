"""The functions of this app. Each is one module that can be switched off.

A module gets the app options, brings its own API routes and is stopped with
the app. To add one: write the class, list it in available(), and add its switch to
config.yaml and the translations.
"""

from aiohttp import web


class Module:
    name = ""  # also the name of its switch in the app options

    def __init__(self, options: dict):
        self.options = options

    def routes(self) -> list[web.RouteDef]:
        return []

    async def stop(self) -> None:
        """The app is shutting down."""


def available() -> list[type[Module]]:
    from .gap_monitor import GapMonitorModule

    return [GapMonitorModule]
