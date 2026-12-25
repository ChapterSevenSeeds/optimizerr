from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path


def parse_cli_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Optimizerr media optimizer")
    parser.add_argument(
        "--emit-openapi",
        action="store_true",
        help="Print the OpenAPI document and exit without starting the optimizer",
    )
    return parser.parse_args(argv)


def emit_openapi() -> None:
    from openapi import build_openapi_document

    print(json.dumps(build_openapi_document(), indent=2, sort_keys=True))


if __name__ == "__main__":
    cli_args = parse_cli_args(sys.argv[1:])
    if cli_args.emit_openapi:
        emit_openapi()
        raise SystemExit(0)

import apprise
import humanize

from config import settings
from file_copy import copy_with_progress
from http_stats import StatsHTTPServer, start_stats_server
from media import MediaSourceInfo
from progress import ProgressCallback, run_ffmpeg_with_progress
from stats import JobState, ProgressUnit, StatsTracker


FORMAT = "%(asctime)s %(levelname)s %(message)s"
logging.basicConfig(
    level="NOTSET", format=FORMAT, datefmt="[%X]"
)
log = logging.getLogger("optimizerr")
logging.getLogger("apprise").setLevel(logging.INFO)


class SourceRegistry:
    """Track queued/handled sources so scans do not enqueue duplicates."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sources: set[Path] = set()

    def claim(self, source: Path) -> bool:
        with self._lock:
            if source in self._sources:
                return False
            self._sources.add(source)
            return True

    def release(self, source: Path) -> None:
        with self._lock:
            self._sources.discard(source)


source_registry = SourceRegistry()

HDR_FILTER = "scale=1920:-2,zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
SDR_FILTER = "scale=1920:-2"


def format_size(num_bytes: int) -> str:
    return f"{humanize.naturalsize(num_bytes, binary=True)} ({num_bytes} bytes)"


def progress_callback(tracker: StatsTracker | None, unit: ProgressUnit) -> ProgressCallback:
    def callback(processed: float, total: float, eta_seconds: float | None) -> None:
        if tracker is not None:
            tracker.update_progress(unit, processed, total, eta_seconds)

    return callback


def command_error(result: subprocess.CompletedProcess[str]) -> str:
    stderr = result.stderr.strip()
    return stderr if stderr else f"exit status {result.returncode}"

notifier = apprise.Apprise()
for notification_url in settings.notification_urls:
    if not notifier.add(notification_url):
        log.error("Failed to add notification URL")


def send_notification(title: str, body: str) -> None:
    if not settings.notification_urls:
        return

    try:
        sent = notifier.notify(title=title, body=body)
    except Exception as e:
        log.error(f"Failed to send notification: {e}")
        return

    if not sent:
        log.warning(f"Failed to send notification: {title}")


def iter_media_files() -> Iterator[MediaSourceInfo]:
    for library in settings.libraries:
        try:
            for path in library.rglob("*"):
                try:
                    if not path.is_file():
                        continue
                except OSError as e:
                    log.warning(f"Failed to inspect {path}: {e}")
                    continue

                mime_type = mimetypes.guess_type(path)[0]
                if mime_type and mime_type.startswith("video"):
                    yield MediaSourceInfo(library=library, source=path)
        except OSError as e:
            log.error(f"Failed to scan library {library}: {e}")


def log_orphaned_output_files(expected_files: set[Path]) -> None:
    try:
        for path in settings.output_dir.rglob("*"):
            try:
                if path.is_file() and path not in expected_files:
                    log.warning(f"Orphaned file in output directory: {path}")
            except OSError as e:
                log.warning(f"Failed to inspect output path {path}: {e}")
    except OSError as e:
        log.error(f"Failed to scan output directory {settings.output_dir}: {e}")


def ensure_local_copy(media_file: MediaSourceInfo, tracker: StatsTracker | None = None) -> bool:
    """Ensure a completed local copy of the source exists."""
    local_copy = media_file.local_copy_path
    local_copy_temp = media_file.local_copy_temp_path
    total_bytes = media_file.size_bytes
    if tracker is not None:
        tracker.set_state(JobState.COPY_LOCAL)
    log.info(f"Copying {media_file.source} ({format_size(total_bytes)}) to local path {local_copy}")
    try:
        copy_with_progress(
            media_file.source,
            local_copy_temp,
            bwlimit_kbps=settings.copy_bwlimit_kbps,
            on_progress=progress_callback(tracker, ProgressUnit.BYTES),
        )
        local_copy_temp.rename(local_copy)
        log.info(f"Renamed {local_copy_temp} to {local_copy}")
    except OSError as e:
        log.error(f"Failed to copy {media_file.source} to {local_copy}: {e}")
        try:
            local_copy_temp.unlink(missing_ok=True)
        except OSError:
            pass
        return False

    return True


def transcode_media_file(media_file: MediaSourceInfo, tracker: StatsTracker | None = None) -> bool:
    """Transcode the finished local copy and mark it as finished."""
    try:
        video_filter = HDR_FILTER if media_file.is_hdr else SDR_FILTER
        duration_seconds = media_file.duration_seconds
    except (subprocess.CalledProcessError, FileNotFoundError, OSError) as e:
        log.error(f"Failed to probe HDR status for {media_file.source}: {e}")
        return False

    if media_file.transcode_temp_path.exists():
        log.info(f"Discarding incomplete transcode {media_file.transcode_temp_path}")

    if tracker is not None:
        tracker.set_state(JobState.FFMPEG)

    try:
        log.info(f"Transcoding {media_file.local_copy_path} to {media_file.transcode_temp_path}")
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
                str(media_file.local_copy_path),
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
                str(media_file.transcode_temp_path),
            ],
            duration_seconds,
            progress_callback(tracker, ProgressUnit.SECONDS),
        )
        if result.returncode != 0:
            log.error(f"Failed to optimize {media_file.source}: {command_error(result)}")
            return False
        log.info(f"Finished optimizing {media_file.local_copy_path} to {media_file.transcode_temp_path}")
    except (subprocess.CalledProcessError, FileNotFoundError, OSError) as e:
        log.error(f"Failed to optimize {media_file.source}: {e}")
        return False

    try:
        media_file.transcode_temp_path.rename(media_file.transcode_finished_path)
        log.info(f"Renamed {media_file.transcode_temp_path} to {media_file.transcode_finished_path}")
    except OSError as e:
        log.error(f"Failed to rename {media_file.transcode_temp_path} to {media_file.transcode_finished_path}: {e}")
        return False

    return True


def ensure_transcode(media_file: MediaSourceInfo, tracker: StatsTracker | None = None) -> bool:
    """Ensure a finished transcode exists, reusing any completed intermediate files."""
    if media_file.transcode_finished_path.exists():
        log.info(f"Reusing finished transcode {media_file.transcode_finished_path}")
        return True

    if not ensure_local_copy(media_file, tracker):
        return False

    return transcode_media_file(media_file, tracker)


def publish_optimized_file(media_file: MediaSourceInfo, tracker: StatsTracker | None = None) -> bool:
    """Copy the finished transcode to the output directory and finalize it."""
    media_file.optimized_pending_path.parent.mkdir(parents=True, exist_ok=True)
    expected_size = media_file.transcode_finished_path.stat().st_size
    pending_exists = media_file.optimized_pending_path.exists()
    if tracker is not None:
        tracker.set_state(JobState.COPY_REMOTE)
    if pending_exists and media_file.optimized_pending_path.stat().st_size == expected_size:
        log.info(f"Reusing completed pending copy {media_file.optimized_pending_path}")
        if tracker is not None:
            tracker.update_progress(
                ProgressUnit.BYTES,
                float(expected_size),
                float(expected_size),
                0.0,
            )
    else:
        log.info(f"Copying {media_file.transcode_finished_path} to {media_file.optimized_pending_path}")
        try:
            copy_with_progress(
                media_file.transcode_finished_path,
                media_file.optimized_pending_path,
                bwlimit_kbps=settings.copy_bwlimit_kbps,
                on_progress=progress_callback(tracker, ProgressUnit.BYTES),
            )
            log.info(f"Copied {media_file.transcode_finished_path} to {media_file.optimized_pending_path}")
        except OSError as e:
            log.error(f"Failed to copy {media_file.transcode_finished_path} to {media_file.optimized_pending_path}: {e}")
            return False

    actual_size = media_file.optimized_pending_path.stat().st_size if media_file.optimized_pending_path.exists() else -1
    if actual_size != expected_size:
        log.error(
            f"Incomplete copy to {media_file.optimized_pending_path}: expected {expected_size} bytes, got {actual_size} bytes"
        )
        return False

    try:
        media_file.optimized_pending_path.rename(media_file.optimized_path)
        log.info(f"Renamed {media_file.optimized_pending_path} to {media_file.optimized_path}")
    except OSError as e:
        log.error(f"Failed to rename {media_file.optimized_pending_path} to {media_file.optimized_path}: {e}")
        return False

    try:
        media_file.transcode_finished_path.unlink()
    except OSError as e:
        log.warning(f"Failed to remove finished transcode {media_file.transcode_finished_path}: {e}")

    return True


def cleanup_temp_files(media_file: MediaSourceInfo, paths: list[Path]) -> None:
    for path in paths:
        if path.exists():
            try:
                path.unlink(missing_ok=True)
            except OSError as e:
                log.error(f"Failed to remove temp file {path}: {e}")


def cleanup_incomplete_transcode(media_file: MediaSourceInfo) -> None:
    """Remove a partial transcode file."""
    cleanup_temp_files(media_file, [media_file.transcode_temp_path])


def optimize_media_file(media_file: MediaSourceInfo, tracker: StatsTracker | None = None) -> bool:
    media_file.local_copy_path.parent.mkdir(parents=True, exist_ok=True)
    media_file.transcode_temp_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        if not ensure_transcode(media_file, tracker):
            return False

        return publish_optimized_file(media_file, tracker)
    finally:
        cleanup_incomplete_transcode(media_file)


def process_job(media_file: MediaSourceInfo, tracker: StatsTracker | None = None) -> bool:
    """
    Process a single media file for optimization.

    1. Copy `source` to `local_copy_temp_path`, then rename to `local_copy_path`.
    2. Transcode `local_copy_path` to `transcode_temp_path`.
    3. Atomically rename the transcoded file from `transcode_temp_path` to `transcode_finished_path`.
    4. Copy `transcode_finished_path` to `optimized_pending_path`.
    5. Atomically rename the optimized file from `optimized_pending_path` to `optimized_path`.

    Returns True when the job is complete or permanently skipped, False when it
    failed and should be retried on the next scan.
    """
    try:
        if not media_file.is_4k_or_higher:
            size_bytes = media_file.size_bytes
            log.info(f"Skipping non-4K file: {media_file.source} ({format_size(size_bytes)})")
            return True
    except (subprocess.CalledProcessError, FileNotFoundError, OSError) as e:
        log.error(f"Failed to probe {media_file.source}: {e}")
        return False

    try:
        size_bytes = media_file.size_bytes
        size_description = format_size(size_bytes)
    except OSError as e:
        log.error(f"Failed to stat {media_file.source}: {e}")
        return False

    if media_file.optimized_path.exists():
        log.info(f"Already optimized: {media_file.optimized_path}")
        cleanup_temp_files(media_file, media_file.all_temp_paths)
        return True

    log.info(f"Optimizing file {media_file.source} ({size_description}) to {media_file.optimized_path}")
    send_notification(
        "Optimization started",
        f"Started optimizing {media_file.source} ({size_description}) to {media_file.optimized_path}",
    )
    if tracker is not None:
        tracker.start_job(media_file.source, size_bytes)

    success = False
    try:
        success = optimize_media_file(media_file, tracker)
    except (subprocess.CalledProcessError, OSError) as e:
        log.error(f"Failed to process {media_file.source}: {e}")
    finally:
        if success:
            cleanup_temp_files(media_file, media_file.all_temp_paths)
        else:
            # Keep only the expensive reusable transcode result for the next retry.
            cleanup_temp_files(
                media_file,
                [
                    media_file.local_copy_path,
                    media_file.local_copy_temp_path,
                    media_file.transcode_temp_path,
                    media_file.optimized_pending_path,
                ],
            )
        if tracker is not None:
            tracker.finish_current()

    if success:
        send_notification(
            "Optimization finished",
            f"Finished optimizing {media_file.source} to {media_file.optimized_path}",
        )
    else:
        send_notification(
            "Optimization failed",
            f"Failed to optimize {media_file.source}",
        )
    return success


def consume_jobs(
    jobs: queue.Queue[MediaSourceInfo | None],
    tracker: StatsTracker | None = None,
) -> None:
    try:
        while True:
            media_file = jobs.get()
            try:
                if media_file is None:
                    return
                if tracker is not None:
                    tracker.remove_from_queue(media_file.source)
                try:
                    completed = process_job(media_file, tracker)
                except Exception:
                    log.exception(f"Unexpected error processing {media_file.source}")
                    completed = False
                if not completed:
                    source_registry.release(media_file.source)
            finally:
                jobs.task_done()
    except Exception:
        log.exception("Consumer thread crashed")
        raise


def produce_jobs(
    jobs: queue.Queue[MediaSourceInfo | None],
    stop_event: threading.Event,
    log_orphans: bool = False,
    tracker: StatsTracker | None = None,
) -> None:
    queued = 0
    expected_files: set[Path] = set()
    for media_file in iter_media_files():
        if stop_event.is_set():
            return
        expected_files.add(media_file.optimized_path)
        if not source_registry.claim(media_file.source):
            continue
        if tracker is not None:
            try:
                size_bytes = media_file.size_bytes
            except OSError as e:
                log.warning(f"Failed to stat {media_file.source}: {e}")
                size_bytes = 0
            tracker.enqueue(media_file.source, size_bytes)
        jobs.put(media_file)
        queued += 1

    log.info(f"Finished scanning; queued {queued} media files")
    if log_orphans:
        log_orphaned_output_files(expected_files)


def main() -> None:
    log.info(f"Libraries: {settings.libraries}")
    log.info(f"Output directory: {settings.output_dir}")

    tracker = StatsTracker()
    stats_server: StatsHTTPServer | None = None
    try:
        stats_server = start_stats_server(settings.http_host, settings.http_port, tracker)
        log.info(f"HTTP stats server listening on http://{settings.http_host}:{stats_server.server_port}")
    except OSError as e:
        log.error(f"Failed to start HTTP stats server: {e}")

    send_notification(
        "Optimizerr Started",
        f"Optimizerr has started with libraries: {settings.libraries} and output directory: {settings.output_dir}",
    )

    jobs: queue.Queue[MediaSourceInfo | None] = queue.Queue()
    stop_event = threading.Event()
    consumer = threading.Thread(target=consume_jobs, args=(jobs, tracker), name="consumer")
    consumer.start()

    first_scan = True
    try:
        while not stop_event.is_set():
            if not consumer.is_alive():
                log.error("Consumer thread stopped unexpectedly; shutting down")
                stop_event.set()
                break
            produce_jobs(jobs, stop_event, log_orphans=first_scan, tracker=tracker)
            first_scan = False
            log.info(f"Sleeping for {settings.scan_interval_seconds} seconds before next scan")
            deadline = time.monotonic() + settings.scan_interval_seconds
            while not stop_event.is_set():
                if not consumer.is_alive():
                    log.error("Consumer thread stopped unexpectedly; shutting down")
                    stop_event.set()
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                stop_event.wait(min(1.0, remaining))
    except KeyboardInterrupt:
        log.info("Shutting down")
    finally:
        stop_event.set()
        jobs.put(None)
        consumer.join()
        if stats_server is not None:
            stats_server.shutdown()
            stats_server.server_close()


if __name__ == "__main__":
    main()
