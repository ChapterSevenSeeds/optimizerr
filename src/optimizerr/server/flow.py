"""The one hard-coded flow: turn 4K media into 1080p files in the output directory.

CHECKS run on the server and decide whether a file needs to be processed at all.
STEPS then run in order, together with the worker that picked the file up.

A step only knows the Flow it is given, so steps can be reordered, replaced or
given parameters without touching the scanner or the worker pool.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from optimizerr.db import MediaFile
from optimizerr.media import probe
from optimizerr.server.worker_connection import WorkerConnection


class Flow:
    """One file on its way through STEPS."""

    def __init__(self, file: MediaFile, worker: WorkerConnection, output_dir: Path) -> None:
        self.file = file
        self.worker = worker
        self.output_dir = output_dir
        # On the same disk as the output, so placing the result is a simple rename.
        self.result = output_dir / ".optimizerr" / f"{file.id}.mp4"
        self.start_step("Starting")

    def start_step(self, name: str) -> None:
        self.step = name
        self.step_started = time.monotonic()
        self.progress = 0.0

    def report(self, progress: float) -> None:
        self.progress = min(1.0, progress)

    @property
    def eta_seconds(self) -> float | None:
        if self.progress == 0:
            return None
        elapsed = time.monotonic() - self.step_started
        return elapsed * (1 - self.progress) / self.progress

    async def run(self) -> None:
        self.result.parent.mkdir(exist_ok=True)
        try:
            for name, step in STEPS:
                self.start_step(name)
                await step(self)
        finally:
            self.result.unlink(missing_ok=True)
            await self.worker.discard_job()


def is_4k(source: Path) -> bool:
    media = probe(source)
    return media.width >= 3840 or media.height >= 2160


async def transfer_to_worker(flow: Flow) -> None:
    await flow.worker.start_job()
    await flow.worker.upload(flow.file.source, flow.report)


async def transcode(flow: Flow) -> None:
    job = await flow.worker.start_transcode()
    while job.state != "finished":
        await asyncio.sleep(1)
        job = await flow.worker.get_job()
        flow.report(job.progress)


async def transfer_from_worker(flow: Flow) -> None:
    await flow.worker.download(flow.result, flow.report)


async def place_in_output(flow: Flow) -> None:
    relative = Path(flow.file.relative_path)
    directory = flow.output_dir / flow.file.library.name / relative.parent
    directory.mkdir(parents=True, exist_ok=True)
    flow.result.replace(directory / f"{relative.stem} - 1080p.mp4")


CHECKS = (is_4k,)

STEPS = (
    ("Uploading to worker", transfer_to_worker),
    ("Transcoding", transcode),
    ("Downloading result", transfer_from_worker),
    ("Placing in output", place_in_output),
)
