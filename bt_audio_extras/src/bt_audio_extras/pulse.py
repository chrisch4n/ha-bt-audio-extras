"""The Bluetooth speakers as PulseAudio sees them."""

import asyncio
import re

_A2DP_SINK = re.compile(r"^bluez_sink\.([0-9A-Fa-f]{2}(?:_[0-9A-Fa-f]{2}){5})\.a2dp_sink$")


class PulseError(Exception):
    """PulseAudio did not answer."""


def address_of(sink: str) -> str | None:
    """MAC address of the speaker behind an A2DP sink, None for other sinks."""
    match = _A2DP_SINK.match(sink)
    return match[1].replace("_", ":").upper() if match else None


async def list_speaker_sinks(timeout: float = 10.0) -> list[str]:
    """Names of the A2DP sinks that are there now."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "pactl", "list", "short", "sinks",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except OSError as e:
        raise PulseError(str(e)) from e
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError as e:
        proc.kill()
        await proc.wait()
        raise PulseError("no answer") from e
    if proc.returncode:
        raise PulseError(err.decode(errors="replace").strip())
    names = [line.split("\t")[1] for line in out.decode().splitlines() if "\t" in line]
    return [name for name in names if address_of(name)]
