"""The few MPD commands this app needs."""

import asyncio
import contextlib
import socket
from collections.abc import AsyncIterator


class MPDError(Exception):
    """MPD answered with an error or not at all."""


class MPDNotRunning(MPDError):
    """Nothing listens on that port: the manager has no MPD for the speaker now."""


class MPDRefused(MPDError):
    """MPD understood the command but did not carry it out, e.g. for want of a password."""


class Connection:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, timeout: float):
        self._reader, self._writer, self._timeout = reader, writer, timeout

    async def _read_answer(self) -> dict[str, str]:
        """Read up to the final OK; "key: value" lines as a dict."""
        result = {}
        while True:
            raw = await self._reader.readline()
            if not raw:
                raise MPDError("connection closed")
            line = raw.decode(errors="replace").rstrip("\n")
            if line.startswith("OK"):
                return result
            if line.startswith("ACK"):
                raise MPDRefused(line)
            key, _, value = line.partition(": ")
            result[key] = value

    async def answer(self) -> dict[str, str]:
        async with asyncio.timeout(self._timeout):
            return await self._read_answer()

    async def command(self, *lines: str) -> dict[str, str]:
        """Run *lines*; several run as one list, with no other client in between."""
        if len(lines) > 1:
            lines = ("command_list_begin", *lines, "command_list_end")
        self._writer.write("".join(f"{line}\n" for line in lines).encode())
        await self._writer.drain()
        return await self.answer()

    async def wait(self, seconds: float, *subsystems: str) -> None:
        """Until something happens in one of *subsystems*, but at most *seconds*.

        What happened since the last wait counts too, so nothing is missed.
        """
        self._writer.write(f"idle {' '.join(subsystems)}\n".encode())
        await self._writer.drain()
        answer = asyncio.create_task(self._read_answer())
        try:
            await asyncio.wait({answer}, timeout=seconds)
            if not answer.done():
                # If MPD has answered in this very moment, it ignores this
                self._writer.write(b"noidle\n")
            async with asyncio.timeout(self._timeout):
                await answer
        finally:
            answer.cancel()

    async def reopen(self) -> bool:
        """Stop and start playback: opens the stream and the audio output anew.

        Only if MPD is playing now, so a stream the user has stopped or paused
        in the meantime stays that way. Media with a known length continues
        where it was; live streams have no position to return to.
        """
        status = await self.command("status")
        if status.get("state") != "play":
            return False
        if float(status.get("duration", 0)) > 0 and "song" in status:
            try:
                await self.command("stop", f"seek {status['song']} {status.get('elapsed', 0)}")
            except MPDRefused:
                await self.command("play")  # not seekable after all
        else:
            await self.command("stop", "play")
        return True


class MPDClient:
    TIMEOUT = 5.0  # seconds per command

    def __init__(self, host: str, port: int):
        self.host, self.port = host, port

    @contextlib.asynccontextmanager
    async def connection(self) -> AsyncIterator[Connection]:
        """A connection for several commands; every failure becomes an MPDError."""
        writer = None
        try:
            async with asyncio.timeout(self.TIMEOUT):
                # The manager's MPDs listen on IPv4 only. Without this, a
                # refused connection hides in an error about both families.
                reader, writer = await asyncio.open_connection(
                    self.host, self.port, family=socket.AF_INET)
            connection = Connection(reader, writer, self.TIMEOUT)
            await connection.answer()  # greeting
            yield connection
        except ConnectionRefusedError as e:
            raise MPDNotRunning(str(e)) from e
        except (OSError, ValueError) as e:  # TimeoutError is an OSError
            raise MPDError(str(e) or type(e).__name__) from e
        finally:
            if writer:
                writer.close()

    async def status(self) -> dict[str, str]:
        async with self.connection() as mpd:
            return await mpd.command("status")

    async def reopen(self) -> bool:
        """See Connection.reopen."""
        async with self.connection() as mpd:
            return await mpd.reopen()
