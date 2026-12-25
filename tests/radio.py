"""The stream helper of a running app against a real MPD.

Plays the Bluetooth Audio Manager (port 8099) and a radio station (port 8000)
that can stop sending. Then it restarts MPD, which must play on by itself.
Usage: radio.py APP_URL MPD_HOST RADIO_HOST COMMAND...
RADIO_HOST is this computer as MPD sees it, the command restarts MPD.
"""

import asyncio
import random
import subprocess
import sys
import time

import aiohttp
from aiohttp import web

from bt_audio_extras.mpd import MPDClient, MPDError

ADDRESS = "AA:BB:CC:00:00:01"
app_url, mpd_host, radio_host, *restart = sys.argv[1:]
mpd = MPDClient(mpd_host, 6600)
hang_before = 0.0  # connections opened before that get no more data


async def manager(request):
    return web.json_response({"version": "2.3.0", "devices": [
        {"address": ADDRESS, "name": "Box", "mpd_enabled": True, "mpd_port": 6600}]})


async def radio(reader, writer):
    """Endless noise at the speed of a real station, without a length."""
    opened, second = time.time(), random.randbytes(44100 * 4)
    try:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.0 200 OK\r\nContent-Type: audio/L16;rate=44100;channels=2\r\n\r\n" + second * 2)
        while True:
            if opened >= hang_before:
                writer.write(second[:17640])
                await writer.drain()
            await asyncio.sleep(0.1)
    except (OSError, asyncio.IncompleteReadError):
        pass
    finally:
        writer.close()


async def wait_for(what, seconds, check):
    started = time.time()
    while time.time() - started < seconds:
        try:
            if await check():
                print(f"{what}: after {time.time() - started:.1f} s", flush=True)
                return
        except (MPDError, aiohttp.ClientError):
            pass
        await asyncio.sleep(0.2)
    sys.exit(f"{what}: not within {seconds} s")


async def main():
    global hang_before
    app = web.Application()
    app.router.add_get("/api/{what}", manager)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", 8099).start()
    station = await asyncio.start_server(radio, "0.0.0.0", 8000)

    async def helper():
        async with aiohttp.ClientSession() as session, session.get(f"{app_url}/api/diagnostics/stream-helper") as answer:
            return await answer.json()

    async def happened(kind):
        return any(event["kind"] == kind for event in (await helper())["events"])

    async def playing():
        status = await mpd.status()
        return status["state"] == "play" and float(status.get("elapsed", 0)) > 1

    async def choose():
        async with mpd.connection() as connection:
            await connection.command("clear", f'add "http://{radio_host}:8000/"', "play")
        return True

    async def active():
        return (await helper())["speakers"] != []

    async def repeats():
        return (await mpd.status())["repeat"] == "1" and (await helper())["speakers"][0]["live"]

    await wait_for("App found the manager", 40, active)
    await wait_for("Station chosen", 20, choose)
    await wait_for("Station plays", 10, playing)
    await wait_for("Live stream, repeat on", 40, repeats)
    hang_before = time.time()
    await wait_for("Stalled stream noticed", 15, lambda: happened("stalled"))
    await wait_for("Station plays again", 10, playing)
    subprocess.run(restart, check=True, stdout=subprocess.DEVNULL)
    await wait_for("New MPD got the station", 15, lambda: happened("resumed"))
    await wait_for("Station plays again", 10, playing)
    async with mpd.connection() as connection:
        await connection.command("stop")
    await asyncio.sleep(3)
    subprocess.run(restart, check=True, stdout=subprocess.DEVNULL)
    await asyncio.sleep(8)
    if (await mpd.status())["state"] != "stop":
        sys.exit("Plays again although the user had stopped it")
    print("Stopped by the user, stays quiet")
    await wait_for("Station chosen", 20, choose)
    await wait_for("Known station, repeat on", 10, repeats)
    station.close()
    await runner.cleanup()


asyncio.run(main())
