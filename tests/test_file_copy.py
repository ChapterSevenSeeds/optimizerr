from __future__ import annotations

from pathlib import Path

import pytest

import file_copy
from file_copy import copy_with_progress


def test_copy_with_progress_copies_chunks_and_reports_progress(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(file_copy, "BUFFER_SIZE_BYTES", 4)
    source = tmp_path / "source.bin"
    source.write_bytes(b"abcdefghij")
    destination = tmp_path / "nested" / "destination.bin"
    updates: list[tuple[float, float, float | None]] = []

    copy_with_progress(
        source,
        destination,
        bwlimit_kbps=0,
        on_progress=lambda processed, total, eta: updates.append((processed, total, eta)),
    )

    assert destination.read_bytes() == b"abcdefghij"
    assert [processed for processed, _, _ in updates] == [4.0, 8.0, 10.0, 10.0]
    assert all(total == 10.0 for _, total, _ in updates)
    assert updates[-1][2] == 0.0


def test_copy_with_progress_enforces_bandwidth_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []

    class FakeTime:
        @staticmethod
        def monotonic() -> float:
            return 0.0

        @staticmethod
        def sleep(seconds: float) -> None:
            sleeps.append(seconds)

    monkeypatch.setattr(file_copy, "BUFFER_SIZE_BYTES", 1024)
    monkeypatch.setattr(file_copy, "time", FakeTime)
    source = tmp_path / "source.bin"
    source.write_bytes(b"x" * 2048)
    destination = tmp_path / "destination.bin"

    copy_with_progress(
        source,
        destination,
        bwlimit_kbps=1,
        on_progress=lambda _processed, _total, _eta: None,
    )

    assert destination.read_bytes() == b"x" * 2048
    assert sleeps == pytest.approx([1.0, 2.0])


def test_copy_with_progress_overwrites_destination_and_handles_empty_source(tmp_path: Path) -> None:
    source = tmp_path / "empty.bin"
    source.write_bytes(b"")
    destination = tmp_path / "destination.bin"
    destination.write_bytes(b"old content")
    updates: list[tuple[float, float, float | None]] = []

    copy_with_progress(
        source,
        destination,
        bwlimit_kbps=100,
        on_progress=lambda processed, total, eta: updates.append((processed, total, eta)),
    )

    assert destination.read_bytes() == b""
    assert updates == [(0.0, 0.0, 0.0)]


def test_copy_with_progress_raises_when_source_is_missing(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        copy_with_progress(
            tmp_path / "missing.bin",
            tmp_path / "destination.bin",
            bwlimit_kbps=0,
            on_progress=lambda _processed, _total, _eta: None,
        )
