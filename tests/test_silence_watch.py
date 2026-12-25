"""Silence watch: a speaker that plays according to MPD but outputs only silence."""

import asyncio
import json
import time
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, TestServer

from bt_audio_extras.manager import ManagerClient
from bt_audio_extras.modules import silence_watch
from bt_audio_extras.modules.silence_watch import SilenceWatchModule, monitor_peak, peak_of
from bt_audio_extras.pulse import PulseError
from bt_audio_extras.web import create_app

from .helpers import PAREC, FakeMPD, fake_programs, pactl, sink

A = "AA:BB:CC:00:00:01"


class PeakTest(unittest.IsolatedAsyncioTestCase):

    def test_peak_of(self):
        self.assertEqual(peak_of(b"\x00\x00" * 100), 0)
        self.assertEqual(peak_of(b"\x10\x00\xf0\xff"), 16)  # 16 and -16
        self.assertEqual(peak_of(b"\x10\x00\x7f"), 16)  # half a sample at the end
        self.assertEqual(peak_of(b""), 0)

    async def peak(self, script, **kwargs):
        fake_programs(self, parec=PAREC + script)
        return await monitor_peak(sink(1), 0.2, **kwargs)

    async def test_recording(self):
        self.assertEqual(await self.peak("play(1000)\n"), 106)
        self.assertEqual(await self.peak("play(1000, bytes(320))\n"), 0)

    async def test_no_verdict(self):
        self.assertIsNone(await self.peak("sys.exit(1)\n"))  # no such speaker
        self.assertIsNone(await self.peak("play(3)\n"))  # it vanished
        started = time.monotonic()
        self.assertIsNone(await self.peak("play(3); time.sleep(30)\n", timeout=0.5))  # it stalled
        self.assertLess(time.monotonic() - started, 5)
        with patch.object(silence_watch.asyncio, "create_subprocess_exec", side_effect=FileNotFoundError):
            self.assertIsNone(await monitor_peak(sink(1), 0.2))


