"""Stream helper: repeat for live radio, restart after errors, stalled streams."""

import asyncio
import json
import logging
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer

from bt_audio_extras.manager import ManagerClient
from bt_audio_extras.modules import stream_helper
from bt_audio_extras.modules.stream_helper import Helper, StallDetector, Stations, StreamHelperModule

from .helpers import FakeMPD

RADIO = "http://radio.example/live"
CLIP = "http://homeassistant.local:8123/api/tts_proxy/x.mp3"
A = "AA:BB:CC:00:00:01"


def feed(detector, positions, *, start=100.0, step=2.0):
    """One check every *step* seconds; the times (relative) it asks to re-open."""
    return [i * step for i, position in enumerate(positions)
            if detector.check(position, start + i * step) is not None]


class StallDetectorTest(unittest.TestCase):

    def test_playing_stream_is_left_alone(self):
        self.assertEqual(feed(StallDetector(), [2.0 * i for i in range(200)]), [])

    def test_standstill_is_noticed_within_five_seconds(self):
        # plays until t=11 s, then nothing arrives any more
        self.assertEqual(feed(StallDetector(), [min(2.0 * i, 11.0) for i in range(12)])[0], 14.0)

    def test_short_hiccup_is_tolerated(self):
        self.assertEqual(feed(StallDetector(), [0, 2, 4, 4, 6, 8, 10]), [])

    def test_slow_start_is_not_cut_off(self):
        self.assertEqual(feed(StallDetector(), [0, 0, 0, 0, 0, 0, 1.5, 3.5]), [])
        self.assertEqual(feed(StallDetector(), [6, 8, 10, 0, 0, 0, 0, 1, 3]), [])  # re-opened by repeat

    def test_start_without_any_sound_is_retried_with_growing_patience(self):
        d, waits, opened = StallDetector(), [], 0
        for now in range(200):
            if d.check(0.0, now) is not None:
                waits.append(now - opened)
                opened = now + 1  # the next check sees a new start
        self.assertEqual(waits, [15, 30, 60, 60])

    def test_nothing_playing_is_no_standstill(self):
        d = StallDetector()
        self.assertEqual(feed(d, [0, 2, 4]), [])
        self.assertEqual(feed(d, [None] * 30, start=106.0), [])
        self.assertEqual(feed(d, [4, 6, 8], start=166.0), [])  # counts from the resume

    def test_a_stream_that_keeps_stalling_is_not_hammered(self):
        d, hits, now = StallDetector(), [], 0.0
        for _ in range(12):  # plays 4 s, then stands still until re-opened
            position = 0.0
            while d.check(position, now) is None:
                now += 1.0
                position = min(position + 1.0, 4.0)
            hits.append(now)
            now += 1.0
        gaps = [b - a for a, b in zip(hits, hits[1:])]
        self.assertLess(max(gaps[:4]), 10.0)
        self.assertGreater(min(gaps[5:]), 15.0)


def stations_file(test) -> Path:
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    return Path(tmp.name, "stations.json")


class StationsTest(unittest.TestCase):

    def setUp(self):
        self.path = stations_file(self)
        self.stations = Stations(self.path)

    def test_survives_the_app(self):
        self.stations.playing(A, RADIO)
        self.stations.gone(A)
        uri, age = Stations(self.path).last(A)
        self.assertEqual(uri, RADIO)
        self.assertLess(age, 5)
        self.stations.forget(A)
        self.assertIsNone(Stations(self.path).last(A))

    def test_too_old(self):
        self.stations.playing(A, RADIO)
        self.stations.gone(A)
        later = time.time() + Stations.MAX_AGE + 5
        with patch.object(stream_helper.time, "time", lambda: later):
            self.assertIsNone(self.stations.last(A))

    def test_killed_while_playing_counts_from_the_next_start(self):
        self.stations.playing(A, RADIO)
        later = time.time() + 5 * 3600
        with patch.object(stream_helper.time, "time", lambda: later):
            self.assertEqual(Stations(self.path).last(A), (RADIO, 0))

    def test_only_changes_are_written(self):
        self.stations.playing(A, RADIO)
        os.utime(self.path, (1, 1))
        self.stations.playing(A, RADIO)
        self.stations.forget("AA:BB:CC:00:00:09")
        self.stations.gone("AA:BB:CC:00:00:09")
        self.assertEqual(self.path.stat().st_mtime, 1)

    def test_broken_file_and_no_place_to_write(self):
        for content in ("{broken", "[]", '{"%s": {"uri": 5}, "x": 3}' % A):
            self.path.write_text(content)
            self.assertIsNone(Stations(self.path).last(A))
        stations = Stations(Path("/does/not/exist.json"))
        stations.playing(A, RADIO)
        self.assertEqual(stations.last(A)[0], RADIO)


