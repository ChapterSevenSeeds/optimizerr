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
from optimizerr.db import AppSettings, Base, DatabaseManager, Library, NotificationTarget, Worker
from optimizerr.db.database import sync_database_url
from optimizerr.server.app import DEFAULT_FRONTEND_DIR
from optimizerr.server.filesystem import (
    PLACEHOLDER_PREFIX,
    is_publish_placeholder,
    publish_no_overwrite,
)
from optimizerr.server.job_manager import inspect_publish_intent
from optimizerr.server.notifications import mask_apprise_url
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.shared.media import (
    canonical_output_path,
    is_video_file,
    pending_attempt_id,
    pending_path_for,
    probe_media_file,
)
from optimizerr.shared.models import WorkerJobSpec
from optimizerr.shared.progress import FfmpegProgressParser, progress_contract
from optimizerr.worker.app import create_worker_app
from optimizerr.worker.job import WorkerJobRuntime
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


async def test_rate_limiter_live_update_wakes_waiting_transfer() -> None:
    limiter = TransferRateLimiter(1)  # 1 KiB/s
    waiter = asyncio.create_task(limiter.acquire(256 * 1024))  # would wait 256 seconds
    await asyncio.sleep(0.1)
    assert not waiter.done()
    started = time.monotonic()
    await limiter.set_limit_kbps(0)
    await asyncio.wait_for(waiter, timeout=1.0)
    assert time.monotonic() - started < 0.5

    # Lowering the rate also recomputes from the remaining bytes.
    limiter2 = TransferRateLimiter(256)
    waiting = asyncio.create_task(limiter2.acquire(64 * 1024))
    await asyncio.sleep(0.1)
    started = time.monotonic()
    await limiter2.set_limit_kbps(64)
    await asyncio.wait_for(waiting, timeout=3.0)
    elapsed = time.monotonic() - started
    # ~25.6 KiB were paid at the old rate; the remaining ~38.4 KiB take ~0.6s.
    assert 0.4 <= elapsed < 2.0, elapsed


def test_pending_paths_and_publish_intent_resolution(tmp_path: Path) -> None:
    attempt = "0123456789abcdef0123456789abcdef"
    output = tmp_path / "out" / "Movie - 1080p.mp4"
    output.parent.mkdir(parents=True)
    pending = pending_path_for(output, attempt)
    assert pending.name == f"Movie - 1080p.mp4.{attempt}.pending"
    assert pending_attempt_id(pending) == attempt
    assert pending_attempt_id(tmp_path / "Movie - 1080p.mp4.pending") is None
    assert pending_attempt_id(tmp_path / "other.pending") is None

    target = tmp_path / "target.mp4"
    # A target with the expected size proves the rename already happened.
    target.write_bytes(b"0123456789")
    assert inspect_publish_intent(target, pending, 10) == "published"
    # Pending still present: nothing was published; inspection never moves files.
    pending.write_bytes(b"0123456789")
    assert inspect_publish_intent(target, pending, 10) == "not_published"
    assert pending.exists()
    target.unlink()
    assert inspect_publish_intent(target, pending, 10) == "not_published"
    # A zero-byte foreign file is NOT proof of ownership.
    target.write_bytes(b"")
    assert inspect_publish_intent(target, pending, 10) == "not_published"
    assert target.read_bytes() == b"" and pending.exists()
    # A placeholder is not a published result either.
    target.write_text(f"{PLACEHOLDER_PREFIX}{attempt}", encoding="ascii")
    assert inspect_publish_intent(target, pending, 10) == "not_published"
    target.unlink()
    # Same file (interrupted hard link) counts as published and the pending
    # name is removed.
    pending.unlink()
    target.write_bytes(b"0123456789")
    os.link(target, pending)
    assert inspect_publish_intent(target, pending, 10) == "published"
    assert not pending.exists() and target.exists()
    # A foreign file of another size is never treated as ours.
    pending.write_bytes(b"0123456789")
    target.write_bytes(b"foreign-file")
    assert inspect_publish_intent(target, pending, 10) == "not_published"


