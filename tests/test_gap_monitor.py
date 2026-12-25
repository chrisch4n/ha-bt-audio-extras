"""Gap monitor: silence and stalls in what PulseAudio renders for a speaker."""

import asyncio
import struct
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from aiohttp.test_utils import AioHTTPTestCase

from bt_audio_extras.manager import ManagerClient
from bt_audio_extras.modules import gap_monitor
from bt_audio_extras.modules.gap_monitor import (
    RATE, DeliveryStallDetector, GapMonitor, SilenceGapDetector,
)
from bt_audio_extras.web import MODULES, create_app

from .helpers import PAREC, fake_programs, pactl, sink


def music(n):
    return struct.pack(f"<{n}h", *[(i % 50) + 100 for i in range(n)])


def silence(n):
    return b"\x00\x00" * n


def ms(n_ms):
    return RATE * n_ms // 1000


async def until(condition, timeout=8.0):
    for _ in range(round(timeout / 0.02)):
        if condition():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("timed out")


class SilenceDetectorTest(unittest.TestCase):

    def test_gap_inside_one_chunk(self):
        d = SilenceGapDetector()
        [(begin, dur)] = d.feed(music(ms(20)) + silence(ms(40)) + music(ms(40)), 100.0)
        self.assertAlmostEqual(begin, 100.02, places=3)
        self.assertAlmostEqual(dur, 40, places=0)

    def test_short_silence_is_ignored(self):
        d = SilenceGapDetector()
        self.assertEqual(d.feed(music(ms(50)) + silence(ms(20)) + music(ms(30)), 0.0), [])

    def test_gap_spanning_chunks_is_reported_once(self):
        d = SilenceGapDetector()
        self.assertEqual(d.feed(music(ms(80)) + silence(ms(20)), 0.0), [])
        self.assertEqual(d.feed(silence(ms(100)), 0.1), [])
        [(begin, dur)] = d.feed(silence(ms(30)) + music(ms(70)), 0.2)
        self.assertAlmostEqual(begin, 0.08, places=3)
        self.assertAlmostEqual(dur, 150, places=0)

    def test_open_gap_closes_when_next_chunk_starts_with_music(self):
        d = SilenceGapDetector()
        self.assertEqual(d.feed(music(ms(50)) + silence(ms(50)), 0.0), [])
        self.assertEqual([round(g[1]) for g in d.feed(music(ms(100)), 0.1)], [50])

    def test_zero_low_byte_of_a_loud_sample_is_not_silence(self):
        # 256 = 0x0100: the low byte is zero, the sample is not
        d = SilenceGapDetector()
        self.assertEqual(d.feed(struct.pack("<h", 256) * ms(100), 0.0), [])
        self.assertEqual(d.flush(), [])

    def test_flush_reports_trailing_gap(self):
        d = SilenceGapDetector()
        d.feed(music(ms(10)) + silence(ms(90)), 0.0)
        self.assertEqual([round(g[1]) for g in d.flush()], [90])


class StallDetectorTest(unittest.TestCase):

    def steady(self, d, start, seconds, step=0.02):
        out, t = [], start
        for _ in range(round(seconds / step)):
            t += step
            out += d.feed(round(RATE * step), t)
        return out, t

    def test_steady_delivery_has_no_stall(self):
        self.assertEqual(self.steady(DeliveryStallDetector(), 0.0, 30)[0], [])

    def test_jitter_below_threshold_is_ignored(self):
        d, out = DeliveryStallDetector(), []
        for i in range(1500):  # 30 s, every seventh block 30 ms late
            out += d.feed(160, (i + 1) * 0.02 + (0.03 if i % 7 == 0 else 0.0))
        self.assertEqual(out, [])

    def test_pause_then_catch_up_is_one_stall(self):
        d = DeliveryStallDetector()
        _, t = self.steady(d, 0.0, 5)
        t += 0.2
        stalls = d.feed(round(RATE * 0.2), t) + self.steady(d, t, 3)[0]
        [(start, dur)] = stalls
        self.assertAlmostEqual(start, 5.0, delta=0.03)
        self.assertAlmostEqual(dur, 180, delta=25)


    def test_pause_without_catching_up(self):
        for seconds, method in ((3, "flush"), (11, "feed")):
            with self.subTest(method):
                d = DeliveryStallDetector()
                _, t = self.steady(d, 0.0, 5)
                found, _ = self.steady(d, t + 0.3, seconds)
                self.assertEqual(len(found), method == "feed")
                [(start, dur)] = found + d.flush()
                self.assertAlmostEqual(start, 5.0, delta=0.05)
                self.assertAlmostEqual(dur, 300, delta=25)
                self.assertEqual(d.flush(), [])


