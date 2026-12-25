from __future__ import annotations

import json
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

from config import settings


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
    size_bytes: int
    modified_ns: int
    duration_seconds: float
    is_hdr: bool
    is_4k_or_higher: bool
    probe_error: str | None = None

    @property
    def library_name(self) -> str:
        return self.library.name

    @property
    def source_version(self) -> tuple[int, int]:
        return (self.modified_ns, self.size_bytes)

    @property
    def source_folder_stub(self) -> Path:
        return (self.library_name / self.source.relative_to(self.library)).parent

    @property
    def optimized_path(self) -> Path:
        """The final optimized path for the media file."""
        return (settings.output_dir / self.source_folder_stub / f"{self.source.stem} - 1080p.mp4").resolve()

    @property
    def optimized_pending_path(self) -> Path:
        """The pending optimized path for the media file."""
        return self.optimized_path.with_suffix(".pending")

    @property
    def local_copy_path(self) -> Path:
        """The path of the completed local copy of the source."""
        return (Path(tempfile.gettempdir()) / "optimizerr" / self.source_folder_stub / self.source.name).resolve()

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


def probe_media_file(library: Path, source: Path) -> MediaSourceInfo:
    """Read source metadata eagerly, capturing ffprobe failures on the snapshot."""
    stat = source.stat()
    duration_seconds = 0.0
    is_hdr = False
    is_4k_or_higher = False
    probe_error: str | None = None
    try:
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
        is_hdr = color_space in ("bt2020", "bt2020nc")
        is_4k_or_higher = (width is not None and width >= 3840) or (height is not None and height >= 2160)
    except Exception as e:
        probe_error = str(e) or type(e).__name__
    return MediaSourceInfo(
        library=library,
        source=source,
        size_bytes=stat.st_size,
        modified_ns=stat.st_mtime_ns,
        duration_seconds=duration_seconds,
        is_hdr=is_hdr,
        is_4k_or_higher=is_4k_or_higher,
        probe_error=probe_error,
    )