def test_publish_placeholder_is_verified_and_cleaned_up(tmp_path: Path) -> None:
    attempt = "0123456789abcdef0123456789abcdef"
    other = "fedcba9876543210fedcba9876543210"
    pending = tmp_path / "pending"
    pending.write_bytes(b"result-data")

    target = tmp_path / "target.mp4"
    # Simulate a leftover placeholder from a crashed fallback publication.
    target.write_text(f"{PLACEHOLDER_PREFIX}{other}", encoding="ascii")
    assert is_publish_placeholder(target)
    publish_no_overwrite(pending, target, attempt)
    assert target.read_bytes() == b"result-data" and not pending.exists()

    # A failed replace removes only our verified placeholder.
    pending.write_bytes(b"more-data")
    target.unlink()
    fake_os = type("FakeOs", (), {})()
    import errno

    original_name = os.name
    original_link = os.link
    original_replace = os.replace
    calls = {"replace": 0}

    def failing_replace(src, dst):
        calls["replace"] += 1
        raise OSError(errno.EIO, "replace failed")

    os.name = "posix"  # type: ignore[misc]
    os.link = lambda *a, **k: (_ for _ in ()).throw(OSError(errno.EPERM, "no links"))  # type: ignore[assignment]
    os.replace = failing_replace  # type: ignore[assignment]
    try:
        with pytest.raises(OSError):
            publish_no_overwrite(pending, target, attempt)
        assert not target.exists(), "our placeholder must be removed after a failed replace"
        # A foreign empty file is never removed by the fallback path.
        target.write_bytes(b"")
        with pytest.raises(FileExistsError):
            publish_no_overwrite(pending, target, attempt)
        assert target.exists() and target.stat().st_size == 0
    finally:
        os.name = original_name  # type: ignore[misc]
        os.link = original_link
        os.replace = original_replace
        target.unlink(missing_ok=True)
        pending.unlink(missing_ok=True)
    assert calls["replace"] == 1


def test_worker_source_append_recreates_missing_file(tmp_path: Path) -> None:
    spec = WorkerJobSpec(
        source_size_bytes=4,
        source_mtime_ns=1,
        duration_seconds=1.0,
        is_hdr=False,
    )
    runtime = WorkerJobRuntime(attempt_id="abc123", spec=spec, directory=tmp_path)
    assert not runtime.source_path.exists()
    runtime.append_source_chunk(0, b"abcd")
    assert runtime.source_path.read_bytes() == b"abcd"


def test_frontend_default_dir_is_repo_frontend_dist() -> None:
    assert DEFAULT_FRONTEND_DIR.resolve() == (REPO_ROOT / "frontend" / "dist").resolve()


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
    candidate = canonical_output_path(tmp_path / "out", "Movies", library, source)
    assert candidate == (tmp_path / "out" / "Movies" / "Folder" / "Movie - 1080p.mp4").resolve()

    # Video detection uses an explicit extension list, independent of the OS MIME database.
    for name in ("a.mkv", "b.MKV", "c.m2ts", "d.ts", "e.mp4", "f.m4v"):
        assert is_video_file(tmp_path / name), name
    for name in ("a.srt", "b.jpg", "c.nfo", "d.txt"):
        assert not is_video_file(tmp_path / name), name
    assert is_video_file(source)

    # Same-stem sources share the one clean output name.
    sibling = source.with_suffix(".mp4")
    sibling.write_bytes(b"y")
    assert canonical_output_path(tmp_path / "out", "Movies", library, sibling) == candidate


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
            assert settings.output_dir is None
            targets = (await session.execute(select(NotificationTarget))).scalars().all()
            assert targets == []
            assert (await session.execute(select(Library))).scalars().all() == []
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
    settings = ServerSettings.model_validate(
        {
            "libraries": f"{tmp_path / 'ignored'}",
            "output_dir": str(tmp_path / "ignored-output"),
            "data_dir": str(tmp_path / "data"),
        }
    )
    # Libraries and the output directory are managed in the UI/database now;
    # leftover environment variables are ignored.
    assert not hasattr(settings, "libraries")
    assert not hasattr(settings, "output_dir")
    assert not hasattr(settings, "copy_bwlimit_kbps")
    assert not hasattr(settings, "notification_urls")
    for invalid in ({"scan_interval_seconds": 0}, {"scan_interval_seconds": -5}):
        with pytest.raises(ValueError):
            ServerSettings.model_validate({"data_dir": tmp_path / "data", **invalid})
    for field in (
        "settle_seconds",
        "source_watch_interval_seconds",
        "worker_poll_interval_seconds",
        "worker_offline_threshold_seconds",
        "worker_offline_grace_seconds",
        "max_processing_tries",
    ):
        with pytest.raises(ValueError):
            ServerSettings.model_validate({"data_dir": tmp_path / "data", field: 0})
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
    for name in ("data_dir", "worker_api_key", "worker_work_dir"):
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


