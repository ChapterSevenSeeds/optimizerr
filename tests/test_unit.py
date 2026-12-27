from __future__ import annotations

import asyncio
import time
from pathlib import Path

import httpx
import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from optimizerr.db import Base
from optimizerr.db.database import run_migrations, sync_database_url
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
    await asyncio.gather(*(limiter.acquire(10 * 1024) for _ in range(3)))
    assert 0.25 < time.monotonic() - started < 1

    slow = asyncio.create_task(limiter.acquire(100 * 1024 * 1024))
    await asyncio.sleep(0.05)
    await limiter.set_limit_kbps(0)
    await asyncio.wait_for(slow, timeout=1)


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
