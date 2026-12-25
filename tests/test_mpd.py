"""The small MPD client against a made-up MPD."""

import unittest

from bt_audio_extras.mpd import MPDClient, MPDError, MPDNotRunning

from .helpers import FakeMPD


class MPDTest(unittest.IsolatedAsyncioTestCase):

    async def mpd(self, **status):
        mpd = await FakeMPD(**status).start()
        self.addAsyncCleanup(mpd.stop)
        return mpd, MPDClient("127.0.0.1", mpd.port)

    async def test_status(self):
        _, client = await self.mpd(state="play", audio="44100:16:2")
        self.assertEqual(await client.status(), {"state": "play", "audio": "44100:16:2"})

    async def test_live_stream_is_stopped_and_started_in_one_go(self):
        mpd, client = await self.mpd(state="play", song="0", elapsed="812.3")
        self.assertTrue(await client.reopen())
        self.assertEqual(mpd.commands, ["status", ["stop", "play"]])

    async def test_media_with_a_length_goes_on_where_it_was(self):
        mpd, client = await self.mpd(state="play", song="2", elapsed="12.5", duration="180.0")
        self.assertTrue(await client.reopen())
        self.assertEqual(mpd.commands, ["status", ["stop", "seek 2 12.5"]])

    async def test_plays_from_the_start_if_seeking_fails(self):
        mpd, client = await self.mpd(state="play", song="0", elapsed="5", duration="9")
        mpd.refuse = "seek"
        self.assertTrue(await client.reopen())
        self.assertEqual(mpd.commands[-1], "play")

    async def test_what_the_user_stopped_stays_stopped(self):
        for state in ("stop", "pause"):
            with self.subTest(state=state):
                mpd, client = await self.mpd(state=state)
                self.assertFalse(await client.reopen())
                self.assertEqual(mpd.commands, ["status"])

    async def test_nothing_there(self):
        mpd, client = await self.mpd()
        await mpd.stop()
        with self.assertRaises(MPDNotRunning):
            await client.status()

    async def test_errors(self):
        mpd, client = await self.mpd(state="play")
        mpd.refuse = "status"  # e.g. a password is set
        with self.assertRaisesRegex(MPDError, "permission"):
            await client.status()
        mpd.refuse, mpd.hang = "", True
        client.TIMEOUT = 0.2
        with self.assertRaises(MPDError) as caught:
            await client.status()
        self.assertNotIsInstance(caught.exception, MPDNotRunning)


if __name__ == "__main__":
    unittest.main()