# --------------------------------------------------- second review unit tests


async def test_worker_client_transient_http_and_html_error_bodies() -> None:
    from optimizerr.server import worker_client as wc

    current: dict[str, Any] = {"response": httpx.Response(200)}

    def handler(request: httpx.Request) -> httpx.Response:
        return current["response"]

    client = wc.WorkerClient()
    await client._http.aclose()
    client._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    limiter = TransferRateLimiter(0)
    try:
        for status in (408, 429, 502, 503, 504):
            current["response"] = httpx.Response(status, text="proxy")
            with pytest.raises(wc.WorkerConnectionError):
                await client.get_status("http://worker", "key")
        current["response"] = httpx.Response(503, text="proxy")
        spec = WorkerJobSpec(
            source_size_bytes=4,
            source_mtime_ns=1,
            duration_seconds=1.0,
            is_hdr=False,
        )
        with pytest.raises(wc.WorkerConnectionError):
            await client.create_job("http://worker", "key", "a" * 32, spec)
        current["response"] = httpx.Response(503, text="proxy")
        with pytest.raises(wc.WorkerConnectionError):
            await client.upload_chunk(
                "http://worker",
                "key",
                "a" * 32,
                offset=0,
                data=b"abcd",
                sha256_hex="0" * 64,
                limiter=limiter,
            )
        current["response"] = httpx.Response(503, text="proxy")
        with pytest.raises(wc.WorkerConnectionError):
            await client.download_chunk(
                "http://worker", "key", "a" * 32, offset=0, length=4, limiter=limiter
            )
        # An HTML error page must not crash JSON parsing.
        current["response"] = httpx.Response(409, text="<html>busy</html>")
        with pytest.raises(wc.WorkerBusyError, match="Worker is busy"):
            await client.create_job("http://worker", "key", "a" * 32, spec)
        current["response"] = httpx.Response(507, text="<html>disk full</html>")
        with pytest.raises(wc.WorkerInsufficientStorageError, match="Insufficient disk space"):
            await client.create_job("http://worker", "key", "a" * 32, spec)
        current["response"] = httpx.Response(
            507, json={"detail": "Insufficient disk space on worker"}
        )
        with pytest.raises(wc.WorkerInsufficientStorageError, match="Insufficient disk space"):
            await client.upload_chunk(
                "http://worker",
                "key",
                "a" * 32,
                offset=0,
                data=b"abcd",
                sha256_hex="0" * 64,
                limiter=limiter,
            )
        current["response"] = httpx.Response(409, text="<html>state</html>")
        with pytest.raises(wc.WorkerClientError):
            await client.upload_chunk(
                "http://worker",
                "key",
                "a" * 32,
                offset=0,
                data=b"abcd",
                sha256_hex="0" * 64,
                limiter=limiter,
            )
    finally:
        await client.close()


async def test_download_chunk_stops_when_the_range_is_ignored() -> None:
    from optimizerr.server import worker_client as wc

    sent = 0

    async def whole_file():
        nonlocal sent
        for _ in range(100):
            sent += wc.TRANSFER_PIECE_SIZE
            yield b"x" * wc.TRANSFER_PIECE_SIZE

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=whole_file())

    client = wc.WorkerClient()
    await client._http.aclose()
    client._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(wc.WorkerClientError, match="more than the requested"):
            await client.download_chunk(
                "http://worker",
                "key",
                "a" * 32,
                offset=0,
                length=wc.TRANSFER_PIECE_SIZE,
                limiter=TransferRateLimiter(0),
            )
        assert sent <= 3 * wc.TRANSFER_PIECE_SIZE
    finally:
        await client.close()


