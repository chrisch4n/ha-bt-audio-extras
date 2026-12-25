"""Fake programs and servers, so the tests need no PulseAudio and no MPD."""

import asyncio
import os
import stat
import tempfile
from pathlib import Path
from unittest.mock import patch


def fake_programs(test, **scripts: str) -> Path:
    """Put Python *scripts* in front of the PATH for the length of *test*."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    for name, body in scripts.items():
        path = Path(tmp.name, name)
        path.write_text("#!/usr/bin/env python3\n" + body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    env = patch.dict(os.environ, {"PATH": tmp.name + os.pathsep + os.environ["PATH"]})
    env.start()
    test.addCleanup(env.stop)
    return Path(tmp.name)


def sink(n: int) -> str:
    return f"bluez_sink.AA_BB_CC_00_00_0{n}.a2dp_sink"


def pactl(*sinks: str) -> str:
    """A ``pactl`` whose list of sinks is *sinks*."""
    lines = "".join(f"{i}\t{s}\tmodule\ts16le 2ch 44100Hz\tRUNNING\n" for i, s in enumerate(sinks))
    return f"print({lines!r}, end='')\n"


class FakeMPD:
    """Answers "status" and remembers every command (a command list as a list).

    "currentsong" and "idle" are not remembered: they change nothing.
    """

    def __init__(self, **status: str):
        self.status = status
        self.commands: list = []
        self.refuse = ""  # commands starting with this are answered with an error
        self.hang = False
        self.port = 0
        self.song: dict[str, str] = {}
        self.connections = 0
        self._changed = asyncio.Event()
        self._writers: set = set()

    async def start(self) -> "FakeMPD":
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        self._server.close()
        for writer in self._writers:
            writer.close()

    def change(self, song: dict | None = None, **status: str) -> None:
        """Something happens in MPD; wakes up whoever is idle."""
        if song is not None:
            self.song = song
        self.status.update(status)
        self._changed.set()

    async def _idle(self, reader, writer) -> None:
        noidle = asyncio.ensure_future(reader.readline())
        changed = asyncio.ensure_future(self._changed.wait())
        await asyncio.wait({noidle, changed}, return_when=asyncio.FIRST_COMPLETED)
        if self._changed.is_set():
            self._changed.clear()
            writer.write(b"changed: player\n")
        writer.write(b"OK\n")
        changed.cancel()
        if not noidle.done():
            noidle.cancel()
            await asyncio.gather(noidle, return_exceptions=True)

    async def _serve(self, reader, writer) -> None:
        self.connections += 1
        self._writers.add(writer)
        writer.write(b"OK MPD 0.24.0\n")
        batch = None
        while line := (await reader.readline()).decode().rstrip("\n"):
            if line.startswith("idle") and not self.hang:
                await self._idle(reader, writer)
                continue
            if line == "noidle":
                continue  # came too late, MPD ignores it
            if self.hang:
                continue
            if line == "command_list_begin":
                batch = []
                continue
            if batch is not None and line != "command_list_end":
                batch.append(line)
                continue
            command = line if batch is None else batch
            batch = None
            lines = [command] if isinstance(command, str) else command
            if "currentsong" not in lines:
                self.commands.append(command)
            if self.refuse and any(c.startswith(self.refuse) for c in lines):
                writer.write(b'ACK [4@0] {} you don\'t have permission\n')
            else:
                for c in lines:
                    if c.startswith("repeat "):
                        self.status["repeat"] = c[-1]
                    answer = {"status": self.status, "currentsong": self.song}.get(c, {})
                    writer.write("".join(f"{k}: {v}\n" for k, v in answer.items()).encode())
                writer.write(b"OK\n")
        writer.close()


# Plays 20 ms blocks of "music" and keeps to the clock like the real one: after
# a pause it catches up, and a busy test machine does not make it slower.
PAREC = """
import struct, sys, time
music = struct.pack('<160h', *[100 + i % 7 for i in range(160)])
clock = time.monotonic()
def play(n, block=music):
    global clock
    for _ in range(n):
        sys.stdout.buffer.write(block); sys.stdout.buffer.flush()
        clock += len(block) / 16000
        time.sleep(max(0, clock - time.monotonic()))
"""
