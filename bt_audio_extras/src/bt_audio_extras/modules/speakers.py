"""Common part of the modules that look after the speakers' MPDs."""

import asyncio
import logging
import time

from ..manager import ManagerClient
from . import Module

logger = logging.getLogger(__name__)


class SpeakerModule(Module):
    """Calls check() every CHECK_INTERVAL; ready() tells it whether to act.

    chrisch4n's manager fork has, or had, these functions built in. While the
    manager in use has one, the module stands by, so that never two of them act.
    """

    label = ""  # for the log
    CHECK_INTERVAL = 15.0  # seconds between two rounds
    REREAD_SPEAKERS = 3600.0  # seconds; earlier when the manager was away or updated

    def __init__(self, options: dict, manager: ManagerClient):
        super().__init__(options, manager)
        self.state = "starting"  # active, standby (the manager does it), no_manager
        self.speakers: dict[str, dict] = {}  # address -> name, port and what the module adds
        self._known: tuple | None = None  # host and version the speakers were read from
        self._reread_at = 0.0  # monotonic
        self._task: asyncio.Task | None = None

    async def check(self) -> None:
        """One round."""
        raise NotImplementedError

    async def manager_does_it(self) -> bool | None:
        """Does the manager in use have this function itself?  None: unknown."""
        raise NotImplementedError

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            try:
                await self.check()
            except Exception:
                logger.exception("%s: this round failed", self.label)
            await asyncio.sleep(self.CHECK_INTERVAL)

    async def ready(self) -> bool:
        """Is it this module's turn?  Keeps the list of speakers up to date."""
        if not await self.manager.find():
            self._stand_by("no_manager")
            return False
        manager = (self.manager.host, self.manager.version)
        if manager == self._known and time.monotonic() < self._reread_at:
            return self.state == "active"
        by_manager = await self.manager_does_it()
        if by_manager is None:
            # Better nobody for a moment than two; asked again next round.
            self._stand_by("no_manager")
            return False
        if by_manager:
            self._stand_by("standby")
        else:
            known, self.speakers = self.speakers, {}
            for device in await self.manager.devices():
                if device.get("mpd_enabled") and isinstance(device.get("mpd_port"), int):
                    address = device["address"].upper()
                    self.speakers[address] = {**known.get(address, {}), "port": device["mpd_port"],
                                              "name": device.get("name") or address}
            self._set_state("active")
        self._known = manager
        self._reread_at = time.monotonic() + (self.REREAD_SPEAKERS if by_manager or self.speakers else 60)
        return not by_manager

    def _stand_by(self, state: str) -> None:
        self._known = None
        self.speakers = {}
        self._set_state(state)

    def _set_state(self, state: str) -> None:
        if state != self.state:
            logger.info("%s: %s", self.label, {
                "active": "watching " + ", ".join(s["name"] for s in self.speakers.values()),
                "standby": "standing by, the Bluetooth Audio Manager does this itself",
                "no_manager": "waiting for the Bluetooth Audio Manager",
            }[state])
        self.state = state
