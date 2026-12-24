import logging
import mimetypes
import queue
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path

import apprise
from rich.logging import RichHandler

from config import settings
from media import MediaSourceInfo


FORMAT = "%(message)s"
logging.basicConfig(
    level="NOTSET", format=FORMAT, datefmt="[%X]", handlers=[RichHandler(rich_tracebacks=True)]
)
log = logging.getLogger("rich")
logging.getLogger("apprise").setLevel(logging.INFO)

HDR_FILTER = "scale=1920:-2,zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
SDR_FILTER = "scale=1920:-2"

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
        for path in library.rglob("*"):
            if not path.is_file():
                continue

            mime_type = mimetypes.guess_type(path)[0]
            if mime_type and mime_type.startswith("video"):
                yield MediaSourceInfo(library=library, source=path)


def log_orphaned_output_files(expected_files: set[Path]) -> None:
    for path in settings.output_dir.rglob("*"):
        if path.is_file() and path not in expected_files:
            log.warning(f"Orphaned file in output directory: {path}")


def ensure_local_copy(media_file: MediaSourceInfo) -> bool:
    """Ensure a finished local copy of the source exists."""
    if media_file.local_copy_finished_path.exists() and media_file.local_copy_finished_path.stat().st_mtime == media_file.source.stat().st_mtime:
        log.info(f"Reusing finished local copy {media_file.local_copy_finished_path}")
        return True

    if media_file.local_copy_temp_path.exists():
        log.info(f"Resuming local copy at {media_file.local_copy_temp_path}")
    else:
        log.info(f"Copying {media_file.source} to local path {media_file.local_copy_temp_path}")

    try:
        subprocess.run(
            [
                "rsync",
                "-a", # So that the mtime is preserved for the check above
                "-c",
                "--partial",
                f"--bwlimit={settings.rsync_bwlimit_kbps}",
                str(media_file.source),
                str(media_file.local_copy_temp_path),
            ],
            check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        log.error(f"Failed to copy {media_file.source} to {media_file.local_copy_temp_path}: {e}")
        return False

    try:
        media_file.local_copy_temp_path.rename(media_file.local_copy_finished_path)
        log.info(f"Renamed {media_file.local_copy_temp_path} to {media_file.local_copy_finished_path}")
    except OSError as e:
        log.error(
            f"Failed to rename {media_file.local_copy_temp_path} to {media_file.local_copy_finished_path}: {e}"
        )
        return False

    return True


def transcode_media_file(media_file: MediaSourceInfo) -> bool:
    """Transcode the finished local copy and mark it as finished."""
    try:
        video_filter = HDR_FILTER if media_file.is_hdr else SDR_FILTER
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        log.error(f"Failed to probe HDR status for {media_file.source}: {e}")
        return False

    if media_file.transcode_temp_path.exists():
        log.info(f"Discarding incomplete transcode {media_file.transcode_temp_path}")

    try:
        log.info(f"Transcoding {media_file.local_copy_finished_path} to {media_file.transcode_temp_path}")
        subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(media_file.local_copy_finished_path),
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
            check=True,
        )
        log.info(f"Finished optimizing {media_file.local_copy_finished_path} to {media_file.transcode_temp_path}")
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        log.error(f"Failed to optimize {media_file.source}: {e}")
        return False

    try:
        media_file.transcode_temp_path.rename(media_file.transcode_finished_path)
        log.info(f"Renamed {media_file.transcode_temp_path} to {media_file.transcode_finished_path}")
    except OSError as e:
        log.error(f"Failed to rename {media_file.transcode_temp_path} to {media_file.transcode_finished_path}: {e}")
        return False

    return True


def ensure_transcode(media_file: MediaSourceInfo) -> bool:
    """Ensure a finished transcode exists, reusing any completed intermediate files."""
    if media_file.transcode_finished_path.exists():
        log.info(f"Reusing finished transcode {media_file.transcode_finished_path}")
        return True

    if not ensure_local_copy(media_file):
        return False

    return transcode_media_file(media_file)


def publish_optimized_file(media_file: MediaSourceInfo) -> bool:
    """Copy the finished transcode to the output directory and finalize it."""
    media_file.optimized_pending_path.parent.mkdir(parents=True, exist_ok=True)
    expected_size = media_file.transcode_finished_path.stat().st_size
    pending_exists = media_file.optimized_pending_path.exists()
    if pending_exists and media_file.optimized_pending_path.stat().st_size == expected_size:
        log.info(f"Reusing completed pending copy {media_file.optimized_pending_path}")
    else:
        if pending_exists:
            log.info(f"Resuming copy to {media_file.optimized_pending_path}")
        else:
            log.info(f"Copying {media_file.transcode_finished_path} to {media_file.optimized_pending_path}")
        try:
            subprocess.run(
                [
                    "rsync",
                    "--inplace", # SMB behaves weird with partial file writes
                    "-c",
                    f"--bwlimit={settings.rsync_bwlimit_kbps}",
                    str(media_file.transcode_finished_path),
                    str(media_file.optimized_pending_path),
                ],
                check=True,
            )
            log.info(f"Copied {media_file.transcode_finished_path} to {media_file.optimized_pending_path}")
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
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


