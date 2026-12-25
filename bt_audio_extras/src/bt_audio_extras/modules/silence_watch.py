"""Silence watch: re-opens the stream of a speaker that plays only silence.

Test on 25.11.2026: a stream muted in PulseAudio left its speaker silent for
five minutes while MPD and Home Assistant showed "playing" with a running
position. So every CHECK_INTERVAL this module records one second of each
playing speaker's sink monitor. No sample louder than PEAK_MAX, CHECKS times
in a row, is a silence that radio never has: the stream is unmuted, stopped
and started, at most once per REOPEN_COOLDOWN.
"""

import asyncio
import collections
import logging
import time

from aiohttp import web

from ..manager import ManagerClient
from ..mpd import MPDClient, MPDError, MPDNotRunning
from ..pulse import RATE, PulseError, parec_command, sink_of, unmute_player
from .speakers import SpeakerModule

logger = logging.getLogger(__name__)


def peak_of(data: bytes) -> int:
    """Largest absolute sample of s16le mono *data* (0 = digital silence)."""
    samples = memoryview(data[:len(data) // 2 * 2]).cast("h")
    return max(max(samples), -min(samples)) if samples else 0


async def monitor_peak(sink: str, seconds: float, timeout: float = 5.0) -> int | None:
    """Record *seconds* of *sink*'s monitor; its peak, or None if unreadable."""
    want = int(RATE * seconds) * 2
    try:
        proc = await asyncio.create_subprocess_exec(
            *parec_command(sink, "bt-audio-extras-silence-watch", latency_ms=50),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError as e:
        logger.debug("parec: %s", e)
        return None
    try:
        async with asyncio.timeout(timeout):
            return peak_of(await proc.stdout.readexactly(want))
    except (asyncio.IncompleteReadError, TimeoutError):
        return None  # speaker gone or its output stalled: no verdict
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()


class SilenceWatchModule(SpeakerModule):
    name = "silence_watch"
    label = "Silence watch"
    PATH = "/api/diagnostics/silence-watch"

    SAMPLE_SECONDS = 1.0  # recorded per speaker and round
    PEAK_MAX = 64  # still counts as silence, about -54 dBFS: "silent" MP3s decode to faint noise
    CHECKS = 2  # silent rounds in a row before acting
    REOPEN_COOLDOWN = 120.0  # seconds between two re-opens of the same speaker

    def __init__(self, options: dict, manager: ManagerClient):
        super().__init__(options, manager)
        # A speaker also has: peak, playback
        self.silent: dict[str, dict] = {}  # address -> since, checks, reopened_at
        self.events: collections.deque = collections.deque(maxlen=50)
        self._reopened_at: dict[str, float] = {}  # monotonic

    def routes(self) -> list[web.RouteDef]:
        return [web.get(self.PATH, self._status)]

    async def manager_does_it(self) -> bool | None:
        return await self.manager.watches_silence()

    async def check(self) -> None:
        """One round over all speakers, one after the other."""
        ready = await self.ready()
        self.silent = {a: entry for a, entry in self.silent.items() if a in self.speakers}
        if ready:
            for address, speaker in list(self.speakers.items()):
                await self._check_speaker(address, speaker)

    async def _check_speaker(self, address: str, speaker: dict) -> None:
        mpd = MPDClient(self._known[0], speaker["port"])
        try:
            status = await mpd.status()
        except MPDNotRunning:
            speaker.update(playback=None, peak=None)
            self.silent.pop(address, None)
            return
        except MPDError as e:
            logger.debug("%s: %s", speaker["name"], e)
            speaker.update(playback=None, peak=None)
            return  # no verdict: keep whatever was counted
        playback = status.get("state")
        if playback != "play" or status.get("volume") == "0":
            speaker.update(playback=playback, peak=None)
            self.silent.pop(address, None)  # quiet on purpose
            return
        peak = await monitor_peak(sink_of(address), self.SAMPLE_SECONDS)
        speaker.update(playback=playback, peak=peak)
        if peak is None:
            return
        now = time.time()
        if peak > self.PEAK_MAX:
            entry = self.silent.pop(address, None)
            if entry and entry["checks"] >= self.CHECKS:
                self._record("sound_back", address, now - entry["since"])
            return
        entry = self.silent.setdefault(address, {"since": now, "checks": 0, "reopened_at": None})
        entry["checks"] += 1
        if entry["checks"] < self.CHECKS:
            return
        if entry["checks"] == self.CHECKS:
            self._record("silent", address, now - entry["since"])
        last = self._reopened_at.get(address)
        if last is not None and time.monotonic() - last < self.REOPEN_COOLDOWN:
            return
        self._reopened_at[address] = time.monotonic()
        try:
            if await unmute_player(address):
                logger.warning("The stream of %s was muted in PulseAudio, unmuted it", speaker["name"])
        except PulseError as e:
            logger.warning("Could not check whether the stream of %s is muted: %s", speaker["name"], e)
        try:
            if await mpd.reopen():
                entry["reopened_at"] = now
                self._record("reopened", address, now - entry["since"])
        except MPDError as e:
            logger.warning("Could not re-open the stream of %s: %s", speaker["name"], e)

    def _record(self, kind: str, address: str, seconds: float) -> None:
        name = self.speakers[address]["name"]
        self.events.append({"ts": round(time.time(), 1), "kind": kind, "address": address,
                            "name": name, "seconds": round(seconds)})
        logger.warning({
            "silent": "%s plays digital silence for about %.0f s while MPD is playing",
            "reopened": "Re-opened the stream of %s after about %.0f s of silence",
            "sound_back": "Sound is back on %s after about %.0f s of silence",
        }[kind], name, seconds)

    async def _status(self, request: web.Request) -> web.Response:
        """State of the watch; ``silent_speakers`` has the same fields as in the fork."""
        now = time.time()
        return web.json_response({
            "state": self.state,
            "peak_max": self.PEAK_MAX,
            "speakers": [
                {"address": address, "name": s["name"], "playback": s.get("playback"), "peak": s.get("peak")}
                for address, s in sorted(self.speakers.items(), key=lambda item: item[1]["name"])
            ],
            "silent_speakers": [
                {"address": address, "sink": sink_of(address), "since": round(entry["since"], 1),
                 "seconds": round(now - entry["since"]), "reopened_at": entry["reopened_at"]}
                for address, entry in sorted(self.silent.items()) if entry["checks"] >= self.CHECKS
            ],
            "events": list(self.events),
        })
