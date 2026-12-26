from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, select

from optimizerr.config import ServerSettings, WorkerSettings
from optimizerr.db import AppSettings, Base, DatabaseManager, NotificationTarget, Worker
from optimizerr.db.database import sync_database_url
from optimizerr.server.notifications import mask_apprise_url
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.shared.media import (
    canonical_output_path,
    has_same_stem_video_sibling,
    is_video_file,
    output_candidates,
    probe_media_file,
)
from optimizerr.shared.progress import FfmpegProgressParser, progress_contract
from optimizerr.worker.app import create_worker_app
from tests.harness import REPO_ROOT, SRC_DIR, RunningUvicorn


async def test_rate_limiter_enforces_one_global_budget_for_concurrent_transfers() -> None:
    limiter = TransferRateLimiter(256)  # 256 KiB/s
    piece = 64 * 1024  # 64 KiB, 0.25s each

    async def consume() -> None:
        await limiter.acquire(piece)

    started = time.monotonic()
    await asyncio.gather(consume(), consume())
    elapsed = time.monotonic() - started
    # Two 64 KiB pieces through a 256 KiB/s bucket take 0.5s total, not 0.25s each in parallel.
    assert elapsed >= 0.42, elapsed
    assert elapsed < 1.2, elapsed


async def test_rate_limiter_unlimited_and_live_update() -> None:
    limiter = TransferRateLimiter(0)
    started = time.monotonic()
    await limiter.acquire(1024 * 1024)
    assert time.monotonic() - started < 0.1

    await limiter.set_limit_kbps(512)
    assert limiter.limit_kbps == 512
    started = time.monotonic()
    await limiter.acquire(64 * 1024)  # 0.125 seconds at 512 KiB/s
    elapsed = time.monotonic() - started
    assert elapsed >= 0.1
    await limiter.set_limit_kbps(0)
    started = time.monotonic()
    await limiter.acquire(1024 * 1024)
    assert time.monotonic() - started < 0.1


def test_probe_and_media_naming_rules(tmp_path: Path, video_4k_sdr: Path, video_4k_hdr: Path, video_1080p: Path) -> None:
    sdr = probe_media_file(video_4k_sdr)
    hdr = probe_media_file(video_4k_hdr)
    non_4k = probe_media_file(video_1080p)
    assert sdr.is_4k_or_higher and not sdr.is_hdr
    assert hdr.is_4k_or_higher and hdr.is_hdr
    assert not non_4k.is_4k_or_higher
    assert sdr.duration_seconds == pytest.approx(1.0, abs=0.2)

    library = tmp_path / "Movies"
    library.mkdir()
    source = library / "Folder" / "Movie.mkv"
    source.parent.mkdir()
    source.write_bytes(b"x")
    assert not has_same_stem_video_sibling(source)
    candidate = canonical_output_path(tmp_path / "out", library, source)
    assert candidate == (tmp_path / "out" / "Movies" / "Folder" / "Movie - 1080p.mp4").resolve()
    names = output_candidates(tmp_path / "out", library, source)
    assert names == [candidate, candidate.with_name("Movie.mkv - 1080p.mp4")]

    # Video detection uses an explicit extension list, independent of the OS MIME database.
    for name in ("a.mkv", "b.MKV", "c.m2ts", "d.ts", "e.mp4", "f.m4v"):
        assert is_video_file(tmp_path / name), name
    for name in ("a.srt", "b.jpg", "c.nfo", "d.txt"):
        assert not is_video_file(tmp_path / name), name
    assert is_video_file(source)

    sibling = source.with_suffix(".mp4")
    sibling.write_bytes(b"y")
    assert has_same_stem_video_sibling(source)
    # Same-stem sources share the same clean canonical output name; there is no
    # alternate ".mkv - 1080p.mp4" target, only recognition of an existing one.
    sibling_names = output_candidates(tmp_path / "out", library, sibling)
    assert sibling_names[0] == candidate
    assert sibling_names[1].name == "Movie.mp4 - 1080p.mp4"


def test_progress_contract_and_ffmpeg_parser() -> None:
    contract = progress_contract("bytes", 25, 100, 12.345)
    assert contract.percent == 25.0
    assert contract.eta_seconds == 12.35

    updates: list[tuple[float, float, float | None]] = []
    parser = FfmpegProgressParser(10.0, lambda p, t, e: updates.append((p, t, e)))
    parser.feed_line("out_time_us=2500000")
    parser.feed_line("speed=2.0x")
    parser.feed_line("progress=continue")
    parser.feed_line("progress=end")
    assert updates[0] == (2.5, 10.0, pytest.approx(3.75))
    assert updates[-1] == (10.0, 10.0, 0.0)


