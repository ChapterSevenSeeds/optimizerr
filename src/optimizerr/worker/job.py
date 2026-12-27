from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Literal

from optimizerr.protocol import FileVersion, WorkerJob
from optimizerr.worker.ffmpeg import Encoder, transcode

log = logging.getLogger(f"optimizerr.{__name__}")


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

    def to_contract(self) -> WorkerJob:
        return WorkerJob(
            file=self.file,
            state=self.state,
            received_bytes=self.source.stat().st_size,
            result_bytes=self.result.stat().st_size if self.state == "finished" else 0,
            progress=self.progress,
            error=self.error,
        )

    async def receive(self, offset: int, chunks: AsyncIterator[bytes]) -> None:
        with self.source.open("r+b") as file:
            file.seek(offset)
            async for chunk in chunks:
                await asyncio.to_thread(file.write, chunk)

    def start_transcode(self) -> None:
        """Start transcoding, unless that already happened."""
        if self._task is None:
            self.state = "transcoding"
            self._task = asyncio.create_task(self._transcode())

    async def _transcode(self) -> None:
        try:
            await transcode(self.source, self.result, self.encoder, self._report)
            self.state = "finished"
        except Exception as exc:
            log.error(f"Transcode failed: {exc}")
            self.error = str(exc)
            self.state = "failed"
        await self._on_change()

    async def _report(self, progress: float) -> None:
        self.progress = progress
        await self._on_change()

    async def discard(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait([self._task])
        await asyncio.to_thread(shutil.rmtree, self.directory, ignore_errors=True)
