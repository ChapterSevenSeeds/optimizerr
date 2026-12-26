from __future__ import annotations

import json
import logging
import mimetypes
import shutil
import subprocess
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

from config import settings

log = logging.getLogger(f"optimizerr.{__name__}")


def _temp_root() -> Path:
    return Path(tempfile.gettempdir()) / "optimizerr"


def _has_same_stem_video_sibling(source: Path) -> bool:
    try:
        candidates = list(source.parent.iterdir())
    except OSError:
        return False
    for candidate in candidates:
        if candidate.name == source.name or candidate.stem != source.stem:
            continue
        try:
            if not candidate.is_file():
                continue
        except OSError:
            continue
        mime_type = mimetypes.guess_type(candidate.name)[0]
        if mime_type and mime_type.startswith("video"):
            return True
    return False


class FFProbeStream(TypedDict, total=False):
    codec_type: str
    color_space: str
    width: int
    height: int


class FFProbeFormat(TypedDict, total=False):
    duration: str


class FFProbeInfo(TypedDict):
    streams: list[FFProbeStream]
    format: FFProbeFormat


@dataclass(frozen=True)
class MediaSourceInfo:
    library: Path
    source: Path

    @property
    def library_name(self) -> str:
        return self.library.name

    @property
    def source_folder_stub(self) -> Path:
        return (self.library_name / self.source.relative_to(self.library)).parent

    @property
    def optimized_path(self) -> Path:
        """The final optimized path for the media file."""
        filename = (
            f"{self.source.name} - 1080p.mp4"
            if _has_same_stem_video_sibling(self.source)
            else f"{self.source.stem} - 1080p.mp4"
        )
        return (settings.output_dir / self.source_folder_stub / filename).resolve()

    @property
    def optimized_pending_path(self) -> Path:
        """The pending optimized path for the media file."""
        return self.optimized_path.with_suffix(".pending")

    @property
    def local_copy_path(self) -> Path:
        """The path of the completed local copy of the source."""
        return (_temp_root() / self.source_folder_stub / self.source.name).resolve()

    @property
    def local_copy_temp_path(self) -> Path:
        """The path used while the local copy is still being synced."""
        return self.local_copy_path.with_name(f"{self.local_copy_path.name}.partial")

    @property
    def transcode_temp_path(self) -> Path:
        return self.local_copy_path.with_name(f"{self.local_copy_path.name}.transcoding")

    @property
    def transcode_finished_path(self) -> Path:
        return self.local_copy_path.with_name(f"{self.local_copy_path.name}.transcoded")

    @property
    def all_temp_paths(self) -> list[Path]:
        return [
            self.local_copy_path,
            self.local_copy_temp_path,
            self.transcode_temp_path,
            self.transcode_finished_path,
            self.optimized_pending_path,
        ]


def purge_temp_artifacts() -> None:
    """Remove unverified temporary artifacts left over from a previous process."""
    root = _temp_root()
    if not root.exists():
        return
    try:
        shutil.rmtree(root)
    except OSError as e:
        log.warning(f"Failed to purge temporary artifacts at {root}: {e}")


def _remove_paths(paths: Iterable[Path], *, strict: bool) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            if strict:
                raise
            log.warning(f"Failed to remove temporary file {path}: {e}")


def invalidate_media_artifacts(media_file: MediaSourceInfo) -> None:
    """Strictly remove all derived files for an obsolete source version."""
    _remove_paths([*media_file.all_temp_paths, media_file.optimized_path], strict=True)


def cleanup_temp_artifacts(
    media_file: MediaSourceInfo,
    *,
    keep_transcode_finished: bool = False,
) -> None:
    """Best-effort cleanup of temporary files, logging removal failures."""
    paths = media_file.all_temp_paths
    if keep_transcode_finished:
        paths = [path for path in paths if path != media_file.transcode_finished_path]
    _remove_paths(paths, strict=False)


@dataclass(frozen=True)
class MediaProbeInfo:
    duration_seconds: float
    is_hdr: bool
    is_4k_or_higher: bool


def probe_media_file(source: Path) -> MediaProbeInfo:
    """Probe source metadata when the job is about to use it."""
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(source)],
        check=True,
        capture_output=True,
        text=True,
    )
    info: FFProbeInfo = json.loads(result.stdout)
    format_info = info.get("format")
    raw_duration = format_info.get("duration") if format_info is not None else None
    try:
        duration_seconds = float(raw_duration) if raw_duration is not None else 0.0
    except ValueError:
        duration_seconds = 0.0
    video_streams = [stream for stream in info.get("streams", []) if stream.get("codec_type") == "video"]
    first_video = video_streams[0] if video_streams else None
    width = first_video.get("width") if first_video is not None else None
    height = first_video.get("height") if first_video is not None else None
    color_space = first_video.get("color_space") if first_video is not None else None
    return MediaProbeInfo(
        duration_seconds=duration_seconds,
        is_hdr=color_space in ("bt2020", "bt2020nc"),
        is_4k_or_higher=(width is not None and width >= 3840) or (height is not None and height >= 2160),
    )
