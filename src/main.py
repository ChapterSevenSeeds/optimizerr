import json
import logging
import mimetypes
import queue
import subprocess
import tempfile
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Annotated, Any

import apprise
from pydantic import BeforeValidator, field_validator
from pydantic_settings import BaseSettings, NoDecode
from rich.logging import RichHandler


FORMAT = "%(message)s"
logging.basicConfig(
    level="NOTSET", format=FORMAT, datefmt="[%X]", handlers=[RichHandler(rich_tracebacks=True)]
)
log = logging.getLogger("rich")

type PathList = Annotated[list[Path], NoDecode, BeforeValidator(lambda v: [Path(p.strip()) for p in v.split(",") if p.strip()] if isinstance(v, str) else v)]
type NotificationUrlList = Annotated[list[str], NoDecode, BeforeValidator(lambda v: [u.strip() for u in v.split(",") if u.strip()] if isinstance(v, str) else v)]

HDR_FILTER = "scale=1920:-2,zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
SDR_FILTER = "scale=1920:-2"


@dataclass
class MediaSourceInfo:
    library: Path
    source: Path

    @cached_property
    def library_name(self) -> str:
        return self.library.name

    @cached_property
    def optimized_path_relative(self) -> Path:
        return self.source.relative_to(self.library).with_name(f"{self.source.stem} - 1080p.mp4")

    @cached_property
    def optimized_path(self) -> Path:
        return (settings.output_dir / self.library_name / self.optimized_path_relative).resolve()

    @cached_property
    def optimized_pending_path(self) -> Path:
        return self.optimized_path.with_suffix(".pending")

    @cached_property
    def local_copy_path(self) -> Path:
        # Copy the source locally first so ffmpeg is not bound by SMB read speed.
        relative = self.source.relative_to(self.library)
        return (Path(tempfile.gettempdir()) / "source-copies" / self.library_name / relative).resolve()

    @cached_property
    def transcode_temp_path(self) -> Path:
        return (Path(tempfile.gettempdir()) / self.library_name / self.optimized_path_relative).resolve()

    @cached_property
    def ffprobe_info(self) -> dict[str, Any]:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(self.source)],
            check=True,
            capture_output=True,
            text=True,
        )
        return json.loads(result.stdout)

    @cached_property
    def is_hdr(self) -> bool:
        video_streams = [stream for stream in self.ffprobe_info["streams"] if stream["codec_type"] == "video"]
        if not video_streams:
            return False
        color_space = video_streams[0].get("color_space")
        return color_space in ("bt2020", "bt2020nc")

    @cached_property
    def is_4k_or_higher(self) -> bool:
        video_streams = [stream for stream in self.ffprobe_info["streams"] if stream["codec_type"] == "video"]
        if not video_streams:
            return False
        width = video_streams[0].get("width")
        height = video_streams[0].get("height")
        return (width is not None and width >= 3840) or (height is not None and height >= 2160)


class Settings(BaseSettings):
    # Library name is inferred as the last path segment
    libraries: PathList
    output_dir: Path
    scan_interval_seconds: int = 300
    rsync_bwlimit_kbps: int = 20000
    max_jobs: int | None = None
    notification_urls: NotificationUrlList = []

    @staticmethod
    def check_path(path: Path):
        if not path.is_absolute() or not path.exists():
            raise ValueError(f"{path} must be absolute and exist")
        return path

    @field_validator("libraries")
    @classmethod
    def check_data_dir(cls, v: PathList) -> PathList:
        return [cls.check_path(p) for p in v]

    @field_validator("output_dir")
    @classmethod
    def check_output_dir(cls, v: Path) -> Path:
        return cls.check_path(v)


settings = Settings()  # type: ignore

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


def cleanup_dangling_files(media_file: MediaSourceInfo) -> None:
    for path in (
        media_file.local_copy_path,
        media_file.transcode_temp_path,
        media_file.optimized_pending_path,
    ):
        if not path.exists():
            continue

        log.warning(f"Removing leftover file: {path}")
        try:
            path.unlink()
        except OSError as e:
            log.error(f"Failed to remove leftover file {path}: {e}")


def optimize_media_file(media_file: MediaSourceInfo) -> bool:
    try:
        video_filter = HDR_FILTER if media_file.is_hdr else SDR_FILTER
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        log.error(f"Failed to probe HDR status for {media_file.source}: {e}")
        return False

    media_file.local_copy_path.parent.mkdir(parents=True, exist_ok=True)
    media_file.transcode_temp_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        try:
            log.info(f"Copying {media_file.source} to local path {media_file.local_copy_path}")
            subprocess.run(
                [
                    "rsync",
                    "-a",
                    "--partial",
                    "--info=progress2",
                    f"--bwlimit={settings.rsync_bwlimit_kbps}",
                    str(media_file.source),
                    str(media_file.local_copy_path),
                ],
                check=True,
            )
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            log.error(f"Failed to copy {media_file.source} to {media_file.local_copy_path}: {e}")
            return False

        try:
            subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-stats",
                    "-stats_period",
                    "10",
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
                    str(media_file.transcode_temp_path),
                ],
                check=True,
            )
            log.info(f"Finished optimizing {media_file.local_copy_path} to {media_file.transcode_temp_path}")
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            log.error(f"Failed to optimize {media_file.source}: {e}")
            return False

        media_file.optimized_pending_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.run(
                [
                    "rsync",
                    "-a",
                    "--partial",
                    "--delay-updates",
                    "--info=progress2",
                    f"--bwlimit={settings.rsync_bwlimit_kbps}",
                    str(media_file.transcode_temp_path),
                    str(media_file.optimized_pending_path),
                ],
                check=True,
            )
            log.info(f"Copied {media_file.transcode_temp_path} to {media_file.optimized_pending_path}")
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            log.error(f"Failed to copy {media_file.transcode_temp_path} to {media_file.optimized_pending_path}: {e}")
            return False

        try:
            media_file.optimized_pending_path.rename(media_file.optimized_path)
            log.info(f"Renamed {media_file.optimized_pending_path} to {media_file.optimized_path}")
        except OSError as e:
            log.error(f"Failed to rename {media_file.optimized_pending_path} to {media_file.optimized_path}: {e}")
            return False

        return True
    finally:
        for path in (media_file.local_copy_path, media_file.transcode_temp_path):
            if path.exists():
                try:
                    path.unlink()
                except OSError as e:
                    log.error(f"Failed to remove temp file {path}: {e}")


def process_job(media_file: MediaSourceInfo) -> None:
    cleanup_dangling_files(media_file)

    if media_file.optimized_path.exists():
        log.debug(f"Already optimized: {media_file.source}")
        return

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

    if optimize_media_file(media_file):
        send_notification(
            "Optimization finished",
            f"Finished optimizing {media_file.source} to {media_file.optimized_path}",
        )
    else:
        send_notification(
            "Optimization finished",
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
