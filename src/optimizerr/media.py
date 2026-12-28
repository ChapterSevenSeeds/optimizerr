from __future__ import annotations

import json
import re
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


# How audio tracks are labeled. DVO, MVO and AVO are kinds of Russian voice-overs.
COMMENTARY_TITLE = re.compile(r"comment|descripti", re.IGNORECASE)
DUB_TITLE = re.compile(r"\bdub|\b[dma]vo\b|дубл", re.IGNORECASE)


@dataclass(frozen=True)
class MediaInfo:
    width: int
    height: int
    duration_seconds: float
    is_hdr: bool
    # Counts audio tracks only, so 0 is the first one.
    best_audio: int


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
    audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
    return MediaInfo(
        width=video.get("width", 0),
        height=video.get("height", 0),
        duration_seconds=float(info["format"].get("duration", 0)),
        is_hdr=video.get("color_space") in ("bt2020", "bt2020nc"),
        best_audio=find_best_audio(audio),
    )


def find_best_audio(tracks: list[dict[str, Any]]) -> int:
    """Return the position of the track most likely wanted: English, else the original language.

    The default track of a file cannot be trusted, because it often is a dub.
    """

    def rank(position: int) -> tuple[bool | int, ...]:
        track = tracks[position]
        tags = track.get("tags", {})
        title = tags.get("title", "")
        flags = track.get("disposition", {})
        is_commentary = (
            flags.get("comment") or flags.get("visual_impaired") or COMMENTARY_TITLE.search(title)
        )
        return (
            not is_commentary,
            tags.get("language") in ("eng", "en"),
            not (flags.get("dub") or DUB_TITLE.search(title)),
            flags.get("default", 0),
            track.get("channels", 0),
        )

    return max(range(len(tracks)), key=rank, default=0)
