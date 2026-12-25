"""Client for the Bluetooth Audio Manager's API.

The manager is optional: without it, speakers go by their address, and modules
that need it wait.
"""

import asyncio
import logging
import re

import aiohttp

logger = logging.getLogger(__name__)

PORT = 8099
# Hostnames of the known builds. Whichever runs is used, so changing from one
# to the other needs no setting here.
KNOWN_HOSTS = (
    "1b3a7c56-bluetooth-audio-manager",      # chrisch4n's fork
    "d4261985-bluetooth-audio-manager",      # scyto, stable
    "d4261985-bluetooth-audio-manager-dev",  # scyto, dev
)


# The last build of chrisch4n's fork that keeps its streams running by itself.
# Later ones leave that to this app, scyto's app never did it.
LAST_FORK_WITH_STREAM_HELPER = 42


class ManagerClient:
    TIMEOUT = 3.0
    ERRORS = (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError)

    def __init__(self, host: str | None = None, port: int = PORT):
        self._hosts = (host,) if host else KNOWN_HOSTS
        self._port = port
        self.host: str | None = None  # the one that answered last
        self.version: str | None = None

    async def _get(self, host: str, path: str) -> tuple[int, dict]:
        timeout = aiohttp.ClientTimeout(total=self.TIMEOUT)
        async with (aiohttp.ClientSession(timeout=timeout) as session,
                    session.get(f"http://{host}:{self._port}{path}") as response):
            data = await response.json()
            if not isinstance(data, dict):
                raise ValueError(f"{path}: unexpected answer")
            return response.status, data

    async def find(self) -> bool:
        """Look for a running manager; sets ``host`` and ``version``."""
        for host in sorted(self._hosts, key=lambda h: h != self.host):
            try:
                status, info = await self._get(host, "/api/info")
            except self.ERRORS as e:
                logger.debug("No Bluetooth Audio Manager at %s: %r", host, e)
                continue
            if status != 200:
                continue
            if host != self.host:
                logger.info("Using the Bluetooth Audio Manager at %s", host)
            self.host, self.version = host, info.get("version")
            return True
        if self.host:
            logger.warning("The Bluetooth Audio Manager at %s does not answer", self.host)
        self.host = self.version = None
        return False

    async def devices(self) -> list[dict]:
        """The speakers the manager knows, [] without it.

        Not for frequent use: the manager reads all of BlueZ's objects for it.
        """
        if not await self.find():
            return []
        try:
            _, data = await self._get(self.host, "/api/devices")
        except self.ERRORS as e:
            logger.warning("No list of speakers from the Bluetooth Audio Manager: %r", e)
            return []
        devices = data.get("devices")
        return [d for d in devices if isinstance(d, dict) and isinstance(d.get("address"), str)] \
            if isinstance(devices, list) else []

    async def speaker_names(self) -> dict[str, str]:
        """Address -> name of the speakers the manager knows, {} without it."""
        return {d["address"].upper(): d.get("name") or d["address"] for d in await self.devices()}

    async def watches_silence(self) -> bool | None:
        """Does the manager itself re-open silent streams?  None: unknown.

        chrisch4n's fork does and says so in its diagnostics; scyto's app has
        neither.
        """
        if self.host is None:
            return None
        try:
            status, data = await self._get(self.host, "/api/diagnostics/pulse-bluetooth")
        except aiohttp.ContentTypeError as e:
            return False if e.status == 404 else None  # aiohttp's own 404 is plain text
        except self.ERRORS:
            return None
        if status in (200, 404):
            return "silence_watch" in data
        return None

    def helps_streams(self) -> bool | None:
        """Does the manager itself keep its streams running?  None: unknown.

        It does not say so anywhere, hence the version ("2.1.0-cc.42").
        """
        if self.version is None:
            return None
        build = re.search(r"-cc\.(\d+)$", self.version)
        return bool(build) and int(build[1]) <= LAST_FORK_WITH_STREAM_HELPER
