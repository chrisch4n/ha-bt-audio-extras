"""Stream helper: keeps radio streams playing where MPD alone falls silent.

For each speaker's MPD:

- A radio server that closes the connection ends the "song", and MPD stops.
  With repeat on it opens the stream again at once. Repeat is only on while a
  live stream is the single entry of the queue: an announcement would start
  over and over.
- If the stream cannot be opened (internet down, station offline), MPD stops
  with an error, repeat or not. It is started again until it plays.
- Some connections stay open without any more data. MPD waits for ever and
  still says "play", but its position stands still. The stream is opened anew.

What the user stops or pauses stays that way: only a stop with an error counts.
"""

import asyncio
import collections
import logging
import time

from aiohttp import web

from ..manager import ManagerClient
from ..mpd import Connection, MPDClient, MPDError, MPDNotRunning, MPDRefused
from .speakers import SpeakerModule

logger = logging.getLogger(__name__)


class StallDetector:
    """Tells when MPD says "play" but its position stands still.

    Measured on 23.12.2026: the speaker falls silent within 0.2 s of the
    position. MPD could give up by itself (``low_speed_time`` of its curl
    input), but that also cancels a server that is slow to send the first byte,
    and after a nightly drop RADIO BOB! needed up to 4.8 s. Hence a short limit
    for a stream that was playing and a long one for a stream that is starting.
    """

    STALL_SECONDS = 3.0  # it was playing and stands still
    START_SECONDS = (15.0, 30.0, 60.0)  # opened, no sound yet; the last one repeats
    # A stream that keeps stalling is not opened every few seconds for hours
    MAX_QUICK = 5  # stalls answered after STALL_SECONDS within QUICK_WINDOW
    QUICK_WINDOW = 600.0  # seconds

    def __init__(self) -> None:
        self._last: tuple[float, float] | None = None  # (time, position)
        self._still_since = 0.0
        self._moving = False
        self._failed_starts = 0
        self._stalls: list[float] = []

    def check(self, position: float | None, now: float) -> float | None:
        """Seconds of standstill if the stream should be opened anew, else None.

        *position* is None while nothing plays.
        """
        if position is None:
            self._last = None
            self._failed_starts = 0
            return None
        if self._last is None or position < self._last[1]:
            # Just opened, next entry or a seek back: no progress seen yet
            self._last = (now, position)
            self._still_since = now
            self._moving = False
            return None
        gap, progress = now - self._last[0], position - self._last[1]
        self._last = (now, position)
        if progress > 0:
            self._moving = True
            self._failed_starts = 0
            # It may have stopped somewhere between the two checks
            self._still_since = now - max(0.0, gap - progress)
        still = now - self._still_since
        if still < self._limit(now):
            return None
        if self._moving:
            self._stalls.append(now)
        else:
            self._failed_starts += 1
        self._last = None
        return still

    def _limit(self, now: float) -> float:
        if not self._moving:
            return self.START_SECONDS[min(self._failed_starts, len(self.START_SECONDS) - 1)]
        self._stalls = [t for t in self._stalls if now - t < self.QUICK_WINDOW]
        if len(self._stalls) >= self.MAX_QUICK:
            return self.START_SECONDS[0]
        return self.STALL_SECONDS