class FakeConnection:
    """Collects the commands and keeps track of repeat."""

    def __init__(self):
        self.commands, self.repeat = [], "0"

    async def command(self, *lines):
        self.commands += lines
        self.repeat = {"repeat 0": "0", "repeat 1": "1"}.get(lines[0], self.repeat)

    async def reopen(self):
        self.commands.append("REOPEN")


class HelperTest(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.mpd, self.events, self.now = FakeConnection(), [], 0.0
        self.stations = Stations(stations_file(self))
        self.helper = self.new_helper()

    def new_helper(self):
        return Helper(A, "Küche", "manager", 6600, self.stations, lambda kind, *a, **details: self.events.append((kind, details)))

    async def look(self, uri=RADIO, after=2.0, state="play", entries=1, song="1", first=False, **status):
        self.now += after
        status = {k: str(v) for k, v in status.items()}
        await self.helper.look(self.mpd, {
            "state": state, "repeat": self.mpd.repeat, "playlistlength": str(entries),
            **({"file": uri, "songid": song} if uri else {}), **status}, self.now, first)

    async def play(self, seconds, start=0.0, **status):
        """Plays on, one look every two seconds."""
        for i in range(int(seconds / 2) + 1):
            await self.look(elapsed=start + 2 * i, **status)

    async def live(self):
        await self.play(30)
        self.assertEqual(self.mpd.commands, ["repeat 1", "single 0"])
        self.mpd.commands.clear()

    # -- Repeat ---------------------------------------------------------------

    async def test_live_stream_gets_repeat_once(self):
        await self.play(28)
        self.assertEqual((self.mpd.commands, self.helper.live), ([], False))
        await self.play(100, start=30)
        self.assertEqual((self.mpd.commands, self.helper.live), (["repeat 1", "single 0"], True))

    async def test_file_with_a_length_never_gets_repeat(self):
        await self.play(100, uri=CLIP, duration=240)
        self.assertEqual(self.mpd.commands, [])

    async def test_zero_duration_means_unknown(self):
        await self.play(30, duration="0.000")
        self.assertEqual(self.mpd.repeat, "1")

    async def test_announcement_after_radio_plays_once(self):
        await self.live()
        await self.look(CLIP, elapsed=0, song="2")
        self.assertEqual(self.mpd.commands, ["repeat 0"])

    async def test_second_entry_switches_repeat_off(self):
        await self.live()
        await self.look(elapsed=32, entries=2)
        self.assertEqual(self.mpd.commands, ["repeat 0"])

    async def test_known_station_gets_repeat_back_at_once(self):
        await self.live()
        await self.look(None, state="stop", entries=0)
        await self.look(elapsed=0, song="3")
        self.assertEqual(self.mpd.commands, ["repeat 0", "repeat 1", "single 0"])

    async def test_users_repeat_for_a_file_stays(self):
        self.mpd.repeat = "1"
        await self.play(20, uri=CLIP, duration=240)
        self.assertEqual(self.mpd.commands, [])

    async def test_user_switches_repeat_off(self):
        await self.live()
        self.mpd.repeat = "0"
        await self.play(20, start=32)
        self.assertEqual(self.mpd.commands, [])

    async def test_repeat_left_on_by_the_last_run_of_the_app(self):
        await self.live()
        self.helper = self.new_helper()
        await self.play(4, start=500)
        await self.look(CLIP, elapsed=0, song="2")
        self.assertEqual(self.mpd.commands, ["repeat 0"])

    async def test_station_that_turns_out_to_have_a_length(self):
        await self.live()
        await self.look(elapsed=32, duration=180)
        self.assertEqual((self.mpd.commands, self.helper.live), (["repeat 0"], False))

    # -- Server that keeps closing -----------------------------------------------

    async def test_a_nightly_drop_keeps_repeat_on(self):
        await self.live()
        for _ in range(Helper.MAX_ENDS):
            await self.play(4)
        self.assertEqual((self.mpd.commands, self.events), ([], []))

    async def test_too_many_ends_switch_repeat_off_for_a_while(self):
        await self.live()
        for _ in range(Helper.MAX_ENDS + 1):
            await self.play(4)
        self.assertEqual(self.mpd.commands, ["repeat 0"])
        self.assertEqual(self.events, [("ends_too_often", {"ends": Helper.MAX_ENDS + 1})])
        await self.play(100, start=6)
        self.assertEqual(self.mpd.repeat, "0")
        await self.look(elapsed=700, after=Helper.COOLDOWN)
        self.assertEqual(self.mpd.repeat, "1")

    async def test_ends_now_and_then_do_not_add_up(self):
        await self.live()
        for _ in range(20):
            await self.play(Helper.ENDS_WINDOW / Helper.MAX_ENDS + 2)
        self.assertEqual(self.events, [])

    # -- Stalled stream ----------------------------------------------------------

    async def test_stalled_stream_is_opened_anew(self):
        await self.live()
        for _ in range(2):
            await self.look(elapsed=31)
        self.assertEqual(self.mpd.commands, ["REOPEN"])
        self.assertEqual([kind for kind, _ in self.events], ["stalled"])
        await self.play(10)
        self.assertEqual(self.helper._ends, [])  # not counted as an end of the stream

    async def test_paused_stream_is_not_stalled(self):
        await self.live()
        for _ in range(20):
            await self.look(state="pause", elapsed=31)
        self.assertEqual((self.mpd.commands, self.events), ([], []))

    # -- Stop with an error -------------------------------------------------------

    ERROR = {"state": "stop", "error": "Failed to open: Could not resolve host"}

    async def outage(self, seconds):
        """The times (relative) at which playback is started again."""
        tries = []
        for i in range(int(seconds / 2)):
            await self.look(**self.ERROR)
            if self.mpd.commands:
                self.assertEqual(self.mpd.commands, ["clearerror", "play"])
                tries.append(2 * i)
                self.mpd.commands.clear()
        return tries

    async def test_retries_with_growing_pauses(self):
        self.assertEqual(await self.outage(200), [6, 18, 40, 102, 164])
        self.assertEqual(self.events, [("error", {"error": self.ERROR["error"]})])

    async def test_opening_the_stream_is_no_recovery(self):
        await self.outage(20)
        await self.look(elapsed=0)  # play, but no sound yet
        self.assertEqual(self.helper._attempts, 2)
        await self.play(12)
        self.assertEqual(self.events[1:], [("recovered", {"attempts": 2})])
        self.assertEqual(self.helper._attempts, 0)

    async def test_station_that_breaks_off_again_and_again(self):
        await self.outage(20)
        await self.play(6)
        self.assertEqual(await self.outage(30), [20])  # goes on where it was, not at 5 s
        self.assertEqual(len(self.events), 1)

    async def test_what_the_user_stops_stays_stopped(self):
        await self.live()
        for status in ({"state": "stop"}, {"state": "pause"}):
            for _ in range(20):
                await self.look(**status)
        self.assertEqual((self.mpd.commands, self.events), ([], []))

    async def test_stopped_by_the_user_during_an_outage(self):
        await self.outage(6)
        await self.look(state="stop")
        self.assertEqual(await self.outage(10), [6])  # a new error starts from the beginning


    # -- Output gone, for example while PulseAudio restarts --------------------------

    NO_OUTPUT = {"state": "pause", "elapsed": 31, "error": "Failed to open audio output"}

    async def test_output_is_tried_again_soon(self):
        await self.live()
        tries = []
        for i in range(10):
            await self.look(**self.NO_OUTPUT)
            if self.mpd.commands:
                tries.append(2 * i)
                self.assertEqual(self.mpd.commands, ["clearerror", "play"])
                self.mpd.commands.clear()
        self.assertEqual(tries, [4, 10, 16])
        await self.play(12, start=31)
        self.assertEqual([kind for kind, _ in self.events], ["error", "recovered"])

    async def test_stop_while_the_output_is_gone(self):
        await self.live()
        await self.look(**self.NO_OUTPUT)
        for _ in range(20):  # MPD keeps the error of the output
            await self.look(**{**self.NO_OUTPUT, "state": "stop"})
        self.assertEqual((self.mpd.commands, self.stations.last(A)), ([], None))
        self.assertEqual(await self.outage(10), [6])  # another error is one again

    # -- New MPD: the station plays on -------------------------------------------------

    async def new_mpd(self, looks=3):
        self.mpd.repeat = "0"
        self.mpd.commands.clear()
        self.helper._repeat_ours = False  # run() does that for every connection
        for i in range(looks):
            await self.look(None, state="stop", entries=0, first=i == 0, after=1.0)

    ADDED = ["clear", f'add "{RADIO}"', "play"]

    async def test_station_plays_on_in_a_new_mpd(self):
        await self.live()
        self.stations.gone(A)
        await self.new_mpd(looks=1)
        self.assertEqual(self.mpd.commands, [])  # first the manager sets the volume
        await self.new_mpd()
        self.assertEqual(self.mpd.commands, self.ADDED)
        self.assertEqual(self.events, [("resumed", {"uri": RADIO, "seconds": 0})])
        self.mpd.commands.clear()
        await self.look(elapsed=0)  # known station: repeat at once, noted at once
        self.assertEqual((self.mpd.repeat, self.stations.last(A)), ("1", (RADIO, 0)))

    async def test_also_after_a_restart_of_the_app(self):
        await self.live()
        self.stations.gone(A)
        self.helper = self.new_helper()
        await self.new_mpd()
        self.assertEqual(self.mpd.commands, self.ADDED)
        await self.look(elapsed=0)
        self.assertTrue(self.helper.live)

    async def test_speaker_dropped_and_mpd_had_paused(self):
        await self.live()
        await self.look(**self.NO_OUTPUT)
        await self.new_mpd()
        self.assertEqual(self.mpd.commands, self.ADDED)

    async def test_nothing_plays_on_after_the_users_doing(self):
        for what, status in (("stop", {"state": "stop"}), ("pause", {"state": "pause", "elapsed": 32}),
                             ("queue emptied", {"uri": None, "state": "stop", "entries": 0}),
                             ("announcement", {"uri": CLIP, "elapsed": 1, "duration": 5}),
                             ("other station, not known yet", {"uri": RADIO + "2", "elapsed": 1})):
            with self.subTest(what):
                self.helper = self.new_helper()
                self.mpd = FakeConnection()
                await self.live()
                await self.look(**status)
                await self.new_mpd()
                self.assertEqual(self.mpd.commands, [])

    async def test_somebody_else_is_quicker(self):
        await self.live()
        await self.new_mpd(looks=1)
        await self.look(RADIO + "2", elapsed=0, after=1.0)
        await self.look(None, state="stop", entries=0)
        self.assertEqual(self.mpd.commands, [])

    async def test_play_media_empties_the_queue_for_a_moment(self):
        await self.live()
        for _ in range(3):
            await self.look(None, state="stop", entries=0, after=0.5)
        self.assertNotIn("play", self.mpd.commands)

    async def test_strange_address_is_quoted(self):
        self.stations.playing(A, 'http://x/"a\\b')
        await self.new_mpd()
        self.assertEqual(self.mpd.commands[1], 'add "http://x/\\"a\\\\b"')


class RunTest(unittest.IsolatedAsyncioTestCase):
    """The whole module against a made-up manager and MPD."""

    async def asyncSetUp(self):
        self.mpd = await FakeMPD(state="play", elapsed="500", playlistlength="1", songid="1", repeat="0").start()
        self.mpd.song = {"file": RADIO}
        self.addAsyncCleanup(self.mpd.stop)
        self.version = "2.3.0"
        self.devices = [{"address": A.lower(), "name": "Küche", "mpd_enabled": True, "mpd_port": self.mpd.port},
                        {"address": "AA:BB:CC:00:00:02", "name": "Bad", "mpd_enabled": False, "mpd_port": None}]
        app = web.Application()
        app.router.add_get("/api/{what}", self.manager)
        self.server = TestServer(app, host="127.0.0.1")
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        path = patch.object(stream_helper, "STATIONS", stations_file(self))
        path.start()
        self.addCleanup(path.stop)
        self.module = StreamHelperModule({}, ManagerClient("127.0.0.1", self.server.port))
        self.addAsyncCleanup(self.module.stop)

    async def manager(self, request):
        """The Bluetooth Audio Manager, as far as the helper needs it."""
        return web.json_response({"version": self.version, "devices": self.devices})

    async def until(self, condition):
        async with asyncio.timeout(5):
            while not condition():
                await asyncio.sleep(0.01)

    async def status(self):
        return json.loads((await self.module._status(None)).body)

    async def test_acts_at_once_when_the_entry_changes(self):
        await self.module.check()
        await self.until(lambda: self.mpd.status["repeat"] == "1")
        self.assertEqual(await self.status(), {
            "state": "active", "events": [],
            "speakers": [{"address": A, "name": "Küche", "playback": "play", "live": True}]})
        with patch.object(Helper, "CHECK_INTERVAL", 60):
            await asyncio.sleep(2.1)  # now it waits for a minute, unless MPD reports something
            self.mpd.change(song={"file": CLIP}, songid="2", elapsed="0", duration="3")
            await self.until(lambda: self.mpd.status["repeat"] == "0")

    async def test_one_connection_for_many_checks(self):
        with patch.object(Helper, "CHECK_INTERVAL", 0.01):
            await self.module.check()
            await asyncio.sleep(0.3)
        self.assertEqual(self.mpd.connections, 1)

    async def test_mpd_restarts(self):
        with patch.object(Helper, "CHECK_INTERVAL", 0.02):
            await self.module.check()
            await self.until(lambda: self.mpd.status["repeat"] == "1")
            await self.mpd.stop()
            await self.until(lambda: self.module._helpers[A][0].playback is None)
            self.mpd.status.update(repeat="0", elapsed="1")
            await self.mpd.start()
            await self.until(lambda: self.mpd.status["repeat"] == "1")  # the station is known

    def with_logs(self):
        logging.disable(logging.NOTSET)
        self.addCleanup(logging.disable, logging.CRITICAL)

    async def test_new_mpd_gets_the_station(self):
        with patch.object(Helper, "CHECK_INTERVAL", 0.02), patch.object(Helper, "RECONNECT", 0.02), \
             patch.object(Helper, "RESUME_DELAY", 0.05):
            await self.module.check()
            await self.until(lambda: self.mpd.status["repeat"] == "1")
            await self.mpd.stop()
            await self.until(lambda: self.module._helpers[A][0].playback is None)
            self.mpd.status = {"state": "stop", "playlistlength": "0", "repeat": "0"}
            self.mpd.song = {}
            await self.mpd.start()
            await self.until(lambda: ["clear", f'add "{RADIO}"', "play"] in self.mpd.commands)
        self.assertEqual([e["kind"] for e in (await self.status())["events"]], ["resumed"])

    async def test_app_stops_while_the_station_plays(self):
        await self.module.check()
        await self.until(lambda: self.module._stations.last(A))
        await self.module.stop()
        self.assertIsNotNone(json.loads(stream_helper.STATIONS.read_text())[A]["gone_at"])

    async def test_password_is_reported_once(self):
        self.with_logs()
        self.mpd.refuse = "status"
        with patch.object(Helper, "CHECK_INTERVAL", 0.01), \
             self.assertLogs(stream_helper.logger, "WARNING") as logs:
            await self.module.check()
            await self.until(lambda: self.mpd.connections > 5)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("permission", logs.output[0])

    async def test_a_bug_does_not_end_the_help(self):
        self.with_logs()
        with patch.object(Helper, "CHECK_INTERVAL", 0.01), \
             patch.object(Helper, "look", side_effect=RuntimeError("boom")), \
             self.assertLogs(stream_helper.logger, "ERROR") as logs:
            await self.module.check()
            await self.until(lambda: self.mpd.connections > 5)
        self.assertEqual(len(logs.output), 1)

    # -- Never twice ---------------------------------------------------------

    async def test_stands_by_while_the_fork_helps_itself(self):
        self.version = "2.1.0-cc.42"
        await self.module.check()
        await asyncio.sleep(0.05)
        self.assertEqual((await self.status())["state"], "standby")
        self.assertEqual(self.mpd.connections, 0)
        self.version = "2.1.0-cc.43"
        await self.module.check()
        await self.until(lambda: self.mpd.status["repeat"] == "1")
        self.version = "2.1.0-cc.42"
        await self.module.check()
        self.assertEqual((await self.status())["speakers"], [])

    async def test_goes_on_while_the_manager_does_not_answer(self):
        await self.module.check()
        with patch.object(self.module.manager, "_hosts", ("does-not-exist.invalid",)):
            await self.module.check()
        self.assertEqual(self.module.state, "no_manager")
        await self.until(lambda: self.mpd.status["repeat"] == "1")
        helper = self.module._helpers[A]
        await self.module.check()
        self.assertEqual((self.module.state, self.module._helpers[A]), ("active", helper))

    async def test_speakers_change(self):
        await self.module.check()
        first = self.module._helpers[A]
        self.devices[0]["name"] = "Küche neu"
        self.module._reread_at = 0
        await self.module.check()
        self.assertEqual((self.module._helpers[A], first[0].name), (first, "Küche neu"))
        self.devices[0]["mpd_port"] = 1
        self.module._reread_at = 0
        await self.module.check()
        self.assertTrue(first[1].done())
        self.assertEqual(self.module._helpers[A][0].port, 1)
        self.module._stations.playing(A, RADIO)
        self.devices.clear()
        self.module._reread_at = 0
        await self.module.check()
        self.assertEqual(self.module._helpers, {})
        self.assertIsNone(self.module._stations.last(A))  # forgotten, or its MPD switched off

    async def test_stop_leaves_nothing_behind(self):
        await self.module.start()
        await self.until(lambda: self.module._helpers)
        task = self.module._helpers[A][1]
        await self.module.stop()
        self.assertTrue(task.done() and self.module._task.done())


class WhoHelpsTest(unittest.TestCase):

    def test_versions(self):
        manager = ManagerClient("x")
        for version, expected in ((None, None), ("2.3.0", False), ("2.3.0-dev.5", False),
                                  ("2.1.0-cc.9", True), ("2.1.0-cc.42", True), ("2.1.0-cc.43", False)):
            with self.subTest(version):
                manager.version = version
                self.assertIs(manager.helps_streams(), expected)


if __name__ == "__main__":
    unittest.main()
