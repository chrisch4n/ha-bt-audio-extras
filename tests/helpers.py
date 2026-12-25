"""Fake command line programs, so the tests need no PulseAudio."""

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