class Helper:
    """Looks after the MPD of one speaker."""

    CHECK_INTERVAL = 2.0  # seconds; earlier when MPD reports a change
    # MPD does not say whether an entry is live. It counts as live once it has
    # played this long without a known length; announcements that come without
    # one are over by then.
    LIVE_SECONDS = 30.0
    # A server that keeps accepting and closing at once would be hammered
    MAX_ENDS = 5  # stream ends within ENDS_WINDOW; one more switches repeat off
    ENDS_WINDOW = 60.0  # seconds
    COOLDOWN = 600.0  # seconds repeat stays off then
    RETRY_DELAYS = (5, 10, 20, 60)  # seconds after a stop with an error; the last one repeats
    RECOVERED_SECONDS = 10.0  # played this long, the next error is a new one

    def __init__(self, name: str, host: str, port: int, record) -> None:
        self.name, self.host, self.port = name, host, port
        self._record = record  # record(kind, helper, level, message, **details)
        self.playback: str | None = None
        self.live = False  # a live stream is the only entry
        self._live_uri: str | None = None  # the last entry recognised as live
        self._repeat_ours = False  # a repeat mode the user set for a file or playlist stays
        self._last: tuple[str | None, float] | None = None  # song and position while playing
        self._ends: list[float] = []
        self._repeat_off_until = 0.0
        self._stall = StallDetector()
        self._attempts = 0
        self._next_try: float | None = None

    async def run(self) -> None:
        """Until cancelled; survives a restart of MPD."""
        loop = asyncio.get_running_loop()
        failing = False
        while True:
            try:
                async with MPDClient(self.host, self.port).connection() as mpd:
                    self._repeat_ours, self._last = False, None  # maybe another MPD
                    while True:
                        # The status last: it wins where both have the same key
                        status = await mpd.command("currentsong", "status")
                        await self.look(mpd, status, loop.time())
                        failing = False
                        await mpd.wait(self.CHECK_INTERVAL, "player", "playlist")
            except MPDNotRunning:
                pass  # speaker off or not connected
            except MPDError as e:
                refused = isinstance(e, MPDRefused) and not failing
                logger.log(logging.WARNING if refused else logging.DEBUG, "%s: MPD: %s", self.name, e)
                failing = True
            except Exception:
                logger.log(logging.DEBUG if failing else logging.ERROR,
                           "%s: stream helper failed", self.name, exc_info=True)
                failing = True
            self.playback, self.live = None, False
            await asyncio.sleep(self.CHECK_INTERVAL)

    async def look(self, mpd: Connection, status: dict[str, str], now: float) -> None:
        """One check. *status* holds the keys of "status" and "currentsong"."""
        self.playback = status.get("state")
        playing = self.playback == "play"
        elapsed = float(status.get("elapsed", 0))
        await self._keep_repeat(mpd, status, playing, elapsed, now)

        still = self._stall.check(elapsed if playing and "elapsed" in status else None, now)
        if still is not None:
            self._record("stalled", self, logging.WARNING,
                         "stream stalled (playing, but no progress for %.0f s), re-opening it",
                         seconds=round(still))
            self._last = None  # not an end of the stream
            await mpd.reopen()

        if self.playback == "stop" and "error" in status:
            await self._retry(mpd, status["error"], now)
            return
        self._next_try = None
        if not playing:
            self._attempts = 0
        elif self._attempts and elapsed >= self.RECOVERED_SECONDS:
            self._record("recovered", self, logging.INFO,
                         "playback recovered, attempts: %d", attempts=self._attempts)
            self._attempts = 0

    async def _keep_repeat(self, mpd: Connection, status: dict[str, str],
                           playing: bool, elapsed: float, now: float) -> None:
        uri, repeat = status.get("file"), status.get("repeat") == "1"
        if uri and playing:
            if float(status.get("duration", 0)) > 0:
                if uri == self._live_uri:
                    self._live_uri = None
            elif elapsed >= self.LIVE_SECONDS:
                self._live_uri = uri
        self.live = bool(uri) and uri == self._live_uri and status.get("playlistlength") == "1"

        song = status.get("songid")
        ended = (playing and repeat and self._repeat_ours and self._last is not None
                 and self._last[0] == song and elapsed < self._last[1])
        self._last = (song, elapsed) if playing else None

        if not self.live:
            if self._repeat_ours and repeat:
                await mpd.command("repeat 0")
                logger.info("%s: no live stream any more, repeat off", self.name)
            self._repeat_ours = False
        elif repeat:
            self._repeat_ours = True  # also after a restart of this app
            if ended:
                await self._count_end(mpd, now)
        elif not self._repeat_ours and now >= self._repeat_off_until:
            await mpd.command("repeat 1", "single 0")
            self._repeat_ours = True  # if the user switches it off now, it stays off
            logger.info("%s: live stream, repeat on", self.name)

    async def _count_end(self, mpd: Connection, now: float) -> None:
        self._ends = [t for t in self._ends if now - t < self.ENDS_WINDOW] + [now]
        if len(self._ends) <= self.MAX_ENDS:
            return
        self._record("ends_too_often", self, logging.WARNING,
                     "stream ended %d times within a minute, repeat off for 10 minutes "
                     "to spare the server", ends=len(self._ends))
        self._ends = []
        self._repeat_off_until = now + self.COOLDOWN
        self._repeat_ours = False
        await mpd.command("repeat 0")

    async def _retry(self, mpd: Connection, error: str, now: float) -> None:
        if self._next_try is None:
            delay = self.RETRY_DELAYS[min(self._attempts, len(self.RETRY_DELAYS) - 1)]
            self._next_try = now + delay
            if self._attempts == 0:
                self._record("error", self, logging.WARNING,
                             "playback stopped with an error (%s), trying again until it plays",
                             error=error)
        elif now >= self._next_try:
            self._attempts += 1
            self._next_try = None
            await mpd.command("clearerror", "play")


class StreamHelperModule(SpeakerModule):
    name = "stream_helper"
    label = "Stream helper"
    PATH = "/api/diagnostics/stream-helper"

    def __init__(self, options: dict, manager: ManagerClient):
        super().__init__(options, manager)
        self.events: collections.deque = collections.deque(maxlen=50)
        self._helpers: dict[str, tuple[Helper, asyncio.Task]] = {}  # address -> ...

    def routes(self) -> list[web.RouteDef]:
        return [web.get(self.PATH, self._status)]

    async def manager_does_it(self) -> bool | None:
        return self.manager.helps_streams()

    async def check(self) -> None:
        """Start and stop the helpers as the speakers come and go."""
        await self.ready()
        if self.state == "no_manager":
            return  # its MPDs may well go on playing, so the helpers do too
        for address in list(self._helpers):
            helper, _ = self._helpers[address]
            speaker = self.speakers.get(address)
            if speaker is None or (helper.host, helper.port) != (self._known[0], speaker["port"]):
                await self._drop(address)
            else:
                helper.name = speaker["name"]
        for address, speaker in self.speakers.items():
            if address not in self._helpers:
                helper = Helper(speaker["name"], self._known[0], speaker["port"], self._record)
                self._helpers[address] = helper, asyncio.create_task(helper.run())

    async def _drop(self, address: str) -> None:
        _, task = self._helpers.pop(address)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def stop(self) -> None:
        await super().stop()
        for address in list(self._helpers):
            await self._drop(address)

    def _record(self, kind: str, helper: Helper, level: int, message: str, **details) -> None:
        self.events.append({"ts": round(time.time(), 1), "kind": kind, "name": helper.name, **details})
        logger.log(level, "%s: " + message, helper.name, *details.values())

    async def _status(self, request: web.Request) -> web.Response:
        return web.json_response({
            "state": self.state,
            "speakers": sorted(
                ({"address": address, "name": h.name, "playback": h.playback, "live": h.live}
                 for address, (h, _) in self._helpers.items()), key=lambda s: s["name"]),
            "events": list(self.events),
        })
