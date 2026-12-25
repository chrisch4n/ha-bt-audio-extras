"""The few MPD commands this app needs. One connection per call."""

import asyncio
import socket


class MPDError(Exception):
    """MPD answered with an error or not at all."""


class MPDNotRunning(MPDError):
    """Nothing listens on that port: the manager has no MPD for the speaker now."""


class _Connection:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self._reader, self._writer = reader, writer

    async def answer(self) -> dict[str, str]:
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
                raise MPDError(line)
            key, _, value = line.partition(": ")
            result[key] = value

    async def command(self, *lines: str) -> dict[str, str]:
        """Run *lines*; several run as one list, with no other client in between."""
        if len(lines) > 1:
            lines = ("command_list_begin", *lines, "command_list_end")
        self._writer.write("".join(f"{line}\n" for line in lines).encode())
        await self._writer.drain()
        return await self.answer()


class MPDClient:
    TIMEOUT = 5.0

    def __init__(self, host: str, port: int):
        self.host, self.port = host, port

    async def _run(self, work):
        """Call ``work(connection)``; every failure becomes an MPDError."""
        writer = None
        try:
            async with asyncio.timeout(self.TIMEOUT):
                # The manager's MPDs listen on IPv4 only. Without this, a
                # refused connection hides in an error about both families.
                reader, writer = await asyncio.open_connection(
                    self.host, self.port, family=socket.AF_INET)
                connection = _Connection(reader, writer)
                await connection.answer()  # greeting
                return await work(connection)
        except ConnectionRefusedError as e:
            raise MPDNotRunning(str(e)) from e
        except (OSError, ValueError) as e:  # TimeoutError is an OSError
            raise MPDError(str(e) or type(e).__name__) from e
        finally:
            if writer:
                writer.close()

    async def status(self) -> dict[str, str]:
        return await self._run(lambda connection: connection.command("status"))

    async def reopen(self) -> bool:
        """Stop and start playback: opens the stream and the audio output anew.

        Only if MPD is playing now, so a stream the user has stopped or paused
        in the meantime stays that way. Media with a known length continues
        where it was; live streams have no position to return to.
        """
        async def work(connection: _Connection) -> bool:
            status = await connection.command("status")
            if status.get("state") != "play":
                return False
            if float(status.get("duration", 0)) > 0 and "song" in status:
                try:
                    await connection.command("stop", f"seek {status['song']} {status.get('elapsed', 0)}")
                    return True
                except MPDError:
                    await connection.command("play")  # not seekable after all
                    return True
            await connection.command("stop", "play")
            return True

        return await self._run(work)