class RunTest(unittest.IsolatedAsyncioTestCase):
    """Whole measurements with a fake ``parec``."""

    async def measure(self, sinks, done, minutes=1.0):
        monitor = GapMonitor(sinks, minutes)
        self.addAsyncCleanup(monitor.stop)
        await monitor.start()
        await until(lambda: done(monitor))
        return monitor

    async def test_stall_and_silence(self):
        fake_programs(self, parec=PAREC + """
play(40)
time.sleep(0.25)
play(40)
play(1, bytes(800))
play(30)
""")
        monitor = await self.measure([sink(1)], lambda m: m.errors)
        await monitor.stop()
        by_kind = {e["kind"]: e["duration_ms"] for e in monitor.events}
        self.assertEqual(monitor.summary()[sink(1)], {"silence": 1, "stall": 1})
        self.assertEqual(by_kind["silence"], 50)
        self.assertGreater(by_kind["stall"], 150)

    async def test_more_speakers_than_shared_threads(self):
        # asyncio's own pool would leave the last recordings waiting forever
        fake_programs(self, parec=PAREC + "play(1000)\n")
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(1))
        waiting = loop.run_in_executor(None, time.sleep, 1.0)
        monitor = await self.measure([sink(1), sink(2), sink(3)], lambda m: all(m.bytes_read.values()))
        self.assertFalse(waiting.done())
        self.assertTrue(monitor.running)
        await waiting

    async def test_moved_recording_is_started_again(self):
        # parec's progress lines end with "\r", its report of the move with "\n"
        tmp = fake_programs(self, parec=PAREC + f"""
import os
def tell(text): sys.stderr.write(text); sys.stderr.flush()
again = os.path.exists(__file__ + '.again')
open(__file__ + '.again', 'w').close()
play(5)
tell('Time: 0.100 sec; Latency: 20000 usec.        \\r')
tell('Stream moved to device ' + ('{sink(1)}' if again else '{sink(2)}') + '.monitor (0, not suspended).\\n')
play(1000)
""")
        with patch.object(gap_monitor, "RESTART_DELAY_S", 0.2):
            monitor = await self.measure([sink(1)], lambda m: m.restarts)
            self.assertTrue((tmp / "parec.again").exists())
            before = monitor.bytes_read[sink(1)]
            await until(lambda: monitor.bytes_read[sink(1)] > before + 20000)
        # The second one reports a move to its own speaker, which is fine
        self.assertEqual(monitor.restarts, {sink(1): 1})

    async def test_asks_for_untranslated_reports(self):
        fake_programs(self, parec=PAREC + """
import os
if os.environ.get('LC_ALL') == 'C' and '--verbose' in sys.argv: play(1000)
""")
        await self.measure([sink(1)], lambda m: m.bytes_read[sink(1)])

    async def test_ends_by_itself(self):
        fake_programs(self, parec=PAREC + "play(1000)\n")
        monitor = await self.measure([sink(1)], lambda m: not m.running, minutes=0.01)
        self.assertGreater(monitor.status()["seconds_recorded"][sink(1)], 0.2)
        self.assertIsNotNone(monitor._procs[sink(1)].poll())
        self.assertEqual(monitor.restarts, {})

    async def test_stopping_is_quick_and_leaves_nothing_running(self):
        fake_programs(self, parec=PAREC + "play(1000)\n")
        for wait in (0, 0.5):
            with self.subTest(wait=wait):
                monitor = GapMonitor([sink(1), sink(2)], 1)
                await monitor.start()
                await asyncio.sleep(wait)
                started = time.monotonic()
                await monitor.stop()
                self.assertLess(time.monotonic() - started, 2)
                self.assertTrue(all(p.poll() is not None for p in monitor._procs.values()))
                self.assertFalse(monitor.running)

    async def test_without_parec(self):
        with patch.object(gap_monitor.subprocess, "Popen", side_effect=FileNotFoundError("parec")):
            monitor = GapMonitor([sink(1)], 0.01)
            await monitor.start()
            await until(lambda: not monitor.running)
        self.assertIn("parec", monitor.errors[sink(1)])