async def test_worker_final_chunk_can_be_retried_after_manifest_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from optimizerr.worker.manager import WorkerManager

    manager = WorkerManager(WorkerSettings(worker_api_key="x" * 10, worker_work_dir=tmp_path))
    started: list[str] = []
    monkeypatch.setattr(manager, "_start_transcoder", lambda rt: started.append(rt.attempt_id))
    attempt = "a" * 32
    spec = WorkerJobSpec(
        source_size_bytes=4, source_mtime_ns=1, duration_seconds=1.0, is_hdr=False
    )
    await manager.create_job(attempt, spec)
    chunk = b"abcd"
    digest = hashlib.sha256(chunk).hexdigest()

    def fail_write(self: WorkerJobRuntime) -> None:
        raise OSError("simulated manifest failure")

    with monkeypatch.context() as patch:
        patch.setattr(WorkerJobRuntime, "write_manifest", fail_write)
        with pytest.raises(OSError, match="simulated"):
            await manager.accept_chunk(attempt, offset=0, data=chunk, sha256_hex=digest)
    status = await manager.get_job_status(attempt)
    assert status.state == "receiving" and status.received_bytes == 0 and started == []

    await manager.accept_chunk(attempt, offset=0, data=chunk, sha256_hex=digest)
    status = await manager.get_job_status(attempt)
    assert status.state == "transcoding" and started == [attempt]


async def test_worker_upload_disk_full_returns_507_and_keeps_offset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import socket

    api_key = "worker-secret-api-key"
    port_socket = socket.socket()
    port_socket.bind(("127.0.0.1", 0))
    port = port_socket.getsockname()[1]
    port_socket.close()
    settings = WorkerSettings(
        worker_api_key=api_key,
        worker_work_dir=tmp_path / "work",
        worker_host="127.0.0.1",
        worker_port=port,
        worker_name="disk-worker",
    )
    original_append = WorkerJobRuntime.append_source_chunk
    calls = {"count": 0}

    def flaky_append(self: WorkerJobRuntime, offset: int, data: bytes) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            raise OSError(errno.ENOSPC, "No space left on device")
        original_append(self, offset, data)

    monkeypatch.setattr(WorkerJobRuntime, "append_source_chunk", flaky_append)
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
        assert httpx.put(f"{base}/v1/jobs/diskjob", json=spec, headers=auth).status_code == 200
        chunk = b"abcd"
        headers = {**auth, "X-Chunk-SHA256": hashlib.sha256(chunk).hexdigest()}
        full = httpx.put(
            f"{base}/v1/jobs/diskjob/source", params={"offset": 0}, content=chunk, headers=headers
        )
        assert full.status_code == 507 and "Insufficient disk space" in full.json()["detail"]
        status = httpx.get(f"{base}/v1/jobs/diskjob", headers=auth).json()
        assert status["received_bytes"] == 0 and status["state"] == "receiving"
        retried = httpx.put(
            f"{base}/v1/jobs/diskjob/source", params={"offset": 0}, content=chunk, headers=headers
        )
        assert retried.status_code == 200 and retried.json()["received_bytes"] == 4
    finally:
        worker.stop()


async def test_source_transfer_reads_only_while_holding_upload_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from optimizerr.server import transfers as transfers_module
    from optimizerr.server.state import AttemptInfo
    from optimizerr.server.transfers import SourceTransfer

    reads = 0
    max_active_reads = 0
    active_reads = 0
    first_upload_started = asyncio.Event()
    release_upload = asyncio.Event()

    def fake_read(path: Path, offset: int, length: int) -> bytes:
        nonlocal reads, active_reads, max_active_reads
        reads += 1
        active_reads += 1
        max_active_reads = max(max_active_reads, active_reads)
        try:
            return b"abcd"
        finally:
            active_reads -= 1

    class FakeClient:
        async def upload_chunk(self, *args: Any, **kwargs: Any) -> Any:
            if not first_upload_started.is_set():
                first_upload_started.set()
                await release_upload.wait()
            return SimpleNamespace(received_bytes=4, state="transcoded")

    class FakePool:
        def runtime_for(self, worker_id: int) -> Any:
            return SimpleNamespace(url="http://worker", api_key="key")

    monkeypatch.setattr(transfers_module, "read_source_chunk", fake_read)
    transfer = SourceTransfer(
        client=FakeClient(),  # type: ignore[arg-type]
        limiter=TransferRateLimiter(0),
        worker_pool=FakePool(),  # type: ignore[arg-type]
        upload_lock=asyncio.Lock(),
    )
    infos = [
        AttemptInfo(
            attempt_id=str(index) * 32,
            job_id=index,
            file_id=index,
            worker_id=1,
            source_path=tmp_path / f"source-{index}.mkv",
            output_path=tmp_path / f"out-{index}.mp4",
            source_size_bytes=4,
            source_mtime_ns=1,
            duration_seconds=1.0,
            is_hdr=False,
            source_name="source.mkv",
        )
        for index in range(1, 4)
    ]

    async def noop_source(info: AttemptInfo) -> None:
        return None

    tasks = [
        asyncio.create_task(
            transfer.upload_remaining(
                info, 0, on_progress=lambda _p: None, check_source=noop_source
            )
        )
        for info in infos
    ]
    await asyncio.wait_for(first_upload_started.wait(), timeout=2.0)
    await asyncio.sleep(0.1)
    # The other attempts are waiting for the shared upload slot: their source
    # chunks have not been read yet.
    assert reads == 1
    release_upload.set()
    assert await asyncio.gather(*tasks) == [False, False, False]
    assert reads == 3 and max_active_reads == 1


