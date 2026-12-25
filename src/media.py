from __future__ import annotations

import json
import subprocess
import tempfile
from dataclasses import dataclass
from functools import cached_property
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


@dataclass
class MediaSourceInfo:
    library: Path
    source: Path

    @cached_property
    def library_name(self) -> str:
        return self.library.name

    @cached_property
    def size_bytes(self) -> int:
        return self.source.stat().st_size

    @cached_property
    def source_folder_stub(self) -> Path:
        return (self.library_name / self.source.relative_to(self.library)).parent

    @cached_property
    def optimized_path(self) -> Path:
        """The final optimized path for the media file."""
        return (settings.output_dir / self.source_folder_stub / f"{self.source.stem} - 1080p.mp4").resolve()

    @cached_property
    def optimized_pending_path(self) -> Path:
        """The pending optimized path for the media file."""
        return self.optimized_path.with_suffix(".pending")

    @cached_property
    def local_copy_path(self) -> Path:
        """The path of the completed local copy of the source."""
        return (Path(tempfile.gettempdir()) / "optimizerr" / self.source_folder_stub / self.source.name).resolve()

    @cached_property
    def local_copy_temp_path(self) -> Path:
        """The path used while the local copy is still being synced."""
        return self.local_copy_path.with_name(f"{self.local_copy_path.name}.partial")

    @cached_property
    def transcode_temp_path(self) -> Path:
        return self.local_copy_path.with_name(f"{self.local_copy_path.name}.transcoding")

    @cached_property
    def transcode_finished_path(self) -> Path:
        return self.local_copy_path.with_name(f"{self.local_copy_path.name}.transcoded")

    @cached_property
    def all_temp_paths(self) -> list[Path]:
        return [
            self.local_copy_path,
            self.local_copy_temp_path,
            self.transcode_temp_path,
            self.transcode_finished_path,
            self.optimized_pending_path,
        ]

    @cached_property
    def ffprobe_info(self) -> FFProbeInfo:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(self.source)],
            check=True,
            capture_output=True,
            text=True,
        )
        info: FFProbeInfo = json.loads(result.stdout)
        return info

    @cached_property
    def duration_seconds(self) -> float:
        format_info = self.ffprobe_info.get("format")
        if format_info is None:
            return 0.0
        raw_duration = format_info.get("duration")
        if raw_duration is None:
            return 0.0
        try:
            return float(raw_duration)
        except ValueError:
            return 0.0

    @cached_property
    def is_hdr(self) -> bool:
        video_streams = [stream for stream in self.ffprobe_info["streams"] if stream.get("codec_type") == "video"]
        if not video_streams:
            return False
        color_space = video_streams[0].get("color_space")
        return color_space in ("bt2020", "bt2020nc")

    @cached_property
    def is_4k_or_higher(self) -> bool:
        video_streams = [stream for stream in self.ffprobe_info["streams"] if stream.get("codec_type") == "video"]
        if not video_streams:
            return False
        width = video_streams[0].get("width")
        height = video_streams[0].get("height")
        return (width is not None and width >= 3840) or (height is not None and height >= 2160)
