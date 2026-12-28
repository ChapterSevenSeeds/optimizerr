from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from optimizerr.db import Base
from optimizerr.db.database import _alembic_config, run_migrations, sync_database_url
from optimizerr.media import find_best_audio
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.server.scanner import find_videos
from optimizerr.worker import ffmpeg
from optimizerr.worker.ffmpeg import HARDWARE_ENCODERS, SOFTWARE_ENCODER, Encoder
from tests.harness import API_KEY, Stack


def test_migration_matches_models(tmp_path: Path) -> None:
    db_path = tmp_path / "optimizerr.db"
    run_migrations(db_path)
    engine = create_engine(sync_database_url(db_path))
    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
    engine.dispose()


def test_migrations_keep_existing_data(tmp_path: Path) -> None:
    db_path = tmp_path / "optimizerr.db"
    command.upgrade(_alembic_config(db_path), "0001_initial")
    with sqlite3.connect(db_path) as connection:
        connection.execute("INSERT INTO workers VALUES (1, 'PC', 'http://pc:8081', 'secret-key', 1)")
    connection.close()

    run_migrations(db_path)
    with sqlite3.connect(db_path) as connection:
        [worker] = connection.execute("SELECT name, api_key, enabled, paused FROM workers")
    connection.close()
    assert worker == ("PC", "secret-key", 1, 0)


def test_migration_keeps_the_order_of_the_queue(tmp_path: Path) -> None:
    db_path = tmp_path / "optimizerr.db"
    command.upgrade(_alembic_config(db_path), "0002_pause_workers")
    with sqlite3.connect(db_path) as connection:
        connection.execute("INSERT INTO libraries VALUES (1, 'Movies', '/media')")
        connection.executemany(
            """INSERT INTO media_files
            (library_id, relative_path, size_bytes, mtime_ns, status, updated_at)
            VALUES (1, ?, 1, 1, 'queued', ?)""",
            [("third", 30), ("first", 10), ("second", 20), ("fourth", 30)],
        )
    connection.close()

    run_migrations(db_path)
    with sqlite3.connect(db_path) as connection:
        files = connection.execute(
            "SELECT relative_path, queue_position FROM media_files ORDER BY queue_position"
        ).fetchall()
    connection.close()
    assert files == [("first", 1), ("second", 2), ("third", 3), ("fourth", 4)]


def test_find_videos_fails_instead_of_reporting_nothing(tmp_path: Path) -> None:
    (tmp_path / "Season 1").mkdir()
    (tmp_path / "Season 1" / "Episode.MKV").write_bytes(b"123")
    (tmp_path / "cover.jpg").touch()
    found = find_videos(tmp_path)
    assert {path: size for path, (size, _) in found.items()} == {"Season 1/Episode.MKV": 3}
    with pytest.raises(OSError):
        find_videos(tmp_path / "missing")


async def test_transfer_limit_is_shared_and_can_change_live() -> None:
    limiter = TransferRateLimiter(100)
    started = time.monotonic()
    await asyncio.gather(*(limiter.acquire(10 * 1024) for _ in range(4)))
    assert 0.25 < time.monotonic() - started < 1

    await limiter.acquire(100 * 1024 * 1024)
    slow = asyncio.create_task(limiter.acquire(1))
    await asyncio.sleep(0.05)
    await limiter.set_limit_kbps(0)
    await asyncio.wait_for(slow, timeout=1)


async def test_transfers_reach_a_high_limit() -> None:
    limiter = TransferRateLimiter(60000)
    started = time.monotonic()
    for _ in range(120):
        await limiter.acquire(256 * 1024)
    assert 0.45 < time.monotonic() - started < 0.65  # Exactly at the limit it is 0.51.


@pytest.mark.parametrize(
    ("tracks", "best"),
    [
        ([], 0),
        ([("rus", "Dub, Blu-Ray", 6, 1), ("rus", "", 6, 0), ("eng", "", 8, 0), ("eng", "", 6, 0)], 2),
        ([("rus", "DVO, BBC", 8, 1), ("chi", "", 8, 0), ("chi", "", 6, 0)], 1),
        ([("rus", "Дубляж", 6, 1), (None, "Original", 6, 0)], 1),
        ([("eng", "Commentary by the director", 2, 1), ("eng", "", 1, 0)], 1),
        ([("eng", "English [Audio Description]", 6, 0), ("jpn", "", 2, 0)], 1),
        ([("eng", "", 6, 0), ("eng", "", 2, 1)], 1),
    ],
)
def test_best_audio(tracks: list[tuple[str | None, str, int, int]], best: int) -> None:
    streams = [
        {
            "tags": {"title": title} | ({"language": language} if language else {}),
            "channels": channels,
            "disposition": {"default": default},
        }
        for language, title, channels, default in tracks
    ]
    assert find_best_audio(streams) == best


def test_first_working_hardware_encoder_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    working: list[Encoder] = []
    monkeypatch.setattr(ffmpeg, "encoder_works", lambda encoder: encoder in working)
    assert ffmpeg.detect_encoder() == SOFTWARE_ENCODER
    working = list(HARDWARE_ENCODERS[1:])
    assert ffmpeg.detect_encoder() == HARDWARE_ENCODERS[1]


def test_encoder_check_uses_ffmpeg() -> None:
    assert ffmpeg.encoder_works(SOFTWARE_ENCODER)
    assert not ffmpeg.encoder_works(Encoder("h264_missing"))


def test_worker_requires_the_api_key(stack: Stack) -> None:
    url = stack.start_worker().url
    for headers in ({}, {"Authorization": "Bearer wrong"}):
        for method, path in (("GET", "job"), ("POST", "job"), ("PUT", "job/source?offset=0")):
            assert httpx.request(method, f"{url}/v1/{path}", headers=headers).status_code == 401
        with connect(f"{url.replace('http', 'ws')}/v1/live", additional_headers=headers) as live:
            with pytest.raises(ConnectionClosed) as closed:
                live.recv()
        assert closed.value.rcvd is not None and closed.value.rcvd.code == 4401
    headers = {"Authorization": f"Bearer {API_KEY}"}
    assert httpx.get(f"{url}/v1/job", headers=headers).status_code == 404
