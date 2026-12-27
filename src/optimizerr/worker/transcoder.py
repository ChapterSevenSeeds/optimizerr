from __future__ import annotations

import asyncio
import logging

from optimizerr.shared.media import build_ffmpeg_command
from optimizerr.shared.progress import FfmpegProgressParser, progress_contract
from optimizerr.worker.job import WorkerJobRuntime, fsync_path

log = logging.getLogger(f"optimizerr.{__name__}")


class Transcoder:
    """Runs ffmpeg for one worker job, updating its runtime state and manifest."""

    def __init__(self, job: WorkerJobRuntime) -> None:
        self.job = job

    async def run(self) -> None:
        job = self.job
        log.info(f"Transcoding job {job.attempt_id}")
        parser = FfmpegProgressParser(job.spec.duration_seconds, self._on_progress)
        process: asyncio.subprocess.Process | None = None
        stderr_chunks: list[bytes] = []
        try:
            if job.shutting_down:
                return
            command = build_ffmpeg_command(
                job.source_path,
                job.result_temp_path,
                is_hdr=job.spec.is_hdr,
            )
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            job.process = process
            if job.shutting_down:
                # Cancellation/shutdown arrived while the process was starting;
                # nobody else could see it yet, so terminate it here.
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
                return
            assert process.stdout is not None and process.stderr is not None

            async def read_stderr() -> None:
                assert process is not None and process.stderr is not None
                stderr_chunks.append(await process.stderr.read())

            stderr_task = asyncio.create_task(read_stderr())
            while True:
                line = await process.stdout.readline()
                if not line:
                    break
                parser.feed_line(line.decode("utf-8", errors="replace"))
            returncode = await process.wait()
            await stderr_task
            if job.shutting_down:
                return
            if returncode != 0:
                stderr = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()
                job.state = "failed"
                job.error_string = f"ffmpeg failed: {stderr or f'exit status {returncode}'}"
                job.progress = None
                job.result_temp_path.unlink(missing_ok=True)
                job.write_manifest()
                log.error(f"Transcode failed for {job.attempt_id}: {job.error_string}")
                return

            result_temp = job.result_temp_path
            if not result_temp.is_file():
                raise RuntimeError("ffmpeg exited successfully but produced no output")
            fsync_path(result_temp)
            result_temp.replace(job.result_path)
            job.state = "transcoded"
            job.result_size_bytes = job.result_path.stat().st_size
            job.progress = progress_contract(
                "seconds",
                job.spec.duration_seconds,
                job.spec.duration_seconds,
                0.0,
            )
            job.write_manifest()
            log.info(
                f"Finished transcoding job {job.attempt_id} ({job.result_size_bytes} bytes)"
            )
        except asyncio.CancelledError:
            if process is not None and process.returncode is None:
                process.kill()
            raise
        except Exception as exc:
            if job.shutting_down:
                return
            log.exception(f"Unexpected transcode error for {job.attempt_id}")
            job.state = "failed"
            job.error_string = str(exc)
            job.progress = None
            job.write_manifest()
        finally:
            job.process = None

    def _on_progress(self, processed: float, total: float, eta: float | None) -> None:
        if self.job.shutting_down:
            return
        self.job.progress = progress_contract("seconds", processed, total, eta)