async def test_database_migrations_seed_default_settings_once(tmp_path: Path) -> None:
    db_path = tmp_path / "optimizerr.db"
    db = await DatabaseManager.open(db_path)
    try:
        async with db.session() as session:
            settings = await session.get(AppSettings, 1)
            assert settings is not None and settings.transfer_limit_kbps == 20000
            targets = (await session.execute(select(NotificationTarget))).scalars().all()
            assert targets == []
            assert len((await session.execute(select(Worker))).scalars().all()) == 0
            settings.transfer_limit_kbps = 4321
            await session.commit()
    finally:
        await db.close()

    reopened = await DatabaseManager.open(db_path)
    try:
        async with reopened.session() as session:
            settings = await session.get(AppSettings, 1)
            assert settings is not None and settings.transfer_limit_kbps == 4321
            targets = (await session.execute(select(NotificationTarget))).scalars().all()
            assert targets == []
    finally:
        await reopened.close()


def test_config_validation_and_masked_urls(tmp_path: Path) -> None:
    library = tmp_path / "Movies"
    library.mkdir()
    output = tmp_path / "out"
    output.mkdir()
    settings = ServerSettings.model_validate(
        {
            "libraries": f"{library}",
            "output_dir": str(output),
            "data_dir": str(tmp_path / "data"),
        }
    )
    assert settings.libraries == [library]
    assert not hasattr(settings, "copy_bwlimit_kbps")
    assert not hasattr(settings, "notification_urls")
    with pytest.raises(ValueError):
        ServerSettings(libraries=[tmp_path / "missing"], output_dir=output, data_dir=tmp_path / "data")
    with pytest.raises(ValueError):
        WorkerSettings(worker_api_key="short")

    masked = mask_apprise_url("mailtos://user:secret@example.com?to=x@example.com")
    assert masked.startswith("mailtos://") and "secret" not in masked and "example.com" not in masked


async def test_worker_http_protocol_auth_chunks_validation_resume_and_cancel(tmp_path: Path) -> None:
    api_key = "worker-secret-api-key"
    work_dir = tmp_path / "work"
    port_socket = __import__("socket").socket()
    port_socket.bind(("127.0.0.1", 0))
    port = port_socket.getsockname()[1]
    port_socket.close()
    settings = WorkerSettings(
        worker_api_key=api_key,
        worker_work_dir=work_dir,
        worker_host="127.0.0.1",
        worker_port=port,
        worker_name="unit-worker",
    )
    worker = RunningUvicorn(create_worker_app(settings), port=port)
    base = f"http://127.0.0.1:{port}"
    auth = {"Authorization": f"Bearer {api_key}"}
    try:
        # Every incoming request requires the API key, including health, docs and unknown paths.
        for path in ("/v1/status", "/healthz", "/openapi.json", "/does-not-exist"):
            assert httpx.get(f"{base}{path}").status_code == 401
            assert httpx.get(f"{base}{path}", headers={"Authorization": "Bearer wrong-key-123"}).status_code == 401
        assert httpx.get(f"{base}/healthz", headers=auth).status_code == 200
        assert httpx.get(f"{base}/v1/status", headers=auth).status_code == 200
        status = httpx.get(f"{base}/v1/status", headers=auth).json()
        assert status["protocol_version"] == 1 and status["job"] is None

        attempt = "abc123"
        spec = {
            "source_size_bytes": 10,
            "source_mtime_ns": 123,
            "duration_seconds": 1.0,
            "is_hdr": False,
            "profile": "1080p-v1",
            "source_name": "Movie.mkv",
        }
        assert httpx.put(f"{base}/v1/jobs/{attempt}", json=spec, headers=auth).status_code == 200
        first = b"abcd"
        response = httpx.put(
            f"{base}/v1/jobs/{attempt}/source",
            params={"offset": 0},
            content=first,
            headers={**auth, "X-Chunk-SHA256": hashlib.sha256(first).hexdigest()},
        )
        assert response.status_code == 200 and response.json()["received_bytes"] == 4

        wrong_offset = httpx.put(
            f"{base}/v1/jobs/{attempt}/source",
            params={"offset": 0},
            content=b"efgh",
            headers={**auth, "X-Chunk-SHA256": hashlib.sha256(b"efgh").hexdigest()},
        )
        assert wrong_offset.status_code == 409 and wrong_offset.json()["received_bytes"] == 4
        bad_hash = httpx.put(
            f"{base}/v1/jobs/{attempt}/source",
            params={"offset": 4},
            content=b"efgh",
            headers={**auth, "X-Chunk-SHA256": "0" * 64},
        )
        assert bad_hash.status_code == 400
        # A second job is rejected while one is active.
        assert httpx.put(f"{base}/v1/jobs/other", json=spec, headers=auth).status_code == 409

        # Restart the worker process: the partial upload resumes from disk.
        worker.stop()
        worker = RunningUvicorn(create_worker_app(settings), port=port)
        status = httpx.get(f"{base}/v1/status", headers=auth).json()
        assert status["job"]["state"] == "receiving"
        assert status["job"]["received_bytes"] == 4

        # Complete the upload with junk data; ffmpeg fails and reports the error.
        rest = b"efghij"
        response = httpx.put(
            f"{base}/v1/jobs/{attempt}/source",
            params={"offset": 4},
            content=rest,
            headers={**auth, "X-Chunk-SHA256": hashlib.sha256(rest).hexdigest()},
        )
        assert response.status_code == 200
        deadline = time.monotonic() + 10
        job: dict[str, Any] = {}
        while time.monotonic() < deadline:
            job = httpx.get(f"{base}/v1/jobs/{attempt}", headers=auth).json()
            if job["state"] == "failed":
                break
            time.sleep(0.05)
        assert job["state"] == "failed" and job["error_string"]
        assert httpx.get(f"{base}/v1/jobs/{attempt}/result", headers=auth).status_code == 404
        assert httpx.delete(f"{base}/v1/jobs/{attempt}", headers=auth).status_code == 204
        assert httpx.get(f"{base}/v1/status", headers=auth).json()["job"] is None
        assert httpx.delete(f"{base}/v1/jobs/{attempt}", headers=auth).status_code == 204
    finally:
        worker.stop()


