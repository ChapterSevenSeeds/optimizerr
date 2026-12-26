from __future__ import annotations

import logging
import os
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
from media import MediaProbeInfo, MediaSourceInfo, cleanup_temp_artifacts, probe_media_file
from progress import run_ffmpeg_with_progress

log = logging.getLogger(f"optimizerr.{__name__}")


def format_size(num_bytes: int) -> str:
    return f"{humanize.naturalsize(num_bytes, binary=True)} ({num_bytes} bytes)"


HDR_FILTER = "scale=1920:-2,zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
SDR_FILTER = "scale=1920:-2"


class _SourceRequeued(Exception):
    """Internal signal that the job was requeued because its source changed."""


class _SourceCancelled(Exception):
    """Internal signal that the job was cancelled because its source disappeared."""


class JobProcessor:
    def __init__(self, store: JobStore, max_transfer_rate_kbps: int) -> None:
        self.store = store
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.max_transfer_rate_kbps = max_transfer_rate_kbps

    def _cancel_missing_source(self, media_file: MediaSourceInfo) -> None:
        log.warning(f"Cancelling job because source no longer exists: {media_file.source}")
        cleanup_temp_artifacts(media_file)
        self.store.remove_job(media_file)

    def _source_stat(self, media_file: MediaSourceInfo) -> os.stat_result:
        try:
            return media_file.source.stat()
        except FileNotFoundError:
            self._cancel_missing_source(media_file)
            raise _SourceCancelled

    def _source_is_missing(self, media_file: MediaSourceInfo) -> bool:
        try:
            media_file.source.stat()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return False

    def _requeue_changed_source(self, media_file: MediaSourceInfo) -> None:
        log.info(f"Source changed while processing {media_file.source}; requeueing")
        self.store.requeue_media(media_file, self._source_stat(media_file).st_mtime_ns)
        raise _SourceRequeued

    def _ensure_source_unchanged(self, media_file: MediaSourceInfo, source_mtime_ns: int) -> None:
        if self._source_stat(media_file).st_mtime_ns != source_mtime_ns:
            self._requeue_changed_source(media_file)

    def optimize_media_file(
        self,
        media_file: MediaSourceInfo,
        probe: MediaProbeInfo,
        source_mtime_ns: int,
        source_size_bytes: int,
    ) -> None:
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
            total_bytes = source_size_bytes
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
            self._ensure_source_unchanged(media_file, source_mtime_ns)

            video_filter = HDR_FILTER if probe.is_hdr else SDR_FILTER
            duration_seconds = probe.duration_seconds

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

        self._ensure_source_unchanged(media_file, source_mtime_ns)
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
        self._ensure_source_unchanged(media_file, source_mtime_ns)

        optimized_pending.rename(optimized)
        log.info(f"Renamed {optimized_pending} to {optimized}")

    def process_job(self, media_file: MediaSourceInfo) -> bool:
        started = False
        success = False
        try:
            stat = self._source_stat(media_file)
            source_mtime_ns = stat.st_mtime_ns
            source_size_bytes = stat.st_size
            self.store.update_source(media_file, source_mtime_ns)

            optimized = media_file.optimized_path
            if optimized.exists():
                if optimized.stat().st_mtime_ns > source_mtime_ns:
                    log.debug(f"Already optimized: {optimized}")
                    cleanup_temp_artifacts(media_file)
                    self.store.remove_job(media_file)
                    return True
                log.info(f"Discarding outdated optimized file {optimized}")
                optimized.unlink()

            probe = probe_media_file(media_file.source)
            if not probe.is_4k_or_higher:
                log.debug(f"Skipping non-4K file: {media_file.source} ({format_size(source_size_bytes)})")
                self.store.remove_job(media_file)
                return True

            size_description = format_size(source_size_bytes)
            log.info(f"Optimizing file {media_file.source} ({size_description}) to {media_file.optimized_path}")
            started = True
            self.store.set_state(media_file, StartingState())
            self.optimize_media_file(media_file, probe, source_mtime_ns, source_size_bytes)
            success = True
            self.store.set_state(media_file, FinishedState())
            return True
        except _SourceCancelled:
            return False
        except _SourceRequeued:
            return False
        except Exception as e:
            if self._source_is_missing(media_file):
                self._cancel_missing_source(media_file)
                return False
            log.exception(f"Failed to optimize {media_file.source}")
            self.store.fail_job(media_file, str(e))
            return False
        finally:
            if started:
                cleanup_temp_artifacts(media_file, keep_transcode_finished=not success)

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
