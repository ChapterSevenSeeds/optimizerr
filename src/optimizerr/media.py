from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Ctrl+C in a terminal also reaches child processes. Without this, stopping Optimizerr
# makes ffmpeg fail, which looks like a problem with the file.
DETACHED: dict[str, Any] = (
    {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    if sys.platform == "win32"
    else {"start_new_session": True}
)


@dataclass(frozen=True)
class MediaInfo:
    width: int
    height: int
    duration_seconds: float
    is_hdr: bool


def probe(path: Path) -> MediaInfo:
    """Read a video's properties with ffprobe."""
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-of", "json", "-show_streams", "-show_format", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        **DETACHED,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {result.stderr.strip()}")
    info = json.loads(result.stdout)
    video = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    if video is None:
        raise RuntimeError("File has no video stream")
    return MediaInfo(
        width=video.get("width", 0),
        height=video.get("height", 0),
        duration_seconds=float(info["format"].get("duration", 0)),
        is_hdr=video.get("color_space") in ("bt2020", "bt2020nc"),
    )
