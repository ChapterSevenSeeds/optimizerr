from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import tempfile
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Literal

from optimizerr.media import MediaInfo, probe
from optimizerr.protocol import FileVersion, WorkerJob
from optimizerr.worker.ffmpeg import Encoder, transcode

log = logging.getLogger(f"optimizerr.{__name__}")

# These say at the start how long the video is and what is in it, unless an MP4 has its
# index at the end.
STREAMABLE_EXTENSIONS = {".mkv", ".webm", ".mp4", ".m4v", ".mov"}
# Enough to read that start.
START_BYTES = 32 * 1024**2
READ_BYTES = 1024**2


class Job:
    """The one file a worker is working on, in its own temporary directory."""

    def __init__(
        self,
        file: FileVersion,
        jobs_dir: Path,
        encoder: Encoder,
        on_change: Callable[[], Awaitable[None]],
    ) -> None:
        self.file = file
        self.directory = Path(tempfile.mkdtemp(dir=jobs_dir))
        self.source = self.directory / "source"
        self.source.touch()
        self.result = self.directory / "result.mp4"
        self.encoder = encoder
        self.state: Literal["receiving", "transcoding", "finished", "failed"] = "receiving"
        self.progress = 0.0
        self.error: str | None = None
        self._on_change = on_change
        self._task: asyncio.Task[None] | None = None
        # Set when more of the source has arrived. Clear it before looking, then wait for it.
        self._arrived = asyncio.Event()

    @property
    def received_bytes(self) -> int:
        return self.source.stat().st_size

    def to_contract(self) -> WorkerJob:
        return WorkerJob(
            file=self.file,
            state=self.state,
            received_bytes=self.received_bytes,
            result_bytes=self.result.stat().st_size if self.state == "finished" else 0,
            progress=self.progress,
            error=self.error,
        )

    async def receive(self, offset: int, chunks: AsyncIterator[bytes]) -> None:
        size = self.file.size_bytes
        if offset == 0:
            log.info(f"Receiving {self.file.name} ({_gib(size)})")
        else:
            log.info(f"Receiving the rest of {self.file.name}, from {_gib(offset)} of {_gib(size)}")
        started = time.monotonic()
        try:
            with self.source.open("r+b") as file:
                file.seek(offset)
                async for chunk in chunks:
                    await asyncio.to_thread(file.write, chunk)
                    self._arrived.set()
        finally:
            self._arrived.set()
        seconds = max(time.monotonic() - started, 0.001)
        speed = (size - offset) / seconds / 1024**2
        log.info(f"Received {self.file.name} in {_duration(seconds)} ({speed:.1f} MiB/s)")

    def start_transcode(self) -> None:
        """Transcode as soon as enough has arrived, unless that was already started."""
        if self._task is None:
            self._task = asyncio.create_task(self._transcode())

    async def _transcode(self) -> None:
        name = self.file.name
        try:
            if not await self._transcode_while_receiving():
                await self._wait_until_received(self.file.size_bytes)
                await self._run_ffmpeg(await asyncio.to_thread(probe, self.source))
            self.state = "finished"
            log.info(f"The result of {name} is {_gib(self.result.stat().st_size)}")
        except Exception as exc:
            log.error(f"Could not transcode {name}: {exc}")
            self.error = str(exc)
            self.state = "failed"
        await self._on_change()

    async def _transcode_while_receiving(self) -> bool:
        """Returns False when the file has to be transcoded after all of it has arrived."""
        name = self.file.name
        await self._wait_until_received(min(START_BYTES, self.file.size_bytes))
        if self.received_bytes == self.file.size_bytes:
            return False
        media = None
        if Path(name).suffix.lower() in STREAMABLE_EXTENSIONS:
            try:
                media = await asyncio.to_thread(probe, self.source)
            except (RuntimeError, subprocess.TimeoutExpired):
                pass  # The start does not have all it takes.
        if media is None:
            log.info(f"Waiting for all of {name}, because its format needs the whole file")
            return False
        try:
            await self._run_ffmpeg(media, self._read_while_receiving())
        except RuntimeError as exc:
            log.warning(f"Trying {name} again after all of it has arrived: {exc}")
            self.state = "receiving"
            self.progress = 0.0
            return False
        return True

    async def _run_ffmpeg(
        self, media: MediaInfo, stream: AsyncGenerator[bytes] | None = None
    ) -> None:
        self.state = "transcoding"
        log.info(
            f"Transcoding {self.file.name} with {self.encoder.name}"
            f"{' while receiving it' if stream else ''}: {media.width}x{media.height} "
            f"{'HDR' if media.is_hdr else 'SDR'}, {_duration(media.duration_seconds)} long"
        )
        await self._on_change()
        started = time.monotonic()
        await transcode(self.source, self.result, self.encoder, media, self._report, stream)
        log.info(f"Transcoded {self.file.name} in {_duration(time.monotonic() - started)}")

    async def _wait_until_received(self, num_bytes: int) -> None:
        while True:
            self._arrived.clear()
            if self.received_bytes >= num_bytes:
                return
            await self._arrived.wait()

    async def _read_while_receiving(self) -> AsyncGenerator[bytes]:
        with self.source.open("rb") as file:
            while file.tell() < self.file.size_bytes:
                self._arrived.clear()
                if piece := await asyncio.to_thread(file.read, READ_BYTES):
                    yield piece
                else:
                    await self._arrived.wait()

    async def _report(self, progress: float) -> None:
        if int(progress * 10) > int(self.progress * 10):
            log.info(f"Transcoding {self.file.name}: {progress:.0%}")
        self.progress = progress
        await self._on_change()

    async def discard(self) -> None:
        log.info(f"Removing {self.file.name} from this worker")
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait([self._task])
        await asyncio.to_thread(shutil.rmtree, self.directory, ignore_errors=True)


def _gib(num_bytes: int) -> str:
    return f"{num_bytes / 1024**3:.2f} GiB"


def _duration(seconds: float) -> str:
    return str(timedelta(seconds=round(seconds)))