async def test_worker_reports_state_conflict_and_rejects_oversized_chunks(tmp_path: Path) -> None:
    api_key = "worker-secret-api-key"
    port_socket = __import__("socket").socket()
    port_socket.bind(("127.0.0.1", 0))
    port = port_socket.getsockname()[1]
    port_socket.close()
    settings = WorkerSettings(
        worker_api_key=api_key,
        worker_work_dir=tmp_path / "work",
        worker_host="127.0.0.1",
        worker_port=port,
        worker_name="unit-worker",
    )
    worker = RunningUvicorn(create_worker_app(settings), port=port)
    base = f"http://127.0.0.1:{port}"
    auth = {"Authorization": f"Bearer {api_key}"}
    try:
        spec = {
            "source_size_bytes": 4,
            "source_mtime_ns": 1,
            "duration_seconds": 1.0,
            "is_hdr": False,
        }
        assert httpx.put(f"{base}/v1/jobs/x1", json=spec, headers=auth).status_code == 200
        chunk = b"abcd"
        headers = {**auth, "X-Chunk-SHA256": hashlib.sha256(chunk).hexdigest()}
        first = httpx.put(f"{base}/v1/jobs/x1/source", params={"offset": 0}, content=chunk, headers=headers)
        assert first.status_code == 200
        # Re-sending the final chunk (lost reply) yields a machine-readable state conflict.
        again = httpx.put(f"{base}/v1/jobs/x1/source", params={"offset": 0}, content=chunk, headers=headers)
        assert again.status_code == 409 and again.json()["code"] == "state"
        from optimizerr.worker import app as worker_app_module

        original_limit = worker_app_module.MAX_RANGE_CHUNK
        worker_app_module.MAX_RANGE_CHUNK = 8
        try:
            oversized = httpx.put(
                f"{base}/v1/jobs/x1/source",
                params={"offset": 0},
                content=b"x" * 9,
                headers={**auth, "X-Chunk-SHA256": "0" * 64},
            )
        finally:
            worker_app_module.MAX_RANGE_CHUNK = original_limit
        assert oversized.status_code == 413
    finally:
        worker.stop()



def test_alembic_schema_matches_orm_models(tmp_path: Path) -> None:
    db_path = tmp_path / "schema.db"

    async def migrate() -> None:
        db = await DatabaseManager.open(db_path)
        await db.close()

    asyncio.run(migrate())
    engine = create_engine(sync_database_url(db_path))
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(connection)
            assert compare_metadata(context, Base.metadata) == []
    finally:
        engine.dispose()


def test_cli_parse_modes_and_openapi_emits_combined_document_without_env() -> None:
    from main import parse_cli_args

    assert parse_cli_args(["server"]).command == "server"
    assert parse_cli_args(["worker"]).command == "worker"
    assert parse_cli_args(["openapi"]).command == "openapi"
    with pytest.raises(SystemExit):
        parse_cli_args([])

    env = os.environ.copy()
    for name in ("libraries", "output_dir", "data_dir", "worker_api_key", "worker_work_dir"):
        env.pop(name, None)
    result = subprocess.run(
        [sys.executable, str(SRC_DIR / "main.py"), "openapi"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    document = json.loads(result.stdout)
    paths = document["paths"]
    for path in ("/api/stats", "/api/workers", "/api/settings", "/api/notifications", "/v1/status", "/v1/jobs/{attempt_id}", "/v1/jobs/{attempt_id}/source", "/v1/jobs/{attempt_id}/result"):
        assert path in paths, path


def test_server_serves_built_frontend_and_server_openapi(tmp_path: Path) -> None:
    from tests.stack import Stack

    dist = REPO_ROOT / "frontend" / "dist"
    if not (dist / "index.html").is_file():
        pytest.skip("Frontend dist is not built")
    stack = Stack(tmp_path)
    try:
        url = stack.start_server(frontend_dir=dist)
        index = httpx.get(f"{url}/")
        assert index.status_code == 200 and '<div id="root">' in index.text
        assert httpx.get(f"{url}/api/stats").status_code == 200
        document = httpx.get(f"{url}/openapi.json").json()
        assert "/api/workers" in document["paths"] and "/api/settings" in document["paths"]
    finally:
        stack.stop_all()
