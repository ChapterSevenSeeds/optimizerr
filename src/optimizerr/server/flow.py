"""The one hard-coded flow: turn 4K media into 1080p files in the output directory.

A flow starts when a worker is free to take a file, and keeps that worker until the
end. `optimize_4k` is the flow itself, and every function below it is one step.

A step only knows the Flow it is given, so steps can be reordered, replaced or
given parameters without touching the scanner or the worker pool.

Every step can be repeated: it skips what the worker already has. That is how a
flow continues after a server restart, by simply running again on the same worker.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from pathlib import Path

from optimizerr.db import MediaFile
from optimizerr.media import probe
from optimizerr.server.notifications import NotificationService
from optimizerr.server.worker_connection import WorkerConnection

log = logging.getLogger(f"optimizerr.{__name__}")


class Flow:
    """One file on its way through the flow."""

    def __init__(
        self,
        file: MediaFile,
        worker: WorkerConnection,
        output_dir: Path,
        notifications: NotificationService,
        on_change: Callable[[], None],
    ) -> None:
        self.file = file
        self.worker = worker
        self.output_dir = output_dir
        self.notifications = notifications
        # On the same disk as the output, so placing the result is a simple rename.
        self.result = output_dir / ".optimizerr" / f"{file.id}.mp4"
        self._on_change = on_change
        self.start_step("Starting")

    def start_step(self, name: str) -> None:
        self.step = name
        self.progress = 0.0
        # The first reported progress, which is not 0 when a step continues.
        self._first_report: tuple[float, float] | None = None
        self._on_change()

    def report(self, progress: float) -> None:
        self.progress = min(1.0, progress)
        if self._first_report is None:
            self._first_report = (time.monotonic(), self.progress)
        self._on_change()

    @property
    def eta_seconds(self) -> float | None:
        if self._first_report is None:
            return None
        started, first_progress = self._first_report
        if self.progress <= first_progress:
            return None
        elapsed = time.monotonic() - started
        return elapsed * (1 - self.progress) / (self.progress - first_progress)

    async def run(self) -> None:
        try:
            await optimize_4k(self)
        finally:
            self.result.unlink(missing_ok=True)


async def optimize_4k(flow: Flow) -> None:
    if await is_4k(flow):
        await notify_started(flow)
        await upload_and_transcode(flow)
        await transfer_from_worker(flow)
        await place_in_output(flow)
        await notify_finished(flow)
    # Anything else has nothing left to do, so its flow is finished.


async def is_4k(flow: Flow) -> bool:
    flow.start_step("Checking resolution")
    media = await asyncio.to_thread(probe, flow.file.source)
    log.info(f"{flow.file.source} is {media.width}x{media.height}")
    # Less than 3840x2160, because many 4K videos have their black bars cut off.
    return media.width >= 3200 or media.height >= 2000


async def notify_started(flow: Flow) -> None:
    flow.notifications.notify(
        "Optimization started", f"Optimizing {flow.file.source} on worker {flow.worker.name}."
    )


async def upload_and_transcode(flow: Flow) -> None:
    """The worker transcodes what it has so far during the upload, if the file allows that."""

    def report_upload(progress: float) -> None:
        if flow.worker.is_transcoding:
            flow.step = "Uploading and transcoding"
        flow.report(progress)

    flow.start_step("Uploading to worker")
    await flow.worker.start_job(flow.file.version)
    await flow.worker.start_transcode()
    await flow.worker.upload(flow.file.source, report_upload)
    flow.start_step("Transcoding")
    await flow.worker.wait_for_transcode(flow.report)


async def transfer_from_worker(flow: Flow) -> None:
    flow.start_step("Downloading result")
    flow.result.parent.mkdir(exist_ok=True)
    await flow.worker.download(flow.result, flow.report)


async def place_in_output(flow: Flow) -> None:
    flow.start_step("Placing in output")
    relative = Path(flow.file.relative_path)
    directory = flow.output_dir / flow.file.library.name / relative.parent
    directory.mkdir(parents=True, exist_ok=True)
    flow.result.replace(directory / f"{relative.stem} - 1080p.mp4")


async def notify_finished(flow: Flow) -> None:
    flow.notifications.notify("Optimization finished", f"Finished optimizing {flow.file.source}.")
