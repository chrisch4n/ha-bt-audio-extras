"""The Bluetooth speakers as PulseAudio sees them."""

import asyncio
import json
import re

RATE = 8000  # Hz of our recordings, mono s16le
_A2DP_SINK = re.compile(r"^bluez_sink\.([0-9A-Fa-f]{2}(?:_[0-9A-Fa-f]{2}){5})\.a2dp_sink$")


class PulseError(Exception):
    """PulseAudio did not answer."""


def address_of(sink: str) -> str | None:
    """MAC address of the speaker behind an A2DP sink, None for other sinks."""
    match = _A2DP_SINK.match(sink)
    return match[1].replace("_", ":").upper() if match else None


def sink_of(address: str) -> str:
    """Name of the A2DP sink of the speaker with this MAC address."""
    return f"bluez_sink.{address.upper().replace(':', '_')}.a2dp_sink"


def parec_command(sink: str, client: str, latency_ms: int) -> list[str]:
    """``parec`` reading *sink*'s monitor, i.e. what PulseAudio renders for it.

    ``--verbose`` makes it report a move to another device.
    """
    return [
        "parec", "--verbose", f"--device={sink}.monitor",
        "--format=s16le", f"--rate={RATE}", "--channels=1", "--raw",
        f"--latency-msec={latency_ms}", f"--client-name={client}",
    ]


async def _pactl(*args: str, timeout: float = 10.0) -> str:
    try:
        proc = await asyncio.create_subprocess_exec(
            "pactl", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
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
    return out.decode(errors="replace")


async def _sinks() -> dict[str, int]:
    """Name -> index of all sinks."""
    rows = [line.split("\t") for line in (await _pactl("list", "short", "sinks")).splitlines()]
    return {row[1]: int(row[0]) for row in rows if len(row) > 1}


async def list_speaker_sinks() -> list[str]:
    """Names of the A2DP sinks that are there now."""
    return [name for name in await _sinks() if address_of(name)]


async def unmute_player(address: str) -> bool:
    """Unmute the speaker's own MPD stream on its own sink; True if it was muted.

    PulseAudio remembers a muted stream, so opening it anew alone does not
    help. The manager's player is told from other streams by the id it sets:
    a stream of another speaker that strayed here must stay muted.
    """
    sink = (await _sinks()).get(sink_of(address))
    try:
        streams = json.loads(await _pactl("--format=json", "list", "sink-inputs"))
        muted = [
            s["index"] for s in streams
            if s["mute"] and s["sink"] == sink
            and s["properties"].get("module-stream-restore.id") == f"bt-audio-manager:{address}"
        ]
    except (ValueError, KeyError, TypeError) as e:
        raise PulseError(f"unexpected list of streams: {e!r}") from e
    for index in muted:
        await _pactl("set-sink-input-mute", str(index), "0")
    return bool(muted)
