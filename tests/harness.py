from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from media import MediaSourceInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"


class MediaStream(TypedDict, total=False):
    codec_type: str
    codec_name: str
    width: int
    height: int
    pix_fmt: str
    channels: int
    color_space: str
    color_transfer: str
    color_primaries: str


class MediaFormat(TypedDict):
    format_name: str


class MediaInfo(TypedDict):
    format: MediaFormat
    streams: list[MediaStream]


def run_checked(command: list[str], *, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=timeout)


def generate_test_video(
    path: Path,
    *,
    width: int,
    height: int,
    hdr: bool = False,
    duration_seconds: float = 1.0,
) -> Path:
    """Generate a short synthetic video with a stereo audio track."""
    path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size={width}x{height}:rate=2:duration={duration_seconds}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:sample_rate=48000:duration={duration_seconds}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-ac",
        "2",
        "-shortest",
    ]
    if hdr:
        command += [
            "-color_range",
            "tv",
            "-color_primaries",
            "bt2020",
            "-color_trc",
            "smpte2084",
            "-colorspace",
            "bt2020nc",
            "-x264-params",
            "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc",
        ]
    command.append(str(path))
    run_checked(command)
    return path


def probe_media(path: Path) -> MediaInfo:
    result = run_checked(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ]
    )
    info: MediaInfo = json.loads(result.stdout)
    return info


def stream_of_type(media_info: MediaInfo, codec_type: str) -> MediaStream:
    return next(stream for stream in media_info["streams"] if stream.get("codec_type") == codec_type)


def assert_optimized_output(path: Path, *, hdr: bool = False) -> MediaInfo:
    """Verify the final file is a 1080p H.264/AAC MP4 encoded as expected."""
    assert path.is_file(), f"Expected optimized media at {path}"
    media_info = probe_media(path)
    video = stream_of_type(media_info, "video")
    audio = stream_of_type(media_info, "audio")

    assert "mp4" in media_info["format"]["format_name"]
    assert video.get("codec_name") == "h264"
    assert (video.get("width"), video.get("height")) == (1920, 1080)
    assert video.get("pix_fmt") == "yuv420p"
    assert audio.get("codec_name") == "aac"
    assert audio.get("channels") == 2

    if hdr:
        assert video.get("color_space") == "bt709"
        assert video.get("color_transfer") == "bt709"
        assert video.get("color_primaries") == "bt709"

    return media_info


@dataclass
class AppHarness:
    tmp_path: Path
    library: Path
    output_dir: Path
    temp_root: Path

    def add_source(self, video: Path, relative_path: str = "Movie.mkv") -> MediaSourceInfo:
        from media import probe_media_file

        destination = self.library / relative_path
        self.copy_file(video, destination)
        return probe_media_file(self.library, destination)

    @staticmethod
    def copy_file(source: Path, destination: Path) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        return destination

    @staticmethod
    def write_bytes_at(path: Path, data: bytes) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path


def make_source_info(
    library: Path,
    source: Path,
    *,
    duration_seconds: float = 0.0,
    is_hdr: bool = False,
    is_4k_or_higher: bool = False,
    probe_error: str | None = None,
) -> MediaSourceInfo:
    from media import MediaSourceInfo

    stat = source.stat()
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