def test_download_resume_and_pending_writes(tmp_path: Path) -> None:
    from optimizerr.server import transfers as transfers_module
    from optimizerr.server.filesystem import PendingFileUnavailableError, write_pending_chunk
    from optimizerr.server.transfers import compute_download_resume

    original_chunk = transfers_module.TRANSFER_CHUNK_SIZE
    transfers_module.TRANSFER_CHUNK_SIZE = 4
    try:
        pending = tmp_path / "out" / "movie.pending"
        pending.parent.mkdir()
        for size, expected in ((0, 0), (3, 0), (4, 0), (5, 4), (8, 4), (9, 8)):
            pending.write_bytes(b"x" * size)
            assert compute_download_resume(pending, 10) == expected, size
        pending.write_bytes(b"x" * 11)
        assert compute_download_resume(pending, 10) == 0
        assert not pending.exists()

        missing = tmp_path / "newdir" / "file.pending"
        with pytest.raises(PendingFileUnavailableError):
            write_pending_chunk(missing, 4, b"data")
        assert not missing.exists() and not missing.parent.exists()
        write_pending_chunk(missing, 0, b"abc")
        assert missing.read_bytes() == b"abc"
        with pytest.raises(PendingFileUnavailableError):
            write_pending_chunk(missing, 5, b"xy")
        assert missing.read_bytes() == b"abc"
        write_pending_chunk(missing, 0, b"abcdef")
        write_pending_chunk(missing, 4, b"XY")
        assert missing.read_bytes() == b"abcdXY"
    finally:
        transfers_module.TRANSFER_CHUNK_SIZE = original_chunk


