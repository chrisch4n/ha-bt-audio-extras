"""The app around the modules: speakers, the manager, switches and the page."""

import json
import re
import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, TestServer

from bt_audio_extras.__main__ import load_options
from bt_audio_extras.manager import ManagerClient
from bt_audio_extras.modules import available
from bt_audio_extras.pulse import PulseError, address_of, list_speaker_sinks
from bt_audio_extras.web import create_app

from .helpers import fake_programs, pactl, sink

ROOT = Path(__file__).parent.parent
APP = ROOT / "bt_audio_extras"


class PulseTest(unittest.IsolatedAsyncioTestCase):

    def test_address(self):
        self.assertEqual(address_of("bluez_sink.aa_bb_cc_00_00_01.a2dp_sink"), "AA:BB:CC:00:00:01")
        for other in ("alsa_output.pci", "bluez_sink.AA_BB_CC_00_00_01.handsfree_head_unit", sink(1) + ".monitor"):
            self.assertIsNone(address_of(other))

    async def test_only_speakers(self):
        fake_programs(self, pactl=pactl("alsa_output.pci", sink(1), "null", sink(2)))
        self.assertEqual(await list_speaker_sinks(), [sink(1), sink(2)])

    async def test_no_answer(self):
        fake_programs(self, pactl="import time; time.sleep(30)\n")
        with self.assertRaises(PulseError):
            await list_speaker_sinks(timeout=0.3)


class ManagerTest(unittest.IsolatedAsyncioTestCase):

    async def manager(self, devices, status=200):
        async def answer(request):
            return web.json_response(devices, status=status)

        async def info(request):
            return web.json_response({"version": "2.3.0"})

        app = web.Application()
        app.router.add_get("/api/devices", answer)
        app.router.add_get("/api/info", info)
        server = TestServer(app, host="127.0.0.1")
        await server.start_server()
        self.addAsyncCleanup(server.close)
        return ManagerClient("127.0.0.1", server.port)

    async def test_names(self):
        client = await self.manager({"devices": [
            {"address": "aa:bb:cc:00:00:01", "name": "Küche"}, {"address": "AA:BB:CC:00:00:02", "name": None}]})
        self.assertEqual(await client.speaker_names(),
                         {"AA:BB:CC:00:00:01": "Küche", "AA:BB:CC:00:00:02": "AA:BB:CC:00:00:02"})
        self.assertEqual((client.host, client.version), ("127.0.0.1", "2.3.0"))

    async def test_unusable_answers(self):
        for devices, status in (({"error": "x"}, 500), ({}, 200), ([], 200), ({"devices": [None]}, 200),
                                ({"devices": None}, 200), ({"devices": [{"name": "x"}]}, 200)):
            with self.subTest(devices=devices):
                client = await self.manager(devices, status)
                self.assertEqual(await client.speaker_names(), {})
                self.assertIsNone(client.host)

    async def test_goes_on_to_the_next_known_host(self):
        client = await self.manager({"devices": []})
        client._hosts = ("does-not-exist.invalid", "127.0.0.1")
        await client.speaker_names()
        self.assertEqual(client.host, "127.0.0.1")


class AppTest(AioHTTPTestCase):

    async def get_application(self):
        fake_programs(self, pactl=pactl(sink(1)))
        return create_app({}, ManagerClient("127.0.0.1", 1))

    async def test_without_manager(self):
        info = await (await self.client.get("/api/info")).json()
        self.assertIsNone(info["manager"])
        self.assertEqual(info["modules"], ["gap_monitor"])
        self.assertEqual(info["speakers"], [{"sink": sink(1), "address": "AA:BB:CC:00:00:01", "name": "AA:BB:CC:00:00:01"}])

    async def test_page_and_health(self):
        response = await self.client.get("/")
        self.assertEqual((response.status, response.headers["Cache-Control"]), (200, "no-store"))
        page = await response.text()
        # Ingress serves the app below a changing path, so no address may start with "/"
        for link in re.findall(r'(?:src|href)="([^"]+)"', page):
            self.assertFalse(link.startswith("/") or "://" in link, link)
            self.assertEqual((await self.client.get("/" + link)).status, 200, link)
        self.assertEqual(await (await self.client.get("/api/health")).json(), {"status": "ok"})


class SwitchedOffTest(AioHTTPTestCase):

    async def get_application(self):
        fake_programs(self, pactl=pactl(sink(1)))
        return create_app({"gap_monitor": False}, ManagerClient("127.0.0.1", 1))

    async def test_module_is_gone(self):
        self.assertEqual((await (await self.client.get("/api/info")).json())["modules"], [])
        self.assertEqual((await self.client.post("/api/diagnostics/gap-monitor")).status, 404)


class FilesTest(unittest.TestCase):

    def test_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "options.json")
            self.assertEqual(load_options(path), {})
            path.write_text(json.dumps({"gap_monitor": False}))
            self.assertEqual(load_options(path), {"gap_monitor": False})

    def test_every_module_has_its_switch(self):
        import yaml

        config = yaml.safe_load((APP / "config.yaml").read_text())
        for module in available():
            self.assertIn(module.name, config["options"])
            self.assertEqual(config["schema"][module.name], "bool")
        for language in ("de", "en"):
            texts = yaml.safe_load((APP / "translations" / f"{language}.yaml").read_text())
            self.assertEqual(set(texts["configuration"]), set(config["schema"]), language)

    def test_changelog_names_the_version(self):
        import yaml

        version = yaml.safe_load((APP / "config.yaml").read_text())["version"]
        self.assertIn(f"## {version}\n", (APP / "CHANGELOG.md").read_text())

    def test_no_real_addresses(self):
        # The repository is public: only made-up addresses
        for path in ROOT.rglob("*"):
            if path.is_file() and ".git/" not in str(path) and "__pycache__" not in str(path):
                text = path.read_text(errors="replace")
                for mac in re.findall(r"\b[0-9A-Fa-f]{2}(?:[:_][0-9A-Fa-f]{2}){5}\b", text):
                    self.assertTrue(mac.upper().replace("_", ":").startswith("AA:BB:CC:00:00:"), f"{path}: {mac}")


if __name__ == "__main__":
    unittest.main()
