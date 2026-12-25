from __future__ import annotations

import contextlib
import logging
import threading

import humanize

from file_copy import copy_with_progress
from jobs import (
    CopyLocalState,
    CopyRemoteState,
    FfmpegState,
    FinishedState,
    JobStore,
    StartingState,
)
from media import MediaSourceInfo
from progress import run_ffmpeg_with_progress

log = logging.getLogger(__name__)


def format_size(num_bytes: int) -> str:
    return f"{humanize.naturalsize(num_bytes, binary=True)} ({num_bytes} bytes)"


HDR_FILTER = "scale=1920:-2,zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
SDR_FILTER = "scale=1920:-2"


class JobProcessor:
    def __init__(self, store: JobStore, max_transfer_rate_kbps: int) -> None:
        self.store = store
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.max_transfer_rate_kbps = max_transfer_rate_kbps

    def optimize_media_file(self, media_file: MediaSourceInfo) -> None:
        local_copy = media_file.local_copy_path
        local_copy_temp = media_file.local_copy_temp_path
        transcode_temp = media_file.transcode_temp_path
        transcode_finished = media_file.transcode_finished_path
        optimized_pending = media_file.optimized_pending_path
        optimized = media_file.optimized_path

        local_copy.parent.mkdir(parents=True, exist_ok=True)
        transcode_temp.parent.mkdir(parents=True, exist_ok=True)

        if transcode_finished.exists():
            log.info(f"Reusing finished transcode {transcode_finished}")
        else:
            total_bytes = media_file.size_bytes
            log.info(f"Copying {media_file.source} ({format_size(total_bytes)}) to local path {local_copy}")
            self.store.set_state(
                media_file,
                CopyLocalState(
                    progress_current_bytes=0.0,
                    progress_total_bytes=float(total_bytes),
                    progress_eta_seconds=0.0,
                ),
            )
            copy_with_progress(
                media_file.source,
                local_copy_temp,
                bwlimit_kbps=self.max_transfer_rate_kbps,
                on_progress=lambda processed, total, eta_seconds: self.store.set_state(
                    media_file,
                    CopyLocalState(
                        progress_current_bytes=processed,
                        progress_total_bytes=total,
                        progress_eta_seconds=eta_seconds,
                    ),
                ),
            )
            self.store.set_state(
                media_file,
                CopyLocalState(
                    progress_current_bytes=float(total_bytes),
                    progress_total_bytes=float(total_bytes),
                    progress_eta_seconds=0.0,
                ),
            )
            local_copy_temp.rename(local_copy)
            log.info(f"Renamed {local_copy_temp} to {local_copy}")

            video_filter = HDR_FILTER if media_file.is_hdr else SDR_FILTER
            duration_seconds = media_file.duration_seconds

            if transcode_temp.exists():
                log.info(f"Discarding incomplete transcode {transcode_temp}")

            log.info(f"Transcoding {local_copy} to {transcode_temp}")
            self.store.set_state(
                media_file,
                FfmpegState(
                    progress_current_seconds=0.0,
                    progress_total_seconds=duration_seconds,
                    progress_eta_seconds=0.0,
                ),
            )
            result = run_ffmpeg_with_progress(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-nostats",
                    "-progress",
                    "pipe:1",
                    "-y",
                    "-i",
                    str(local_copy),
                    "-c:v",
                    "libx264",
                    "-preset",
                    "slow",
                    "-c:a",
                    "aac",
                    "-ac",
                    "2",
                    "-vf",
                    video_filter,
                    "-b:v",
                    "2M",
                    "-f",
                    "mp4",
                    str(transcode_temp),
                ],
                duration_seconds,
                lambda processed, total, eta_seconds: self.store.set_state(
                    media_file,
                    FfmpegState(
                        progress_current_seconds=processed,
                        progress_total_seconds=total,
                        progress_eta_seconds=eta_seconds,
                    ),
                ),
            )
            if result.returncode != 0:
                stderr = result.stderr.strip()
                raise RuntimeError(f"ffmpeg failed: {stderr or f'exit status {result.returncode}'}")
            log.info(f"Finished optimizing {local_copy} to {transcode_temp}")

            transcode_temp.rename(transcode_finished)
            log.info(f"Renamed {transcode_temp} to {transcode_finished}")

        optimized_pending.parent.mkdir(parents=True, exist_ok=True)
        expected_size = transcode_finished.stat().st_size

        if optimized_pending.exists() and optimized_pending.stat().st_size == expected_size:
            log.info(f"Reusing completed pending copy {optimized_pending}")
            self.store.set_state(
                media_file,
                CopyRemoteState(
                    progress_current_bytes=float(expected_size),
                    progress_total_bytes=float(expected_size),
                    progress_eta_seconds=0.0,
                ),
            )
        else:
            log.info(f"Copying {transcode_finished} to {optimized_pending}")
            self.store.set_state(
                media_file,
                CopyRemoteState(
                    progress_current_bytes=0.0,
                    progress_total_bytes=float(expected_size),
                    progress_eta_seconds=0.0,
                ),
            )
            copy_with_progress(
                transcode_finished,
                optimized_pending,
                bwlimit_kbps=self.max_transfer_rate_kbps,
                on_progress=lambda processed, total, eta_seconds: self.store.set_state(
                    media_file,
                    CopyRemoteState(
                        progress_current_bytes=processed,
                        progress_total_bytes=total,
                        progress_eta_seconds=eta_seconds,
                    ),
                ),
            )
            self.store.set_state(
                media_file,
                CopyRemoteState(
                    progress_current_bytes=float(expected_size),
                    progress_total_bytes=float(expected_size),
                    progress_eta_seconds=0.0,
                ),
            )
            log.info(f"Copied {transcode_finished} to {optimized_pending}")

        actual_size = optimized_pending.stat().st_size if optimized_pending.exists() else -1
        if actual_size != expected_size:
            raise OSError(
                f"Incomplete copy to {optimized_pending}: expected {expected_size} bytes, got {actual_size} bytes"
            )

        optimized_pending.rename(optimized)
        log.info(f"Renamed {optimized_pending} to {optimized}")

        try:
            transcode_finished.unlink()
        except OSError as e:
            log.warning(f"Failed to remove finished transcode {transcode_finished}: {e}")

    def process_job(self, media_file: MediaSourceInfo) -> bool:
        started = False
        success = False
        try:
            if media_file.probe_error is not None:
                raise RuntimeError(f"Failed to probe {media_file.source}: {media_file.probe_error}")
            if not media_file.is_4k_or_higher:
                log.info(f"Skipping non-4K file: {media_file.source} ({format_size(media_file.size_bytes)})")
                self.store.remove_job(media_file)
                return True

            size_description = format_size(media_file.size_bytes)
            if media_file.optimized_path.exists():
                log.info(f"Already optimized: {media_file.optimized_path}")
                for path in media_file.all_temp_paths:
                    with contextlib.suppress(OSError):
                        path.unlink(missing_ok=True)
                self.store.remove_job(media_file)
                return True

            log.info(f"Optimizing file {media_file.source} ({size_description}) to {media_file.optimized_path}")
            started = True
            self.store.set_state(media_file, StartingState())
            self.optimize_media_file(media_file)
            success = True
            self.store.set_state(media_file, FinishedState())
            return True
        except Exception as e:
            log.exception(f"Failed to optimize {media_file.source}")
            self.store.fail_job(media_file, str(e))
            return False
        finally:
            if started:
                cleanup_paths = (
                    media_file.all_temp_paths
                    if success
                    else [
                        media_file.local_copy_path,
                        media_file.local_copy_temp_path,
                        media_file.transcode_temp_path,
                        media_file.optimized_pending_path,
                    ]
                )
                for path in cleanup_paths:
                    with contextlib.suppress(OSError):
                        path.unlink(missing_ok=True)

    def __process_thread(self) -> None:
        log.info("Starting process thread")
        while not self._stop_event.is_set():
            media_file = self.store.next_media(timeout=1.0)
            if media_file is None:
                continue
            self.process_job(media_file)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        thread = threading.Thread(target=self.__process_thread, name="job-processor", daemon=True)
        thread.start()
        self._thread = thread

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join()

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()
