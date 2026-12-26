from __future__ import annotations

import math
import re
from collections.abc import Callable

from .models import ProgressContract, ProgressUnit

_FFMPEG_SPEED_RE = re.compile(r"^([\d.]+)x$")


def compute_eta(processed: float, total: float, elapsed_seconds: float) -> float | None:
    remaining = total - processed
    if remaining <= 0:
        return 0.0
    if processed <= 0 or elapsed_seconds <= 0:
        return None
    rate = processed / elapsed_seconds
    if rate <= 0:
        return None
    return remaining / rate


def progress_contract(
    unit: ProgressUnit,
    processed: float,
    total: float,
    eta_seconds: float | None,
) -> ProgressContract:
    percent: float | None = None
    if total > 0:
        raw_percent = max(0.0, min(100.0, processed / total * 100.0))
        percent = round(raw_percent, 2) if math.isfinite(raw_percent) else None
    rounded_eta: float | None = None
    if eta_seconds is not None and math.isfinite(eta_seconds):
        rounded_eta = round(max(0.0, eta_seconds), 2)
    return ProgressContract(
        unit=unit,
        processed=round(processed, 2),
        total=round(total, 2),
        percent=percent,
        eta_seconds=rounded_eta,
    )


def parse_ffmpeg_timestamp(value: str) -> float | None:
    try:
        hours, minutes, seconds = value.split(":")
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except ValueError:
        return None


class FfmpegProgressParser:
    """Incremental parser for ffmpeg's `-progress pipe:1` key/value output."""

    def __init__(
        self,
        duration_seconds: float,
        on_progress: Callable[[float, float, float | None], None],
    ) -> None:
        self.duration_seconds = duration_seconds
        self.on_progress = on_progress
        self.out_time_seconds = 0.0
        self.speed: float | None = None

    def feed_line(self, line: str) -> None:
        line = line.strip()
        if "=" not in line:
            return
        key, raw_value = line.split("=", 1)
        key = key.strip()
        value = raw_value.strip()
        if key == "out_time_us" and value not in ("N/A", ""):
            try:
                self.out_time_seconds = float(value) / 1_000_000.0
            except ValueError:
                pass
        elif key == "out_time":
            parsed = parse_ffmpeg_timestamp(value)
            if parsed is not None:
                self.out_time_seconds = parsed
        elif key == "speed":
            match = _FFMPEG_SPEED_RE.match(value)
            if match is not None:
                self.speed = float(match.group(1))
        elif key == "progress":
            if value == "end":
                if self.duration_seconds > 0:
                    self.on_progress(self.duration_seconds, self.duration_seconds, 0.0)
                else:
                    self.on_progress(self.out_time_seconds, self.duration_seconds, None)
            else:
                self._emit()

    def _emit(self) -> None:
        if self.duration_seconds <= 0:
            self.on_progress(self.out_time_seconds, self.duration_seconds, None)
            return
        remaining = max(self.duration_seconds - self.out_time_seconds, 0.0)
        if remaining <= 0:
            self.on_progress(self.duration_seconds, self.duration_seconds, 0.0)
            return
        eta: float | None = None
        if self.speed is not None and self.speed > 0:
            eta = remaining / self.speed
        self.on_progress(self.out_time_seconds, self.duration_seconds, eta)
