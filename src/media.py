import json
import subprocess
import tempfile
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

from config import settings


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
    def transcode_finished_path(self) -> Path:
        return self.transcode_temp_path.with_suffix(".transcoded")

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