def cleanup_incomplete_transcode(media_file: MediaSourceInfo) -> None:
    """Remove a partial transcode; a partial local copy is kept so rsync can resume it."""
    path = media_file.transcode_temp_path
    if path.exists():
        try:
            path.unlink()
        except OSError as e:
            log.error(f"Failed to remove temp file {path}: {e}")


def optimize_media_file(media_file: MediaSourceInfo) -> bool:
    if not media_file.is_4k_or_higher:
        log.info(f"Skipping non-4K file: {media_file.source}")
        return False

    media_file.local_copy_temp_path.parent.mkdir(parents=True, exist_ok=True)
    media_file.transcode_temp_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        if media_file.optimized_path.exists():
            log.info(f"Already optimized: {media_file.optimized_path}")
            return True

        if not ensure_transcode(media_file):
            return False

        return publish_optimized_file(media_file)
    finally:
        cleanup_incomplete_transcode(media_file)


def process_job(media_file: MediaSourceInfo) -> None:
    """
    Process a single media file for optimization.

    1. rsync `source` to `local_copy_temp_path`, then rename to `local_copy_finished_path`.
    2. Transcode `local_copy_finished_path` to `transcode_temp_path`.
    3. Atomically rename the transcoded file from `transcode_temp_path` to `transcode_finished_path`.
    4. Rsync `transcode_finished_path` to `optimized_pending_path`.
    5. Atomically rename the optimized file from `optimized_pending_path` to `optimized_path`.
    """
    try:
        if not media_file.is_4k_or_higher:
            return
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        log.error(f"Failed to probe {media_file.source}: {e}")
        return

    log.info(f"Optimizing file {media_file.source} to {media_file.optimized_path}")
    send_notification(
        "Optimization started",
        f"Started optimizing {media_file.source} to {media_file.optimized_path}",
    )

    success = optimize_media_file(media_file)
    if success:
        send_notification(
            "Optimization finished",
            f"Finished optimizing {media_file.source} to {media_file.optimized_path}",
        )

        # Clean up all temporary files
        for path in media_file.all_temp_paths:
            if path.exists():
                try:
                    path.unlink(missing_ok=True)
                except OSError as e:
                    log.error(f"Failed to remove temp file {path}: {e}")
    else:
        send_notification(
            "Optimization failed",
            f"Failed to optimize {media_file.source}",
        )


def consume_jobs(jobs: queue.Queue[MediaSourceInfo | None], stop_event: threading.Event) -> None:
    seen_sources: set[Path] = set()
    processed_jobs = 0
    while True:
        media_file = jobs.get()
        try:
            if media_file is None:
                return
            if media_file.source in seen_sources:
                continue
            seen_sources.add(media_file.source)
            process_job(media_file)
            processed_jobs += 1
            if settings.max_jobs is not None and processed_jobs >= settings.max_jobs:
                stop_event.set()
                return
        finally:
            jobs.task_done()


def produce_jobs(
    jobs: queue.Queue[MediaSourceInfo | None],
    stop_event: threading.Event,
    log_orphans: bool = False,
) -> None:
    queued = 0
    expected_files: set[Path] = set()
    for media_file in iter_media_files():
        if stop_event.is_set():
            return
        expected_files.add(media_file.optimized_path)
        jobs.put(media_file)
        queued += 1

    log.info(f"Finished scanning; queued {queued} media files")
    if log_orphans:
        log_orphaned_output_files(expected_files)


def main() -> None:
    log.info(f"Libraries: {settings.libraries}")
    log.info(f"Output directory: {settings.output_dir}")

    send_notification(
        "Optimizerr Started",
        f"Optimizerr has started with libraries: {settings.libraries} and output directory: {settings.output_dir}",
    )

    jobs: queue.Queue[MediaSourceInfo | None] = queue.Queue()
    stop_event = threading.Event()
    consumer = threading.Thread(target=consume_jobs, args=(jobs, stop_event), name="consumer")
    consumer.start()

    first_scan = True
    try:
        while not stop_event.is_set():
            produce_jobs(jobs, stop_event, log_orphans=first_scan)
            first_scan = False
            log.info(f"Sleeping for {settings.scan_interval_seconds} seconds before next scan")
            stop_event.wait(settings.scan_interval_seconds)
    except KeyboardInterrupt:
        log.info("Shutting down")
    finally:
        stop_event.set()
        jobs.put(None)
        consumer.join()


if __name__ == "__main__":
    main()
