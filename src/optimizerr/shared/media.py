from __future__ import annotations

import json
import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(f"optimizerr.{__name__}")

HDR_FILTER = (
    "scale=1920:-2,zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
)
SDR_FILTER = "scale=1920:-2"

# Explicit list: mimetypes misses containers such as .mkv depending on the OS
# MIME database (Python has no built-in entry for it, and slim containers ship
# no /etc/mime.types).
VIDEO_EXTENSIONS = frozenset(
    {
        ".3gp",
        ".asf",
        ".avi",
        ".divx",
        ".f4v",
        ".flv",
        ".m2ts",
        ".m4v",
        ".mk3d",
        ".mks",
        ".mkv",
        ".mov",
        ".mp4",
        ".mpeg",
        ".mpg",
        ".mts",
        ".ogm",
        ".ogv",
        ".ts",
        ".vob",
        ".webm",
        ".wmv",
    }
)


def is_video_file(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXTENSIONS


def format_size(num_bytes: int) -> str:
    if num_bytes >= 1024**4:
        return f"{num_bytes / 1024**4:.1f} TiB ({num_bytes} bytes)"
    if num_bytes >= 1024**3:
        return f"{num_bytes / 1024**3:.1f} GiB ({num_bytes} bytes)"
    if num_bytes >= 1024**2:
        return f"{num_bytes / 1024**2:.1f} MiB ({num_bytes} bytes)"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.1f} KiB ({num_bytes} bytes)"
    return f"{num_bytes} B ({num_bytes} bytes)"


def has_same_stem_video_sibling(source: Path) -> bool:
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
        if is_video_file(candidate):
            return True
    return False


def canonical_output_path(output_dir: Path, library: Path, source: Path) -> Path:
    """The one clean Plex-friendly output path for a source file."""
    relative_parent = source.relative_to(library).parent
    base = output_dir / library.name / relative_parent
    return (base / f"{source.stem} - 1080p.mp4").resolve()


def output_candidates(output_dir: Path, library: Path, source: Path) -> list[Path]:
    """Paths that may already hold a transcoded output for this source.

    The canonical clean name is always first. The source-name variant (which
    includes the original extension) is only checked so existing v1 outputs
    can still be recognized; it is never used as a target for new transcodes.
    """
    canonical = canonical_output_path(output_dir, library, source)
    legacy = canonical.with_name(f"{source.name} - 1080p.mp4").resolve()
    return [canonical] if legacy == canonical else [canonical, legacy]


def pending_path_for(output_path: Path) -> Path:
    return output_path.with_name(f"{output_path.name}.pending")


@dataclass(frozen=True)
class MediaProbeInfo:
    duration_seconds: float
    is_hdr: bool
    is_4k_or_higher: bool


def probe_media_file(source: Path) -> MediaProbeInfo:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_streams",
            "-show_format",
            str(source),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    info = json.loads(result.stdout)
    format_info = info.get("format") or {}
    raw_duration = format_info.get("duration")
    try:
        duration_seconds = float(raw_duration) if raw_duration is not None else 0.0
    except (TypeError, ValueError):
        duration_seconds = 0.0
    video_streams = [
        stream for stream in info.get("streams", []) if stream.get("codec_type") == "video"
    ]
    first_video = video_streams[0] if video_streams else {}
    width = first_video.get("width")
    height = first_video.get("height")
    color_space = first_video.get("color_space")
    return MediaProbeInfo(
        duration_seconds=duration_seconds,
        is_hdr=color_space in ("bt2020", "bt2020nc"),
        is_4k_or_higher=(width is not None and width >= 3840)
        or (height is not None and height >= 2160),
    )


def build_ffmpeg_command(
    input_path: Path,
    output_path: Path,
    *,
    is_hdr: bool,
) -> list[str]:
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostats",
        "-progress",
        "pipe:1",
        "-y",
        "-i",
        str(input_path),
        "-c:v",
        "libx264",
        "-preset",
        "slow",
        "-c:a",
        "aac",
        "-ac",
        "2",
        "-vf",
        HDR_FILTER if is_hdr else SDR_FILTER,
        "-b:v",
        "2M",
        "-f",
        "mp4",
        str(output_path),
    ]
