"""Client for the Bluetooth Audio Manager's API.

The manager is optional: without it, speakers go by their address.
"""

import asyncio
import logging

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


class ManagerClient:
    TIMEOUT = 3.0

    def __init__(self, host: str | None = None, port: int = PORT):
        self._hosts = (host,) if host else KNOWN_HOSTS
        self._port = port
        self.host: str | None = None  # the one that answered last
        self.version: str | None = None

    async def _get(self, session: aiohttp.ClientSession, host: str, path: str) -> dict:
        async with session.get(f"http://{host}:{self._port}{path}") as response:
            response.raise_for_status()
            data = await response.json()
            if not isinstance(data, dict):
                raise ValueError(f"{path}: unexpected answer")
            return data

    async def speaker_names(self) -> dict[str, str]:
        """Address -> name of the speakers the manager knows, {} without it."""
        order = sorted(self._hosts, key=lambda h: h != self.host)
        timeout = aiohttp.ClientTimeout(total=self.TIMEOUT)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for host in order:
                try:
                    info = await self._get(session, host, "/api/info")
                    devices = (await self._get(session, host, "/api/devices"))["devices"]
                    names = {d["address"].upper(): d.get("name") or d["address"] for d in devices}
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError,
                        ValueError, KeyError, TypeError, AttributeError) as e:
                    logger.debug("No Bluetooth Audio Manager at %s: %r", host, e)
                    continue
                if host != self.host:
                    logger.info("Using the Bluetooth Audio Manager at %s", host)
                self.host, self.version = host, info.get("version")
                return names
        if self.host:
            logger.warning("The Bluetooth Audio Manager at %s does not answer", self.host)
        self.host = self.version = None
        return {}
