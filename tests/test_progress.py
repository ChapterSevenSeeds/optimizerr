from __future__ import annotations

import sys
from pathlib import Path

import pytest

from progress import compute_eta, run_ffmpeg_with_progress, run_streaming_command


def test_compute_eta() -> None:
    assert compute_eta(10.0, 100.0, 5.0) == 45.0
    assert compute_eta(100.0, 100.0, 5.0) == 0.0
    assert compute_eta(0.0, 100.0, 5.0) is None
    assert compute_eta(10.0, 100.0, 0.0) is None


def test_run_streaming_command_streams_lines_and_captures_stderr() -> None:
    script = "import sys; sys.stdout.write('one\\rtwo\\nthree'); sys.stderr.write('error text'); sys.exit(3)"
    lines: list[str] = []

    result = run_streaming_command([sys.executable, "-c", script], lines.append)

    assert lines == ["one", "two", "three"]
    assert result.returncode == 3
    assert result.stdout == ""
    assert result.stderr == "error text"


def test_run_ffmpeg_with_progress_returns_error_output_on_failure() -> None:
    script = "import sys; print('out_time_us=1000000'); print('ffmpeg error', file=sys.stderr); sys.exit(2)"
    updates: list[tuple[float, float, float | None]] = []

    result = run_ffmpeg_with_progress(
        [sys.executable, "-c", script],
        10.0,
        lambda processed, total, eta: updates.append((processed, total, eta)),
    )

    assert result.returncode == 2
    assert "ffmpeg error" in result.stderr
    assert updates == []


def test_run_ffmpeg_with_progress_raises_when_command_is_missing() -> None:
    with pytest.raises(FileNotFoundError):
        run_ffmpeg_with_progress(
            ["definitely-not-a-real-command"],
            10.0,
            lambda _processed, _total, _eta: None,
        )


def test_ffmpeg_progress_parser_reports_time_and_eta() -> None:
    script = "\n".join(
        [
            "print('out_time_us=1000000')",
            "print('out_time_ms=9999999')",
            "print('speed=2x')",
            "print('progress=continue')",
            "print('out_time_us=5000000')",
            "print('speed=2x')",
            "print('progress=continue')",
            "print('progress=end')",
        ]
    )
    updates: list[tuple[float, float, float | None]] = []

    result = run_ffmpeg_with_progress(
        [sys.executable, "-c", script],
        10.0,
        lambda processed, total, eta: updates.append((processed, total, eta)),
    )

    assert result.returncode == 0
    assert result.stderr == ""
    assert (1.0, 10.0, 4.5) in updates
    assert (5.0, 10.0, 2.5) in updates
    assert updates[-1] == (10.0, 10.0, 0.0)


def test_ffmpeg_progress_parser_supports_out_time_timestamp() -> None:
    script = "\n".join(
        [
            "print('out_time=00:01:02.500000')",
            "print('progress=continue')",
        ]
    )
    updates: list[tuple[float, float, float | None]] = []

    result = run_ffmpeg_with_progress(
        [sys.executable, "-c", script],
        100.0,
        lambda processed, total, eta: updates.append((processed, total, eta)),
    )

    assert result.returncode == 0
    assert updates[0][0] == 62.5
    assert updates[0][1] == 100.0
    assert updates[-1] == (100.0, 100.0, 0.0)


def test_run_streaming_command_delivers_lines_before_process_exit(tmp_path: Path) -> None:
    ack_path = tmp_path / "first-line-seen"
    script = "\n".join(
        [
            "import pathlib, sys, time",
            "ack = pathlib.Path(sys.argv[1])",
            "print('first', flush=True)",
            "deadline = time.monotonic() + 10",
            "while not ack.exists():",
            "    if time.monotonic() >= deadline:",
            "        raise SystemExit('timed out waiting for first-line acknowledgement')",
            "    time.sleep(0.01)",
            "print('second', flush=True)",
        ]
    )
    lines: list[str] = []

    def on_line(line: str) -> None:
        lines.append(line)
        if line == "first":
            ack_path.write_text("ack", encoding="utf-8")

    result = run_streaming_command([sys.executable, "-c", script, str(ack_path)], on_line)

    assert result.returncode == 0, result.stderr
    assert lines == ["first", "second"]


def test_ffmpeg_progress_preserves_time_when_duration_is_unknown() -> None:
    script = "\n".join(
        [
            "print('out_time_us=2000000')",
            "print('speed=2x')",
            "print('progress=continue')",
            "print('out_time_us=5000000')",
            "print('progress=end')",
        ]
    )
    updates: list[tuple[float, float, float | None]] = []

    result = run_ffmpeg_with_progress(
        [sys.executable, "-c", script],
        0.0,
        lambda processed, total, eta: updates.append((processed, total, eta)),
    )

    assert result.returncode == 0
    assert updates == [(2.0, 0.0, None), (5.0, 0.0, None)]