async def test_result_transfer_resumes_at_verified_boundary(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from optimizerr.server import transfers as transfers_module
    from optimizerr.server.state import AttemptInfo
    from optimizerr.server.transfers import ResultTransfer

    result = b"0123456789"
    requested: list[int] = []

    class FakeClient:
        async def download_chunk(
            self,
            url: str,
            api_key: str,
            attempt_id: str,
            *,
            offset: int,
            length: int,
            limiter: Any,
            on_progress: Any = None,
        ) -> tuple[bytes, str, int]:
            requested.append(offset)
            data = result[offset : offset + length]
            return data, hashlib.sha256(data).hexdigest(), len(result)

    class FakePool:
        def runtime_for(self, worker_id: int) -> Any:
            return SimpleNamespace(url="http://worker", api_key="key")

    async def output_ok(path: Path) -> bool:
        return True

    async def noop_source(info: AttemptInfo) -> None:
        return None

    transfer = ResultTransfer(
        client=FakeClient(),  # type: ignore[arg-type]
        limiter=TransferRateLimiter(0),
        worker_pool=FakePool(),  # type: ignore[arg-type]
        check_output_storage=output_ok,
    )
    output = tmp_path / "out" / "Movie - 1080p.mp4"
    info = AttemptInfo(
        attempt_id="a" * 32,
        job_id=1,
        file_id=1,
        worker_id=1,
        source_path=tmp_path / "source.mkv",
        output_path=output,
        source_size_bytes=4,
        source_mtime_ns=1,
        duration_seconds=1.0,
        is_hdr=False,
        source_name="source.mkv",
    )
    original_chunk = transfers_module.TRANSFER_CHUNK_SIZE
    transfers_module.TRANSFER_CHUNK_SIZE = 4
    try:
        pending = pending_path_for(output, info.attempt_id)
        pending.parent.mkdir(parents=True)
        # A full-looking partial chunk is re-downloaded from the last durable boundary.
        pending.write_bytes(b"012345")
        path = await transfer.download(
            info, len(result), on_progress=lambda _p: None, check_source=noop_source
        )
        assert requested == [4, 8]
        assert path.read_bytes() == result

        # Missing pending file starts from zero.
        requested.clear()
        pending.unlink()
        path = await transfer.download(
            info, len(result), on_progress=lambda _p: None, check_source=noop_source
        )
        assert requested == [0, 4, 8]
        assert path.read_bytes() == result
    finally:
        transfers_module.TRANSFER_CHUNK_SIZE = original_chunk


async def test_cancelled_pending_write_is_not_recreated(tmp_path: Path) -> None:
    import contextlib
    import threading
    from types import SimpleNamespace

    from optimizerr.server.filesystem import await_blocking
    from optimizerr.server.job_manager import JobManager

    pending = tmp_path / "out" / "file.pending"
    started = threading.Event()
    release = threading.Event()

    def blocking_write() -> None:
        pending.parent.mkdir(parents=True, exist_ok=True)
        started.set()
        release.wait(2.0)
        pending.write_bytes(b"late")

    async def runner() -> None:
        await await_blocking(blocking_write)

    task = asyncio.create_task(runner())
    await asyncio.to_thread(started.wait, 2.0)
    task.cancel()
    dummy = SimpleNamespace(_cleanup_tasks=set())
    JobManager._schedule_pending_cleanup(dummy, task, pending)  # type: ignore[arg-type]
    await asyncio.sleep(0.05)
    assert not pending.exists()
    release.set()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    await asyncio.gather(*dummy._cleanup_tasks)
    assert not pending.exists()


async def test_worker_load_discards_extra_bytes_and_unusable_jobs(tmp_path: Path) -> None:
    from optimizerr.worker.manager import WorkerManager

    spec = {
        "source_size_bytes": 8,
        "source_mtime_ns": 1,
        "duration_seconds": 1.0,
        "is_hdr": False,
    }

    def make_work_dir(name: str) -> Path:
        work = tmp_path / name
        (work / "jobs").mkdir(parents=True)
        return work

    def write_job(
        work: Path,
        attempt: str,
        manifest: dict[str, Any],
        *,
        source: bytes | None = None,
        result: bytes | None = None,
    ) -> Path:
        directory = work / "jobs" / attempt
        directory.mkdir(parents=True)
        (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        if source is not None:
            (directory / "source.bin").write_bytes(source)
        if result is not None:
            (directory / "result.mp4").write_bytes(result)
        return directory

    # Extra unverified source bytes beyond the manifest boundary are ignored.
    work1 = make_work_dir("work1")
    attempt = "a" * 32
    write_job(
        work1,
        attempt,
        {"attempt_id": attempt, "spec": spec, "state": "receiving", "received_bytes": 4},
        source=b"abcdefgh",
    )
    manager1 = WorkerManager(
        WorkerSettings(worker_api_key="x" * 10, worker_work_dir=work1)
    )
    await manager1.load()
    assert manager1.current is not None
    assert manager1.current.received_bytes == 4 and manager1.current.state == "receiving"
    await manager1.shutdown()

    # A damaged manifest does not stop the worker from starting.
    work2 = make_work_dir("work2")
    bad = work2 / "jobs" / "bad"
    bad.mkdir()
    (bad / "manifest.json").write_text("{not json", encoding="utf-8")
    manager2 = WorkerManager(
        WorkerSettings(worker_api_key="x" * 10, worker_work_dir=work2)
    )
    await manager2.load()
    assert manager2.current is None and not bad.exists()

    # A completed job whose result vanished is discarded instead of re-encoded
    # under the same attempt ID.
    work3 = make_work_dir("work3")
    attempt3 = "b" * 32
    directory = write_job(
        work3,
        attempt3,
        {
            "attempt_id": attempt3,
            "spec": spec,
            "state": "transcoded",
            "received_bytes": 8,
            "result_size_bytes": 10,
        },
        source=b"abcdefgh",
    )
    manager3 = WorkerManager(
        WorkerSettings(worker_api_key="x" * 10, worker_work_dir=work3)
    )
    await manager3.load()
    assert manager3.current is None and not directory.exists()

    work4 = make_work_dir("work4")
    attempt4 = "c" * 32
    directory4 = write_job(
        work4,
        attempt4,
        {
            "attempt_id": attempt4,
            "spec": spec,
            "state": "transcoded",
            "received_bytes": 8,
            "result_size_bytes": 10,
        },
        source=b"abcdefgh",
        result=b"short",
    )
    manager4 = WorkerManager(
        WorkerSettings(worker_api_key="x" * 10, worker_work_dir=work4)
    )
    await manager4.load()
    assert manager4.current is None and not directory4.exists()


async def test_worker_pool_ignores_stale_and_incompatible_polls(tmp_path: Path) -> None:
    from optimizerr import PROTOCOL_VERSION
    from optimizerr.server.notifications import NotificationService
    from optimizerr.server.state import RuntimeState, WorkerRuntime
    from optimizerr.server.worker_pool import WorkerPool
    from optimizerr.shared.models import (
        WorkerJobStatus,
        WorkerStatusResponse,
    )

    class FakeClient:
        def __init__(self) -> None:
            self.gate: asyncio.Event | None = None
            self.status: WorkerStatusResponse | None = None
            self.deleted: list[tuple[str, str, str]] = []

        async def get_status(self, url: str, api_key: str, *, timeout: float) -> Any:
            if self.gate is not None:
                gate = self.gate
                self.gate = None
                await gate.wait()
            assert self.status is not None
            return self.status

        async def delete_job(self, url: str, api_key: str, attempt_id: str) -> None:
            self.deleted.append((url, api_key, attempt_id))

    db = await DatabaseManager.open(tmp_path / "workers.db")
    settings = ServerSettings(data_dir=tmp_path / "data")
    state = RuntimeState()
    notifications = NotificationService(db)
    fake = FakeClient()
    pool = WorkerPool(
        db, settings, state, fake, notifications  # type: ignore[arg-type]
    )
    try:
        runtime = WorkerRuntime(
            id=1, name="w", url="http://old", api_key="old", enabled=True
        )
        state.workers[1] = runtime
        runtime.generation = 0
        runtime.online = False
        # A status response from the old connection is ignored after a change.
        gate = asyncio.Event()
        fake.gate = gate
        fake.status = WorkerStatusResponse(
            protocol_version=PROTOCOL_VERSION,
            version="2",
            worker_name="w",
            free_disk_bytes=100,
            job=None,
        )
        poll = asyncio.create_task(pool._poll_worker(1))
        await asyncio.sleep(0.01)
        runtime.generation = 1
        runtime.url = "http://new"
        runtime.api_key = "new"
        gate.set()
        await poll
        assert runtime.online is False and runtime.status is None
        assert runtime.last_error is None

        # Incompatible workers never have stale jobs deleted.
        fake.status = WorkerStatusResponse(
            protocol_version=PROTOCOL_VERSION + 99,
            version="1",
            worker_name="w",
            free_disk_bytes=100,
            job=WorkerJobStatus(attempt_id="stale", state="transcoding"),
        )
        await pool._poll_worker(1)
        assert runtime.protocol_ok is False
        assert fake.deleted == []
        assert runtime.last_error is not None and "Incompatible" in runtime.last_error

        # A compatible worker's stale job is deleted through the recorded
        # connection details.
        fake.status = WorkerStatusResponse(
            protocol_version=PROTOCOL_VERSION,
            version="1",
            worker_name="w",
            free_disk_bytes=100,
            job=WorkerJobStatus(attempt_id="stale", state="transcoding"),
        )
        await pool._poll_worker(1)
        assert fake.deleted == [("http://new", "new", "stale")]

        # sync_from_db bumps generation and resets health on connection changes.
        async with db.session() as session:
            session.add(Worker(id=2, name="w2", url="http://one", api_key="key1", enabled=True))
            await session.commit()
        await pool.sync_from_db()
        runtime2 = state.workers[2]
        runtime2.online = True
        runtime2.status = fake.status
        runtime2.last_error = "old"
        async with db.session() as session:
            row = await session.get(Worker, 2)
            assert row is not None
            row.url = "http://two"
            await session.commit()
        await pool.sync_from_db()
        assert runtime2.generation == 1 and runtime2.url == "http://two"
        assert runtime2.online is False and runtime2.status is None and runtime2.last_error is None
    finally:
        await db.close()


async def test_stats_service_limits_totals_and_orders(tmp_path: Path) -> None:
    from optimizerr.db.models import Job, MediaFile
    from optimizerr.server.notifications import NotificationService
    from optimizerr.server.stats_service import StatsService
    from optimizerr.server.state import RuntimeState
    from optimizerr.server.worker_client import WorkerClient
    from optimizerr.server.worker_pool import WorkerPool

    db = await DatabaseManager.open(tmp_path / "stats.db")
    settings = ServerSettings(data_dir=tmp_path / "data")
    state = RuntimeState()
    limiter = TransferRateLimiter(0)
    notifications = NotificationService(db)
    client = WorkerClient()
    pool = WorkerPool(db, settings, state, client, notifications)
    try:
        async with db.session() as session:
            lib = Library(name="Movies", path=str(tmp_path / "lib"))
            session.add(lib)
            await session.flush()

            async def add_job(
                name: str,
                job_state: str,
                *,
                updated: float,
                created: float,
                error: str | None = None,
            ) -> int:
                media = MediaFile(
                    library_id=lib.id,
                    relative_path=name,
                    source_path=f"/lib/{name}",
                    size_bytes=1,
                    mtime_ns=1,
                    revision=1,
                    handled_revision=1,
                )
                session.add(media)
                await session.flush()
                job = Job(
                    file_id=media.id,
                    file_revision=1,
                    source_size_bytes=1,
                    source_mtime_ns=1,
                    output_path=f"/out/{name}.mp4",
                    state=job_state,
                    failure_count=0,
                    error_string=error,
                    created_at_epoch=created,
                    updated_at_epoch=updated,
                )
                session.add(job)
                await session.flush()
                return job.id

            finished_ids: dict[str, int] = {}
            for index in range(1, 106):
                # Job 1 finishes last even though its ID is oldest.
                updated = 1000.0 if index == 1 else float(index)
                finished_ids[f"f{index}.mkv"] = await add_job(
                    f"f{index}.mkv", "finished", updated=updated, created=float(index)
                )
            for index in range(60):
                await add_job(f"q{index}.mkv", "queued", updated=10.0, created=10.0)
            for index in range(50):
                await add_job(f"p{index}.mkv", "pending", updated=10.0, created=10.0)
            for index in range(60):
                await add_job(
                    f"failed{index}.mkv",
                    "failed",
                    updated=float(index),
                    created=1.0,
                    error="boom",
                )
            for index in range(60):
                await add_job(
                    f"blocked{index}.mkv",
                    "blocked",
                    updated=5000.0 + index,
                    created=1.0,
                    error="conflict",
                )
            await session.commit()

        stats = await StatsService(db, state, limiter, pool).build_stats()
        assert stats.total_finished_jobs == 105
        assert stats.total_queued_jobs == 110
        assert stats.total_errored_jobs == 120
        finished = [job for job in stats.jobs if job.state == "finished"]
        assert len(finished) == 100
        assert finished[0].id == finished_ids["f1.mkv"]
        assert "f2.mkv" not in {job.display_name for job in finished}
        queued = [job for job in stats.jobs if job.state in ("queued", "pending")]
        assert len(queued) == 100
        assert [job.state for job in queued[:60]] == ["queued"] * 60
        assert queued[0].id < queued[59].id
        assert [job.state for job in queued[60:]] == ["pending"] * 40
        errored = [job for job in stats.jobs if job.state in ("failed", "blocked")]
        assert len(errored) == 100
        assert [job.state for job in errored[:60]] == ["failed"] * 60
        assert errored[0].error_string == "boom"
        assert [job.state for job in errored[60:]] == ["blocked"] * 40
    finally:
        await client.close()
        await db.close()
