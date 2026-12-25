from __future__ import annotations

import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from typing import IO

ProgressCallback = Callable[[float, float, float | None], None]

_FFMPEG_SPEED_RE = re.compile(r"^([\d.]+)x$")


def _iter_output_lines(stream: IO[str]) -> Iterator[str]:
    for raw_line in stream:
        for part in re.split(r"[\r\n]", raw_line):
            line = part.strip()
            if line:
                yield line


def run_streaming_command(
    command: list[str],
    on_line: Callable[[str], None],
) -> subprocess.CompletedProcess[str]:
    """Run a command, streaming each stdout line to on_line and capturing stderr.

    Stdout is consumed by the callback and is not returned in the result.
    """
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
    )
    stdout = process.stdout
    stderr = process.stderr
    if stdout is None or stderr is None:
        process.kill()
        raise RuntimeError("Failed to capture subprocess output")

    stderr_chunks: list[str] = []

    def read_stderr() -> None:
        stderr_chunks.append(stderr.read())

    stderr_thread = threading.Thread(target=read_stderr, daemon=True)
    stderr_thread.start()

    try:
        for line in _iter_output_lines(stdout):
            on_line(line)
    except BaseException:
        process.kill()
        raise
    finally:
        returncode = process.wait()
        stderr_thread.join(timeout=5)

    return subprocess.CompletedProcess(
        args=command,
        returncode=returncode,
        stdout="",
        stderr="".join(stderr_chunks),
    )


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


def _parse_ffmpeg_timestamp(value: str) -> float | None:
    try:
        hours, minutes, seconds = value.split(":")
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except ValueError:
        return None


def run_ffmpeg_with_progress(
    command: list[str],
    duration_seconds: float,
    on_progress: ProgressCallback,
) -> subprocess.CompletedProcess[str]:
    started = time.monotonic()
    out_time_seconds = 0.0
    speed: float | None = None

    def emit_progress() -> None:
        if duration_seconds <= 0:
            on_progress(out_time_seconds, duration_seconds, None)
            return

        remaining = max(duration_seconds - out_time_seconds, 0.0)
        if remaining <= 0:
            on_progress(duration_seconds, duration_seconds, 0.0)
            return

        eta_seconds: float | None = None
        if speed is not None and speed > 0:
            eta_seconds = remaining / speed
        elif out_time_seconds > 0:
            elapsed = time.monotonic() - started
            eta_seconds = compute_eta(out_time_seconds, duration_seconds, elapsed)
        on_progress(out_time_seconds, duration_seconds, eta_seconds)

    def handle_line(line: str) -> None:
        nonlocal out_time_seconds, speed
        if "=" not in line:
            return

        key, raw_value = line.split("=", 1)
        key = key.strip()
        value = raw_value.strip()

        if key == "out_time_us" and value not in ("N/A", ""):
            try:
                out_time_seconds = float(value) / 1_000_000.0
            except ValueError:
                pass
        elif key == "out_time":
            parsed = _parse_ffmpeg_timestamp(value)
            if parsed is not None:
                out_time_seconds = parsed
        elif key == "speed":
            match = _FFMPEG_SPEED_RE.match(value)
            if match is not None:
                speed = float(match.group(1))
        elif key == "progress":
            if value == "end":
                if duration_seconds > 0:
                    on_progress(duration_seconds, duration_seconds, 0.0)
                else:
                    on_progress(out_time_seconds, duration_seconds, None)
            else:
                emit_progress()

    result = run_streaming_command(command, handle_line)
    if result.returncode == 0 and duration_seconds > 0:
        on_progress(duration_seconds, duration_seconds, 0.0)
    return result
