from __future__ import annotations

import sys

from progress import run_ffmpeg_with_progress, run_rsync_with_progress


def test_rsync_progress_parser_reports_processed_bytes_and_final_progress() -> None:
    script = (
        "import sys; "
        "sys.stdout.write('\\r 1,000B 50% 0B/s 0:00:01'); "
        "sys.stdout.write('\\r 2,000B 100% 1.00MB/s 0:00:00')"
    )
    updates: list[tuple[float, float, float | None]] = []

    result = run_rsync_with_progress(
        [sys.executable, "-c", script],
        2000,
        lambda processed, total, eta: updates.append((processed, total, eta)),
    )

    assert result.returncode == 0
    assert any(processed == 1000.0 and total == 2000.0 for processed, total, _ in updates)
    assert updates[-1] == (2000.0, 2000.0, 0.0)


def test_ffmpeg_progress_parser_reports_time_and_eta() -> None:
    script = "\n".join(
        [
            "print('out_time_us=1000000')",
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
    assert (1.0, 10.0, 4.5) in updates
    assert (5.0, 10.0, 2.5) in updates
    assert updates[-1] == (10.0, 10.0, 0.0)
