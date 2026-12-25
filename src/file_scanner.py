import logging
import mimetypes
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from media import MediaSourceInfo, probe_media_file

log = logging.getLogger(__name__)


class VideoFileScanner:
    @dataclass(frozen=True)
    class __CacheItem:
        path: Path
        last_modified: float
        last_size: int

    def __init__(
        self,
        sources: list[Path],
        rescan_interval_seconds: int,
        callback: Callable[[MediaSourceInfo], bool],
        on_scan_complete: Callable[[], None] | None = None,
    ):
        if not sources:
            raise ValueError("sources list cannot be empty")
        if rescan_interval_seconds <= 0:
            raise ValueError("rescan_interval_seconds must be positive")

        for source in sources:
            if not source.is_absolute():
                raise ValueError(f"Directory is not absolute: {source}")
            if not source.exists():
                raise ValueError(f"Directory does not exist: {source}")
            if not source.is_dir():
                raise ValueError(f"Path is not a directory: {source}")
            if not os.access(source, os.R_OK):
                raise ValueError(f"Directory is not readable: {source}")

        self.sources = sources
        self.rescan_interval_seconds = rescan_interval_seconds
        self.callback = callback
        self.on_scan_complete = on_scan_complete
        self._file_cache: set[VideoFileScanner.__CacheItem] = set()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def scan_once(self) -> int:
        """Scan all sources once and return the number of newly queued video files."""
        next_cache: set[VideoFileScanner.__CacheItem] = set()
        scan_complete = True
        queued = 0

        for source in self.sources:
            log.info(f"Scanning source directory: {source}")
            if self._stop_event.is_set():
                return queued

            try:
                for path in source.rglob("*"):
                    log.info(f"Checking file: {path}")
                    if self._stop_event.is_set():
                        return queued

                    try:
                        if not path.is_file():
                            continue
                        mime_type = mimetypes.guess_type(path)[0]
                        if not mime_type or not mime_type.startswith("video"):
                            continue
                    except OSError as e:
                        log.warning(f"Failed to inspect {path}: {e}")
                        continue

                    log.info(f"Found video file: {path}")
                    try:
                        stat = path.stat()
                    except OSError as e:
                        log.warning(f"Failed to stat {path}: {e}")
                        continue

                    cache_item = VideoFileScanner.__CacheItem(path, stat.st_mtime, stat.st_size)
                    if cache_item in self._file_cache:
                        next_cache.add(cache_item)
                        log.info(f"Video file already in cache: {path}")
                        continue

                    log.info(f"Adding new video file to cache: {path}")
                    try:
                        media_file = probe_media_file(source, path)
                        accepted = self.callback(media_file)
                    except Exception:
                        log.exception(f"Error handling video file: {path}")
                        continue
                    if not accepted:
                        log.info(f"Video file not accepted yet; will retry on next scan: {path}")
                        continue
                    self._file_cache.add(cache_item)
                    next_cache.add(cache_item)
                    queued += 1
            except OSError as e:
                scan_complete = False
                log.error(f"Failed to scan source directory {source}: {e}")

        if scan_complete:
            self._file_cache = next_cache
            if self.on_scan_complete is not None:
                try:
                    self.on_scan_complete()
                except Exception:
                    log.exception("Error in scan complete callback")

        return queued

    def __scan_thread(self) -> None:
        log.info("Starting scan thread")
        try:
            while not self._stop_event.is_set():
                self.scan_once()
                self._stop_event.wait(self.rescan_interval_seconds)
        except Exception as e:
            log.error("Error in scan thread", exc_info=e)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        thread = threading.Thread(target=self.__scan_thread, name="file-scanner", daemon=True)
        thread.start()
        self._thread = thread

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join()

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()
