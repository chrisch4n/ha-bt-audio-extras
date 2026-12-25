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
    """Answers "status" and remembers every command (a command list as a list)."""

    def __init__(self, **status: str):
        self.status = status
        self.commands: list = []
        self.refuse = ""  # commands starting with this are answered with an error
        self.hang = False
        self.port = 0

    async def start(self) -> "FakeMPD":
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        self._server.close()

    async def _serve(self, reader, writer) -> None:
        writer.write(b"OK MPD 0.24.0\n")
        batch = None
        while line := (await reader.readline()).decode().rstrip("\n"):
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
            self.commands.append(command)
            lines = [command] if isinstance(command, str) else command
            if self.refuse and any(c.startswith(self.refuse) for c in lines):
                writer.write(b'ACK [4@0] {} you don\'t have permission\n')
            else:
                if command == "status":
                    writer.write("".join(f"{k}: {v}\n" for k, v in self.status.items()).encode())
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