class ClusterTest(unittest.TestCase):

    def test_same_moment_is_one_cluster(self):
        monitor = GapMonitor([sink(1), sink(2)], 1)
        for n, at, kind in ((1, 100.0, "stall"), (2, 100.3, "stall"), (1, 105.0, "silence"), (2, 110.0, "stall")):
            monitor._record(kind, sink(n), at, 70 * n)
        first, second = monitor.stall_clusters()
        self.assertEqual((first["sinks"], first["max_ms"]), ([sink(1), sink(2)], 140))
        self.assertEqual((second["sinks"], second["since_previous_s"]), ([sink(2)], 10.0))


class ApiTest(AioHTTPTestCase):
    URL = "/api/diagnostics/gap-monitor"

    async def get_application(self):
        self.programs = fake_programs(self, pactl=pactl(sink(1), sink(2)), parec=PAREC + "play(1000)\n")
        return create_app({"silence_watch": False}, ManagerClient("127.0.0.1", 1))

    async def test_measurement_from_start_to_stop(self):
        response = await self.client.post(self.URL, json={"minutes": 2})
        started = await response.json()
        self.assertEqual(response.status, 200)
        self.assertTrue(started["running"])
        self.assertAlmostEqual(started["ends_at"] - started["started_at"], 120)
        # What script.radiostream_aussetzer_diagnose reads
        self.assertEqual(started["events_per_sink"], {s: {"silence": 0, "stall": 0} for s in (sink(1), sink(2))})
        self.assertEqual(started["stall_clusters"], [])
        response = await self.client.delete(self.URL)
        self.assertEqual((response.status, (await response.json())["running"]), (200, False))
        response = await self.client.get(self.URL)
        self.assertEqual((response.status, (await response.json())["started_at"]), (200, started["started_at"]))

    async def test_length_has_a_default_and_limits(self):
        for body, minutes in ((None, 10), ({}, 10), ({"minutes": 0.1}, 0.5), ({"minutes": 1000}, 60)):
            with self.subTest(body=body):
                response = await self.client.post(self.URL, **({"json": body} if body is not None else {}))
                status = await response.json()
                self.assertAlmostEqual(status["ends_at"] - status["started_at"], minutes * 60)

    async def test_starting_again_ends_the_first(self):
        await self.client.post(self.URL, json={"minutes": 1})
        [module] = [m for m in self.app[MODULES] if m.name == "gap_monitor"]
        first = module._monitor
        await self.client.post(self.URL, json={"minutes": 1})
        self.assertFalse(first.running)
        self.assertTrue(module._monitor.running)

    async def test_bad_requests(self):
        for body in ({"minutes": 0}, {"minutes": -1}, {"minutes": "5"}, {"minutes": True}, {"minutes": None}, [5]):
            with self.subTest(body=body):
                self.assertEqual((await self.client.post(self.URL, json=body)).status, 400)
        for raw in (b"{", b'{"minutes": NaN}', b"\xff"):
            with self.subTest(raw=raw):
                self.assertEqual((await self.client.post(self.URL, data=raw)).status, 400)

    async def test_nothing_measured_yet(self):
        self.assertEqual((await self.client.get(self.URL)).status, 404)
        self.assertEqual((await self.client.delete(self.URL)).status, 404)

    async def test_no_speaker(self):
        (self.programs / "pactl").write_text("#!/usr/bin/env python3\n" + pactl("alsa_output.pci"))
        response = await self.client.post(self.URL, json={"minutes": 1})
        self.assertEqual((response.status, await response.json()), (409, {"error": "Keine Bluetooth-Box verbunden."}))

    async def test_no_pulseaudio(self):
        (self.programs / "pactl").write_text("#!/bin/sh\necho refused >&2; exit 1\n")
        response = await self.client.post(self.URL, json={"minutes": 1})
        self.assertEqual((response.status, await response.json()), (409, {"error": "PulseAudio antwortet nicht."}))


if __name__ == "__main__":
    unittest.main()