class WatchTest(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.mpd = await FakeMPD(state="play", volume="100").start()
        self.addAsyncCleanup(self.mpd.stop)
        self.version, self.own_watch, self.diagnostics_status, self.asked = "2.3.0", False, 200, []
        self.devices = [
            {"address": A.lower(), "name": "Küche", "mpd_enabled": True, "mpd_port": self.mpd.port},
            {"address": "AA:BB:CC:00:00:02", "name": "Bad", "mpd_enabled": False, "mpd_port": None},
        ]
        app = web.Application()
        app.router.add_get("/{path:.*}", self.manager)
        self.server = TestServer(app, host="127.0.0.1")
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.watch = SilenceWatchModule({}, ManagerClient("127.0.0.1", self.server.port))
        self.peaks, self.unmuted = [], []
        self.unmute_error = None
        for name, fake in (("monitor_peak", self.next_peak), ("unmute_player", self.unmute)):
            patcher = patch.object(silence_watch, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def manager(self, request):
        """The Bluetooth Audio Manager, as far as the watch needs it."""
        self.asked.append(request.path)
        if request.path == "/api/info":
            return web.json_response({"version": self.version})
        if request.path == "/api/devices":
            return web.json_response({"devices": self.devices})
        watch = {"silence_watch": {}} if self.own_watch else {}
        return web.json_response({"sinks": [], **watch}, status=self.diagnostics_status)

    async def next_peak(self, name, seconds):
        self.assertEqual(name, sink(1))
        return self.peaks.pop(0)

    async def unmute(self, address):
        self.unmuted.append(address)
        if self.unmute_error:
            raise self.unmute_error
        return True

    async def rounds(self, *peaks):
        self.peaks = list(peaks)
        for _ in range(len(peaks)):
            await self.watch.check()
        self.assertEqual(self.peaks, [])

    @property
    def reopened(self):
        return self.mpd.commands.count(["stop", "play"])

    @property
    def kinds(self):
        return [e["kind"] for e in self.watch.events]

    async def silent_speakers(self):
        return json.loads((await self.watch._status(None)).body)["silent_speakers"]

    # -- Acting -------------------------------------------------------------

    async def test_second_silent_round_reopens_the_stream_once(self):
        await self.rounds(0)
        self.assertEqual((self.reopened, await self.silent_speakers()), (0, []))
        await self.rounds(0, 0, 0)
        self.assertEqual((self.reopened, self.kinds), (1, ["silent", "reopened"]))
        self.assertEqual(self.unmuted, [A])

    async def test_reopens_even_if_pulseaudio_does_not_answer(self):
        self.unmute_error = PulseError("no answer")
        await self.rounds(0, 0)
        self.assertEqual(self.reopened, 1)

    async def test_faint_noise_counts_as_silence(self):
        await self.rounds(30, 64)
        self.assertEqual(self.reopened, 1)

    async def test_music_starts_the_count_again(self):
        await self.rounds(0, 1200, 0, 65, 0)
        self.assertEqual((self.reopened, self.kinds), (0, []))

    async def test_still_silent_after_the_cooldown(self):
        clock = [1000.0]
        with patch.object(silence_watch.time, "monotonic", lambda: clock[0]):
            for _ in range(6):
                await self.rounds(0)
                clock[0] += self.watch.REOPEN_COOLDOWN / 3
        self.assertEqual(self.reopened, 2)  # rounds 2 and 5

    async def test_sound_is_back(self):
        await self.rounds(0, 0, 900)
        self.assertEqual(self.kinds, ["silent", "reopened", "sound_back"])
        self.assertEqual(await self.silent_speakers(), [])

    async def test_reopening_fails(self):
        await self.rounds(0)
        self.mpd.refuse = "stop"
        await self.rounds(0)
        self.assertEqual(self.kinds, ["silent"])
        self.assertIsNone((await self.silent_speakers())[0]["reopened_at"])

    # -- Not acting ---------------------------------------------------------

    async def test_quiet_on_purpose(self):
        for change in ({"state": "pause"}, {"state": "stop"}, {"volume": "0"}):
            with self.subTest(change):
                self.mpd.status = {"state": "play", "volume": "100"}
                await self.rounds(0)
                self.mpd.status.update(change)
                await self.watch.check()  # does not even record
                self.assertEqual(self.watch.silent, {})
        self.assertEqual(self.reopened, 0)

    async def test_no_verdict_keeps_the_count(self):
        await self.rounds(0, None)
        self.mpd.refuse = "status"
        await self.watch.check()
        self.mpd.refuse = ""
        await self.rounds(0)
        self.assertEqual(self.reopened, 1)

    async def test_speaker_without_mpd_is_forgotten(self):
        await self.rounds(0)
        await self.mpd.stop()
        await self.watch.check()
        self.assertEqual(self.watch.silent, {})
        await self.mpd.start()
        await self.rounds(0)
        self.assertEqual(self.reopened, 0)

    # -- Never two watches ---------------------------------------------------

    async def test_stands_by_while_the_manager_watches(self):
        self.own_watch = True
        for _ in range(3):
            await self.watch.check()
        self.assertEqual((self.watch.state, self.mpd.commands), ("standby", []))
        # Asked once, not in every round: the question costs the manager a pactl call
        self.assertEqual(self.asked.count("/api/diagnostics/pulse-bluetooth"), 1)

    async def test_takes_over_when_an_update_drops_the_managers_watch(self):
        self.own_watch = True
        await self.watch.check()
        self.own_watch, self.version = False, "2.3.1"
        await self.rounds(0, 0)
        self.assertEqual((self.watch.state, self.reopened), ("active", 1))

    async def test_steps_back_when_the_manager_starts_watching(self):
        await self.rounds(0)
        self.own_watch, self.version = True, "2.1.0"
        await self.watch.check()
        self.assertEqual((self.watch.state, self.watch.silent, self.reopened), ("standby", {}, 0))

    async def test_waits_when_it_is_unclear(self):
        self.diagnostics_status = 503
        await self.watch.check()
        self.assertEqual((self.watch.state, self.mpd.commands), ("no_manager", []))
        self.diagnostics_status = 200
        await self.rounds(1000)
        self.assertEqual(self.watch.state, "active")

    async def test_manager_away_and_back(self):
        await self.rounds(0)
        with patch.object(self.watch.manager, "_hosts", ("does-not-exist.invalid",)):
            await self.watch.check()
        self.assertEqual((self.watch.state, await self.silent_speakers()), ("no_manager", []))
        await self.rounds(0, 0)
        self.assertEqual(self.reopened, 1)

    async def test_list_of_speakers_is_read_rarely(self):
        await self.rounds(500, 500, 500)
        self.assertEqual(self.asked.count("/api/devices"), 1)
        self.watch._reread_at = 0
        self.devices[0]["name"] = "Küche neu"
        await self.rounds(500)
        self.assertEqual(self.watch.speakers[A]["name"], "Küche neu")

    # -- For Home Assistant and the page --------------------------------------

    async def test_status(self):
        await self.rounds(0, 0)
        status = json.loads((await self.watch._status(None)).body)
        self.assertEqual(status["state"], "active")
        self.assertEqual(status["speakers"], [{"address": A, "name": "Küche", "playback": "play", "peak": 0}])
        [silent] = status["silent_speakers"]
        # The fields of "silent_speakers" in the fork's /api/diagnostics/pulse-bluetooth
        self.assertEqual(set(silent), {"address", "sink", "since", "seconds", "reopened_at"})
        self.assertEqual((silent["address"], silent["sink"]), (A, sink(1)))

    async def test_a_failed_round_does_not_end_the_watch(self):
        rounds = []

        async def check():
            rounds.append(1)
            raise RuntimeError("boom")

        with patch.object(self.watch, "check", check), patch.object(self.watch, "CHECK_INTERVAL", 0.01):
            await self.watch.start()
            await asyncio.sleep(0.1)
            await self.watch.stop()
        self.assertGreater(len(rounds), 2)
        self.assertTrue(self.watch._task.done())


class InAppTest(AioHTTPTestCase):

    async def get_application(self):
        fake_programs(self, pactl=pactl(sink(1)))
        return create_app({"gap_monitor": False}, ManagerClient("127.0.0.1", 1))

    async def test_starts_with_the_app(self):
        for _ in range(100):
            status = await (await self.client.get("/api/diagnostics/silence-watch")).json()
            if status["state"] != "starting":
                break
            await asyncio.sleep(0.02)
        self.assertEqual((status["state"], status["silent_speakers"]), ("no_manager", []))


if __name__ == "__main__":
    unittest.main()
