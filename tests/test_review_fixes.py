from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
import time
from pathlib import Path

import httpx
import pytest

from tests.harness import (
    assert_optimized_output,
    copy_file,
    ensure_newer,
    fetch_stats,
    jobs_by_name,
    wait_until,
)
from tests.stack import Stack
from tests.test_e2e import NotificationCapture, _jobs_dump


def _job_rows(stack: Stack) -> list[tuple[str, int, int, str, int, bool, bool]]:
    """(relative path, job id, revision, state, failure_count, has retry, owns)."""
    connection = sqlite3.connect(stack.data_dir / "optimizerr.db")
    try:
        rows = connection.execute(
            "SELECT m.relative_path, j.id, j.file_revision, j.state, j.failure_count, "
            "j.run_after_epoch IS NOT NULL, j.owns_output "
            "FROM jobs j JOIN media_files m ON m.id = j.file_id ORDER BY j.id"
        ).fetchall()
        return [
            (str(row[0]), int(row[1]), int(row[2]), str(row[3]), int(row[4]), bool(row[5]), bool(row[6]))
            for row in rows
        ]
    finally:
        connection.close()


def _db_counts(stack: Stack) -> tuple[int, int]:
    connection = sqlite3.connect(stack.data_dir / "optimizerr.db")
    try:
        media = connection.execute("SELECT COUNT(*) FROM media_files").fetchone()[0]
        jobs = connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        return int(media), int(jobs)
    finally:
        connection.close()


# --------------------------------------------------------------- retry budget


def test_e2e_failed_ffmpeg_stops_at_retry_limit_and_manual_retry_recovers(
    tmp_path: Path, video_4k_sdr: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from optimizerr.worker import transcoder as transcoder_module

    real_command = transcoder_module.build_ffmpeg_command
    calls: list[Path] = []
    mode = {"fail": True}

    def patched_command(input_path: Path, output_path: Path, *, is_hdr: bool) -> list[str]:
        calls.append(input_path)
        if mode["fail"]:
            return [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                "does-not-exist.mkv",
                str(output_path),
            ]
        return real_command(input_path, output_path, is_hdr=is_hdr)

    monkeypatch.setattr(transcoder_module, "build_ffmpeg_command", patched_command)
    stack = Stack(tmp_path)
    capture = NotificationCapture()
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server(scan_interval_seconds=1)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        httpx.post(
            f"{server_url}/api/notifications",
            json={"name": "capture", "url": capture.url, "enabled": True},
        ).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")

        def movie() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        wait_until(
            lambda: movie().get("state") == "failed"
            and movie().get("processing_tries") == 3
            and movie().get("next_retry_at") is None,
            timeout=60,
            description="failed after three tries",
        )
        assert len(calls) == 3
        wait_until(
            lambda: capture.titles().count("Optimization failed") == 1,
            timeout=15,
            description="single final failure notification",
        )
        time.sleep(1.5)
        assert len(calls) == 3

        mode["fail"] = False
        job_id = movie()["id"]
        assert httpx.post(f"{server_url}/api/jobs/{job_id}/retry").status_code == 200
        wait_until(lambda: movie().get("state") == "finished", timeout=60, description="retry finished")
        assert len(calls) == 4
        assert movie()["processing_tries"] == 1
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()
        capture.stop()


# ------------------------------------------------- deletion and obsolete jobs


def test_e2e_deleted_sources_cancel_queued_and_stop_failed_retries(
    tmp_path: Path, video_4k_sdr: Path, video_1080p: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        queued = copy_file(video_4k_sdr, stack.library / "Queued.mkv")
        broken = stack.library / "Broken.mkv"
        broken.write_bytes(b"not a video")
        copy_file(video_1080p, stack.library / "Keep.mp4")
        server_url = stack.start_server(scan_interval_seconds=1)

        def queued_job() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Queued.mkv", {})

        def broken_row() -> tuple[str, int, int, str, int, bool, bool] | None:
            return next((row for row in _job_rows(stack) if row[0] == "Broken.mkv"), None)

        def broken_failed() -> bool:
            row = broken_row()
            return row is not None and row[3] == "failed"

        def broken_retired() -> bool:
            row = broken_row()
            return row is not None and not row[5]

        wait_until(lambda: queued_job().get("state") == "queued", timeout=30, description="queued")
        wait_until(broken_failed, timeout=30, description="broken file failed once")
        queued.unlink()
        broken.unlink()
        wait_until(
            lambda: next((row[3] for row in _job_rows(stack) if row[0] == "Queued.mkv"), None)
            == "cancelled",
            timeout=15,
            description="queued job cancelled on deletion",
        )
        wait_until(broken_retired, timeout=15, description="failed job retry schedule cleared")
        broken_before = broken_row()
        assert broken_before is not None and broken_before[3] == "failed"

        # The manager must stay idle instead of spinning on obsolete deadlines.
        assert stack.server is not None
        orchestrator = stack.server.app.state.orchestrator
        passes = 0
        original_pass = orchestrator.jobs.run_pass

        async def counted_pass() -> None:
            nonlocal passes
            passes += 1
            await original_pass()

        orchestrator.jobs.run_pass = counted_pass  # type: ignore[method-assign]
        time.sleep(2.5)
        assert passes <= 8, passes
        assert broken_row() == broken_before
        assert fetch_stats(server_url)["jobs"] == []
    finally:
        stack.stop_all()


def test_e2e_replaced_failed_job_is_retired_without_spinning(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        bad = stack.library / "Movie.mkv"
        bad.write_bytes(b"not a video")
        server_url = stack.start_server(scan_interval_seconds=1)
        wait_until(
            lambda: any(row[3] == "failed" for row in _job_rows(stack)),
            timeout=30,
            description="first revision failed",
        )
        copy_file(video_4k_sdr, bad)
        wait_until(
            lambda: len(_job_rows(stack)) == 2 and _job_rows(stack)[1][3] in ("pending", "queued"),
            timeout=15,
            description="replacement job planned",
        )
        old = _job_rows(stack)[0]
        assert old[3] == "failed" and old[4] >= 1 and old[5] is False

        assert stack.server is not None
        orchestrator = stack.server.app.state.orchestrator
        passes = 0
        original_pass = orchestrator.jobs.run_pass

        async def counted_pass() -> None:
            nonlocal passes
            passes += 1
            await original_pass()

        orchestrator.jobs.run_pass = counted_pass  # type: ignore[method-assign]
        time.sleep(2.5)
        assert passes <= 8, passes
        assert _job_rows(stack)[0] == old
        assert len(_job_rows(stack)) == 2
    finally:
        stack.stop_all()


# ----------------------------------------------------- adoption and collisions


def test_e2e_same_mtime_replacement_is_not_adopted(
    tmp_path: Path, video_4k_sdr: Path, video_4k_long: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        source = copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server(settle_seconds=0.4)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")

        def movie() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        wait_until(lambda: movie().get("state") == "finished", timeout=60, description="first version")
        first_id = movie()["id"]
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"

        def replacement_finished() -> bool:
            current = movie()
            return current.get("state") == "finished" and current.get("id") != first_id

        stat = source.stat()
        replacement = copy_file(video_4k_long, stack.root / "replacement.mkv")
        os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        os.replace(replacement, source)
        wait_until(
            lambda: len(_job_rows(stack)) == 2,
            timeout=15,
            description="new revision planned",
        )
        wait_until(replacement_finished, timeout=90, description="replacement transcoded")
        assert [row[3] for row in _job_rows(stack)] == ["finished", "finished"]
        assert_optimized_output(output)
    finally:
        stack.stop_all()


def test_e2e_sibling_added_after_finish_is_blocked_not_adopted(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        source = copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        stack.start_worker("w1")
        stack.register_worker("w1")

        def states() -> list[tuple[str, str, str | None]]:
            return [
                (row[0], row[3], None)
                for row in _job_rows(stack)
            ]

        wait_until(
            lambda: any(row[0] == "Movie.mkv" and row[3] == "finished" for row in _job_rows(stack)),
            timeout=60,
            description="first source finished",
        )
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        original = output.read_bytes()
        sibling = copy_file(video_4k_sdr, stack.root / "sibling.mp4")
        old = source.stat().st_mtime_ns - 1_000_000_000
        os.utime(sibling, ns=(old, old))
        os.replace(sibling, stack.library / "Movie.mp4")

        wait_until(
            lambda: any(row[0] == "Movie.mp4" and row[3] == "blocked" for row in _job_rows(stack)),
            timeout=15,
            description="sibling blocked by ownership",
        )
        rows = _job_rows(stack)
        sibling_row = next(row for row in rows if row[0] == "Movie.mp4")
        assert sibling_row[6] is False
        assert output.read_bytes() == original
        blocked = jobs_by_name(fetch_stats(server_url))["Movie.mp4"]
        assert "already assigned to another source" in blocked["error_string"]
        assert states()  # sanity
    finally:
        stack.stop_all()


# ------------------------------------------------------- transfer robustness


def test_e2e_worker_connection_change_releases_active_attempt(
    tmp_path: Path, video_4k_long: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_long, stack.library / "Movie.mkv")
        server_url = stack.start_server(worker_offline_grace_seconds=30.0)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        worker = stack.start_worker("w1")
        registered = stack.register_worker("w1")

        def movie() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        wait_until(
            lambda: movie().get("state") in ("uploading", "transcoding"),
            timeout=30,
            description="active attempt",
        )
        unreachable_port = 1
        began = time.monotonic()
        httpx.patch(
            f"{server_url}/api/workers/{registered['id']}",
            json={"url": f"http://127.0.0.1:{unreachable_port}"},
        ).raise_for_status()
        wait_until(
            lambda: movie().get("state") in ("pending", "queued"),
            timeout=5,
            description="attempt released immediately on connection change",
        )
        assert time.monotonic() - began < 5.0
        assert movie()["processing_tries"] == 0
        # The old connection was used to cancel and clean up the worker job.
        status = httpx.get(
            f"{worker.url}/v1/status",
            headers={"Authorization": f"Bearer {stack.api_keys['w1']}"},
        ).json()
        assert status["job"] is None
        work_jobs = stack.worker_work_dir / "w1" / "jobs"
        wait_until(lambda: not any(work_jobs.iterdir()), timeout=10, description="old worker cleaned")

        httpx.patch(
            f"{server_url}/api/workers/{registered['id']}",
            json={"url": worker.url},
        ).raise_for_status()
        wait_until(lambda: movie().get("state") == "finished", timeout=90, description="finished on restored worker")
        assert movie()["processing_tries"] == 1
        assert [row[3] for row in _job_rows(stack)] == ["finished"]
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()


def test_e2e_library_vanishing_at_publish_postpones_and_recovers(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")
        assert stack.server is not None
        orchestrator = stack.server.app.state.orchestrator
        transfer = orchestrator.jobs.runner.result_transfer
        original_download = transfer.download
        moved = {"done": False}

        async def download_then_hide_library(info, size, **kwargs):
            path = await original_download(info, size, **kwargs)
            if not moved["done"]:
                moved["done"] = True
                stack.library.rename(tmp_path / "unmounted")
            return path

        transfer.download = download_then_hide_library

        def movie() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        wait_until(
            lambda: moved["done"] and movie().get("state") == "downloading",
            timeout=60,
            description="completion postponed while library unavailable",
        )
        media_rows = sqlite3.connect(stack.data_dir / "optimizerr.db").execute(
            "SELECT deleted_at_epoch FROM media_files"
        ).fetchall()
        assert media_rows == [(None,)]
        (tmp_path / "unmounted").rename(stack.library)
        wait_until(lambda: movie().get("state") == "finished", timeout=60, description="finished after library returns")
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()


# ----------------------------------------------------------- storage settings


def test_api_storage_validation_and_lifecycle(tmp_path: Path) -> None:
    stack = Stack(tmp_path)
    try:
        other_root = tmp_path / "other" / "Movies"
        other_root.mkdir(parents=True)
        nested = stack.library / "nested"
        nested.mkdir()
        server_url = stack.start_server(configure=False)
        assert httpx.get(f"{server_url}/api/libraries").json() == []
        assert httpx.get(f"{server_url}/api/output-directory").json() == {
            "path": None,
            "configured": False,
            "available": False,
        }
        assert httpx.post(f"{server_url}/api/libraries", json={"path": "relative/path"}).status_code == 422
        assert httpx.post(f"{server_url}/api/libraries", json={"path": str(tmp_path / "missing")}).status_code == 422
        created = httpx.post(
            f"{server_url}/api/libraries", json={"path": str(stack.library), "name": "Movies"}
        )
        assert created.status_code == 201, created.text
        library = created.json()
        assert library["name"] == "Movies" and library["available"] is True
        duplicate = httpx.post(
            f"{server_url}/api/libraries", json={"path": str(other_root), "name": "movies"}
        )
        assert duplicate.status_code == 422 and "already exists" in duplicate.json()["detail"]
        overlap = httpx.post(f"{server_url}/api/libraries", json={"path": str(nested)})
        assert overlap.status_code == 422 and "overlaps" in overlap.json()["detail"]
        second = httpx.post(
            f"{server_url}/api/libraries", json={"path": str(other_root), "name": "Movies 2"}
        )
        assert second.status_code == 201, second.text

        assert httpx.put(
            f"{server_url}/api/output-directory", json={"path": str(nested)}
        ).status_code == 422
        assert httpx.put(
            f"{server_url}/api/output-directory", json={"path": str(stack.library)}
        ).status_code == 422
        saved = httpx.put(
            f"{server_url}/api/output-directory", json={"path": str(stack.output_dir)}
        )
        assert saved.status_code == 200, saved.text
        assert saved.json() == {
            "path": str(stack.output_dir.resolve()),
            "configured": True,
            "available": True,
        }
        # No marker files are written; access to the directory is the operator's
        # responsibility.
        assert not (stack.output_dir / ".optimizerr-output").exists()
        assert httpx.get(f"{server_url}/api/output-directory").json()["available"] is True
        assert (
            httpx.put(
                f"{server_url}/api/output-directory", json={"path": str(tmp_path / "gone")}
            ).status_code
            == 422
        )

        assert httpx.delete(f"{server_url}/api/libraries/{library['id']}").status_code == 204
        remaining = httpx.get(f"{server_url}/api/libraries").json()
        assert [item["name"] for item in remaining] == ["Movies 2"]
        assert httpx.delete(f"{server_url}/api/libraries/{library['id']}").status_code == 404
    finally:
        stack.stop_all()


def test_e2e_start_without_output_dir_leaves_files_unhandled(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server(configure=False, scan_interval_seconds=1)
        # Nothing configured yet: the server runs and reports empty state.
        assert fetch_stats(server_url)["jobs"] == []
        assert httpx.post(
            f"{server_url}/api/libraries", json={"path": str(stack.library)}
        ).status_code == 201
        connection = sqlite3.connect(stack.data_dir / "optimizerr.db")
        try:
            connection.execute("PRAGMA foreign_keys=ON")
        finally:
            connection.close()
        wait_until(lambda: _db_counts(stack)[0] == 1, timeout=15, description="file scanned")
        time.sleep(1.5)
        assert _db_counts(stack) == (1, 0)
        saved = httpx.put(
            f"{server_url}/api/output-directory", json={"path": str(stack.output_dir)}
        )
        assert saved.status_code == 200
        stack.start_worker("w1")
        stack.register_worker("w1")
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state") == "finished",
            timeout=60,
            description="processed after output directory configured",
        )
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()


def test_e2e_remove_library_stops_active_attempt_and_deletes_history(
    tmp_path: Path, video_4k_long: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_long, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        worker = stack.start_worker("w1")
        stack.register_worker("w1")
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state")
            in ("uploading", "transcoding"),
            timeout=30,
            description="active before removal",
        )
        library_id = httpx.get(f"{server_url}/api/libraries").json()[0]["id"]
        assert httpx.delete(f"{server_url}/api/libraries/{library_id}").status_code == 204
        wait_until(lambda: _db_counts(stack) == (0, 0), timeout=15, description="history deleted")
        status = httpx.get(
            f"{worker.url}/v1/status",
            headers={"Authorization": f"Bearer {stack.api_keys['w1']}"},
        ).json()
        assert status["job"] is None
        work_jobs = stack.worker_work_dir / "w1" / "jobs"
        wait_until(lambda: not any(work_jobs.iterdir()), timeout=10, description="worker job cleaned")
        assert not (stack.output_dir / "Movies" / "Movie - 1080p.mp4").exists()
        assert (stack.library / "Movie.mkv").is_file()
    finally:
        stack.stop_all()


def test_e2e_output_directory_change_reevaluates_files(
    tmp_path: Path, video_4k_sdr: Path, video_4k_hdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Moved.mkv")
        copy_file(video_4k_hdr, stack.library / "Left.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")

        def jobs() -> dict:
            return jobs_by_name(fetch_stats(server_url))

        wait_until(
            lambda: jobs().get("Moved.mkv", {}).get("state") == "finished"
            and jobs().get("Left.mkv", {}).get("state") == "finished",
            timeout=90,
            description="both finished in original directory",
        )
        new_output = tmp_path / "output2"
        new_output.mkdir()
        moved_output = new_output / "Movies" / "Moved - 1080p.mp4"
        moved_output.parent.mkdir(parents=True)
        shutil.move(stack.output_dir / "Movies" / "Moved - 1080p.mp4", moved_output)
        moved_bytes = moved_output.read_bytes()

        response = httpx.put(
            f"{server_url}/api/output-directory", json={"path": str(new_output)}
        )
        assert response.status_code == 200, response.text

        def re_evaluated() -> bool:
            rows = _job_rows(stack)
            moved_rows = [row for row in rows if row[0] == "Moved.mkv"]
            left_rows = [row for row in rows if row[0] == "Left.mkv"]
            return (
                [row[3] for row in moved_rows] == ["finished", "skipped"]
                and moved_rows[-1][6] is True
                and len(left_rows) == 2
                and left_rows[-1][3] == "finished"
            )

        wait_until(
            re_evaluated,
            timeout=90,
            description="moved output adopted and unmoved output transcoded again",
        )
        assert moved_output.read_bytes() == moved_bytes
        assert_optimized_output(new_output / "Movies" / "Left - 1080p.mp4", hdr=True)
        assert moved_output.is_file()
        assert not (new_output / "Movies" / "Left - 1080p.mp4.pending").exists()
    finally:
        stack.stop_all()


# ------------------------------------------------------------ deleted outputs


def test_e2e_deleted_output_is_rebuilt_and_history_kept(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server(scan_interval_seconds=1)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")

        def movie() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        wait_until(lambda: movie().get("state") == "finished", timeout=60, description="first finish")
        first_id = movie()["id"]
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        assert_optimized_output(output)
        output.unlink()

        def rebuilt() -> bool:
            current = movie()
            return current.get("state") == "finished" and current.get("id") != first_id

        wait_until(rebuilt, timeout=60, description="deleted output rebuilt")
        assert_optimized_output(output)
        rows = [row for row in _job_rows(stack) if row[0] == "Movie.mkv"]
        assert [row[3] for row in rows] == ["finished", "finished"]
        assert rows[1][6] is True
        stats = fetch_stats(server_url)
        assert stats["total_finished_jobs"] == 1
        assert len(stats["jobs"]) == 1
    finally:
        stack.stop_all()


def test_e2e_output_deleted_while_server_stopped_is_rebuilt(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server(scan_interval_seconds=1)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state") == "finished",
            timeout=60,
            description="first finish",
        )
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        stack.stop_server()
        output.unlink()
        restarted = stack.start_server(scan_interval_seconds=1)

        def rebuilt_after_restart() -> bool:
            rows = [row for row in _job_rows(stack) if row[0] == "Movie.mkv"]
            latest = jobs_by_name(fetch_stats(restarted)).get("Movie.mkv", {})
            return (
                len(rows) == 2
                and rows[1][3] == "finished"
                and latest.get("state") == "finished"
                and latest.get("id") == rows[1][1]
            )

        wait_until(rebuilt_after_restart, timeout=60, description="rebuilt after restart")
        assert_optimized_output(output)
    finally:
        stack.stop_all()


def test_e2e_adopted_output_deleted_is_transcoded(
    tmp_path: Path, video_4k_sdr: Path, video_1080p: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        source = copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        copy_file(video_1080p, stack.library / "Short.mp4")
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        copy_file(video_1080p, output)
        ensure_newer(output, source)
        server_url = stack.start_server(scan_interval_seconds=1)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")
        wait_until(
            lambda: any(row[0] == "Movie.mkv" and row[3] == "skipped" for row in _job_rows(stack)),
            timeout=30,
            description="existing output adopted",
        )
        output.unlink()
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state") == "finished",
            timeout=60,
            description="adopted output transcoded after deletion",
        )
        assert_optimized_output(output)
        rows = _job_rows(stack)
        assert [row[3] for row in rows if row[0] == "Movie.mkv"] == ["skipped", "finished"]
        # A non-4K skip never owned an output and is not re-queued.
        assert [row[3] for row in rows if row[0] == "Short.mp4"] == ["skipped"]
    finally:
        stack.stop_all()


def test_e2e_unmounted_output_share_does_not_requeue(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server(scan_interval_seconds=1)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state") == "finished",
            timeout=60,
            description="first finish",
        )
        hidden = tmp_path / "output-unmounted"
        stack.output_dir.rename(hidden)
        time.sleep(3.5)
        assert [row[3] for row in _job_rows(stack)] == ["finished"]
        hidden.rename(stack.output_dir)
        time.sleep(2.5)
        assert [row[3] for row in _job_rows(stack)] == ["finished"]

        # Deleting the whole library folder of outputs (but keeping the marker)
        # is a real deletion and is re-queued.
        shutil.rmtree(stack.output_dir / "Movies")

        def rebuilt_after_folder_delete() -> bool:
            rows = _job_rows(stack)
            latest = jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})
            return (
                len(rows) == 2
                and rows[1][3] == "finished"
                and latest.get("state") == "finished"
                and latest.get("id") == rows[1][1]
            )

        wait_until(
            rebuilt_after_folder_delete,
            timeout=60,
            description="rebuilt after deleting output folder",
        )
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()


def test_e2e_source_and_output_deleted_does_not_requeue(
    tmp_path: Path, video_4k_sdr: Path, video_1080p: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        source = copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        copy_file(video_1080p, stack.library / "Keep.mp4")
        server_url = stack.start_server(scan_interval_seconds=1)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state") == "finished",
            timeout=60,
            description="first finish",
        )
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        source.unlink()
        output.unlink()
        time.sleep(3.5)
        rows = [row for row in _job_rows(stack) if row[0] == "Movie.mkv"]
        assert [row[3] for row in rows] == ["finished"]
        assert not output.exists()
        assert fetch_stats(server_url)["jobs"] == []
    finally:
        stack.stop_all()


def test_e2e_foreign_file_after_output_deletion_is_not_overwritten(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        source = copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server(scan_interval_seconds=1, settle_seconds=1.5)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state") == "finished",
            timeout=60,
            description="first finish",
        )
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        output.unlink()
        wait_until(lambda: len(_job_rows(stack)) == 2, timeout=15, description="requeued after deletion")
        output.write_bytes(b"foreign file")
        ensure_newer(output, source)
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state") == "blocked",
            timeout=60,
            description="blocked instead of overwriting foreign file",
        )
        assert output.read_bytes() == b"foreign file"
        assert "good output path already exists" in jobs_by_name(fetch_stats(server_url))["Movie.mkv"]["error_string"]
    finally:
        stack.stop_all()


# ------------------------------------------------------------------ recovery


def test_e2e_recovery_cancels_active_job_for_obsolete_revision(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        registered = stack.register_worker("w1")

        def movie() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        wait_until(lambda: movie().get("state") == "finished", timeout=60, description="first finish")
        first = _job_rows(stack)[0]
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        output.unlink()
        stack.stop_server()
        # Simulate a crash with an active attempt whose source revision was
        # already bumped by the scanner before the server stopped.
        connection = sqlite3.connect(stack.data_dir / "optimizerr.db")
        try:
            connection.execute("UPDATE media_files SET revision = revision + 1")
            connection.execute(
                "UPDATE jobs SET state = 'transcoding', attempt_id = ?, worker_id = ?, "
                "owns_output = 0, error_string = NULL WHERE id = ?",
                ("a" * 32, registered["id"], first[1]),
            )
            connection.commit()
        finally:
            connection.close()
        restarted = stack.start_server()
        wait_until(
            lambda: len([row for row in _job_rows(stack) if row[0] == "Movie.mkv"]) >= 2,
            timeout=15,
            description="replacement job created",
        )
        old = _job_rows(stack)[0]
        assert old[1] == first[1] and old[2] == first[2]
        assert old[3] == "cancelled"
        wait_until(
            lambda: any(
                row[0] == "Movie.mkv" and row[3] == "finished" and row[1] != first[1]
                for row in _job_rows(stack)
            ),
            timeout=60,
            description="replacement finished",
        )
        old_job = jobs_by_name(fetch_stats(restarted)).get("Movie.mkv", {})
        assert old_job.get("id") != first[1]
        connection = sqlite3.connect(stack.data_dir / "optimizerr.db")
        try:
            error = connection.execute(
                "SELECT error_string FROM jobs WHERE id = ?", (first[1],)
            ).fetchone()
        finally:
            connection.close()
        assert error == ("Source changed",)
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()


def test_e2e_recovery_finishes_job_with_persisted_publish_intent(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        registered = stack.register_worker("w1")
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state") == "finished",
            timeout=60,
            description="first finish",
        )
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        size = output.stat().st_size
        stack.stop_server()
        connection = sqlite3.connect(stack.data_dir / "optimizerr.db")
        try:
            connection.execute(
                "UPDATE jobs SET state = 'downloading', attempt_id = ?, worker_id = ?, "
                "owns_output = 0, publish_size_bytes = ? WHERE id = 1",
                ("a" * 32, registered["id"], size),
            )
            connection.commit()
        finally:
            connection.close()
        restarted = stack.start_server()

        def recovered() -> bool:
            rows = _job_rows(stack)
            return bool(rows) and rows[0][3] == "finished" and rows[0][6] is True

        wait_until(recovered, timeout=15, description="publish intent recovered")
        connection = sqlite3.connect(stack.data_dir / "optimizerr.db")
        try:
            row = connection.execute(
                "SELECT attempt_id, publish_size_bytes FROM jobs WHERE id = 1"
            ).fetchone()
        finally:
            connection.close()
        assert row == (None, None)
        assert_optimized_output(output)
        stats = fetch_stats(restarted)
        assert any(job["id"] == 1 and job["state"] == "finished" for job in stats["jobs"])
    finally:
        stack.stop_all()


# ---------------------------------------------------------------- protection


def test_server_rejects_cross_origin_mutations(tmp_path: Path) -> None:
    stack = Stack(tmp_path)
    try:
        server_url = stack.start_server()
        evil = {"Origin": "http://evil.example"}
        assert httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 1}, headers=evil).status_code == 403
        assert httpx.post(
            f"{server_url}/api/notifications/1/test", headers={"Sec-Fetch-Site": "cross-site"}
        ).status_code == 403
        same_origin = {"Origin": server_url}
        assert httpx.put(
            f"{server_url}/api/settings", json={"transfer_limit_kbps": 1234}, headers=same_origin
        ).status_code == 200
        # Requests without an Origin (curl, tests) keep working.
        assert httpx.put(
            f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}
        ).status_code == 200
        assert httpx.get(f"{server_url}/api/settings").status_code == 200
    finally:
        stack.stop_all()


# --------------------------------------------------- second review regressions


def test_api_storage_concurrent_overlaps_and_unavailable_resave(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    stack = Stack(tmp_path)
    try:
        server_url = stack.start_server(configure=False)
        parent = tmp_path / "media" / "Movies"
        nested = parent / "Nested"
        nested.mkdir(parents=True)

        def post_library(path: Path, name: str) -> int:
            return httpx.post(
                f"{server_url}/api/libraries",
                json={"path": str(path), "name": name},
                timeout=10,
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = sorted(
                pool.map(lambda args: post_library(*args), [(parent, "Parent"), (nested, "Nested")])
            )
        assert statuses == [201, 422], statuses
        assert len(httpx.get(f"{server_url}/api/libraries").json()) == 1

        out_root = tmp_path / "out-root"
        inner = out_root / "Inner"
        inner.mkdir(parents=True)

        def put_output() -> int:
            return httpx.put(
                f"{server_url}/api/output-directory",
                json={"path": str(out_root)},
                timeout=10,
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_out = pool.submit(put_output)
            f_inner = pool.submit(post_library, inner, "Inner")
            out_status, inner_status = f_out.result(), f_inner.result()
        combined = sorted([out_status, inner_status])
        assert combined[1] == 422, combined
        assert combined[0] in (200, 201), combined

        saved = tmp_path / "saved-out"
        saved.mkdir()
        assert httpx.put(
            f"{server_url}/api/output-directory", json={"path": str(saved)}, timeout=10
        ).status_code == 200
        hidden = tmp_path / "saved-out-hidden"
        saved.rename(hidden)
        # Re-saving an unavailable path is rejected and does not recreate it.
        assert httpx.put(
            f"{server_url}/api/output-directory", json={"path": str(saved)}, timeout=10
        ).status_code == 422
        assert not saved.exists()
        assert list(tmp_path.rglob(".optimizerr-output")) == []
    finally:
        stack.stop_all()


def test_e2e_foreign_empty_file_blocks_publish_without_failure(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")
        assert stack.server is not None
        orchestrator = stack.server.app.state.orchestrator
        original_complete = orchestrator.jobs.complete
        created = {"done": False}

        async def complete_with_empty_target(info, size, pending):
            target = Path(info.output_path)
            if not created["done"]:
                created["done"] = True
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"")
            return await original_complete(info, size, pending)

        orchestrator.jobs.complete = complete_with_empty_target  # type: ignore[method-assign]
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state")
            == "blocked",
            timeout=60,
            description="empty foreign file blocks publish",
        )
        assert output.is_file() and output.stat().st_size == 0
        row = _job_rows(stack)[0]
        assert row[3] == "blocked" and row[4] == 0
    finally:
        stack.stop_all()


def test_e2e_leftover_placeholder_is_not_adopted(tmp_path: Path, video_4k_sdr: Path) -> None:
    from optimizerr.server.filesystem import PLACEHOLDER_PREFIX

    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        output.parent.mkdir(parents=True)
        output.write_text(f"{PLACEHOLDER_PREFIX}{'a' * 32}", encoding="ascii")
        ensure_newer(output, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state")
            == "finished",
            timeout=60,
            description="placeholder replaced by a real output",
        )
        assert_optimized_output(output)
        rows = _job_rows(stack)
        assert [row[3] for row in rows] == ["finished"]
    finally:
        stack.stop_all()


def test_e2e_recovery_does_not_publish_from_deleted_source(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        source = copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        # Keep the library non-empty (with a non-video file) so the mount guard
        # does not treat the deletion as an unavailable share.
        (stack.library / "keep.txt").write_text("x", encoding="utf-8")
        server_url = stack.start_server(scan_interval_seconds=1)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        registered = stack.register_worker("w1")
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state")
            == "finished",
            timeout=60,
            description="first finish",
        )
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        old_bytes = output.read_bytes()
        stack.stop_server()
        attempt = "c" * 32
        pending = output.with_name(f"{output.name}.{attempt}.pending")
        pending.write_bytes(old_bytes)
        output.unlink()
        source.unlink()
        connection = sqlite3.connect(stack.data_dir / "optimizerr.db")
        try:
            connection.execute(
                "UPDATE jobs SET state = 'downloading', attempt_id = ?, worker_id = ?, "
                "owns_output = 0, publish_size_bytes = ? WHERE id = 1",
                (attempt, registered["id"], len(old_bytes)),
            )
            connection.commit()
        finally:
            connection.close()
        restarted = stack.start_server(scan_interval_seconds=1)
        wait_until(
            lambda: _job_rows(stack)[0][3] == "cancelled",
            timeout=20,
            description="deleted source job cancelled",
        )
        assert not output.exists()
        assert jobs_by_name(fetch_stats(restarted)).get("Movie.mkv", {}) == {}
    finally:
        stack.stop_all()


def test_e2e_recovery_does_not_publish_for_changed_source(
    tmp_path: Path, video_4k_sdr: Path, video_4k_long: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        source = copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server(scan_interval_seconds=1)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        registered = stack.register_worker("w1")
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state")
            == "finished",
            timeout=60,
            description="first finish",
        )
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        old_bytes = output.read_bytes()
        stack.stop_server()
        attempt = "d" * 32
        pending = output.with_name(f"{output.name}.{attempt}.pending")
        pending.write_bytes(old_bytes)
        output.unlink()
        copy_file(video_4k_long, source)
        connection = sqlite3.connect(stack.data_dir / "optimizerr.db")
        try:
            connection.execute(
                "UPDATE jobs SET state = 'downloading', attempt_id = ?, worker_id = ?, "
                "owns_output = 0, publish_size_bytes = ? WHERE id = 1",
                (attempt, registered["id"], len(old_bytes)),
            )
            connection.commit()
        finally:
            connection.close()
        restarted = stack.start_server(scan_interval_seconds=1)
        wait_until(
            lambda: _job_rows(stack)[0][3] == "cancelled",
            timeout=20,
            description="changed source job cancelled",
        )
        connection = sqlite3.connect(stack.data_dir / "optimizerr.db")
        try:
            error = connection.execute(
                "SELECT error_string FROM jobs WHERE id = 1"
            ).fetchone()
        finally:
            connection.close()
        assert error == ("Source changed",)
        # The old result was not published; the replacement job finishes later.
        wait_until(
            lambda: any(
                row[0] == "Movie.mkv" and row[3] == "finished" and row[1] != 1
                for row in _job_rows(stack)
            ),
            timeout=90,
            description="replacement finished",
        )
        assert_optimized_output(output)
        assert jobs_by_name(fetch_stats(restarted)).get("Movie.mkv", {}).get("id") != 1
    finally:
        stack.stop_all()


def test_e2e_publish_intent_survives_unavailable_output_directory(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server(scan_interval_seconds=1)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        registered = stack.register_worker("w1")
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state")
            == "finished",
            timeout=60,
            description="first finish",
        )
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        old_bytes = output.read_bytes()
        stack.stop_server()
        attempt = "e" * 32
        pending = output.with_name(f"{output.name}.{attempt}.pending")
        pending.write_bytes(old_bytes)
        output.unlink()
        connection = sqlite3.connect(stack.data_dir / "optimizerr.db")
        try:
            connection.execute(
                "UPDATE jobs SET state = 'downloading', attempt_id = ?, worker_id = ?, "
                "owns_output = 0, publish_size_bytes = ? WHERE id = 1",
                (attempt, registered["id"], len(old_bytes)),
            )
            connection.commit()
        finally:
            connection.close()
        hidden = tmp_path / "output-unmounted"
        stack.output_dir.rename(hidden)
        stack.start_server(scan_interval_seconds=1)
        try:
            time.sleep(2.5)
            connection = sqlite3.connect(stack.data_dir / "optimizerr.db")
            try:
                row = connection.execute(
                    "SELECT state, publish_size_bytes FROM jobs WHERE id = 1"
                ).fetchone()
            finally:
                connection.close()
            assert row == ("downloading", len(old_bytes))
            # The pending file moved with the directory and must not have been
            # published while the directory was unavailable.
            hidden_pending = hidden / pending.relative_to(stack.output_dir)
            assert hidden_pending.exists() and not output.exists()
            hidden.rename(stack.output_dir)

            def intent_cleared() -> bool:
                connection = sqlite3.connect(stack.data_dir / "optimizerr.db")
                try:
                    value = connection.execute(
                        "SELECT publish_size_bytes FROM jobs WHERE id = 1"
                    ).fetchone()
                finally:
                    connection.close()
                return value is not None and value[0] is None

            wait_until(intent_cleared, timeout=20, description="intent resolved after storage returns")
            assert not output.exists()
        finally:
            stack.stop_server()
    finally:
        stack.stop_all()


def test_e2e_output_dir_change_before_complete_does_not_publish_old(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")
        assert stack.server is not None
        orchestrator = stack.server.app.state.orchestrator
        new_output = tmp_path / "output2"
        new_output.mkdir()
        original_complete = orchestrator.jobs.complete
        switched = {"done": False}

        async def complete_after_switch(info, size, pending):
            if not switched["done"]:
                switched["done"] = True
                await orchestrator.set_output_dir(str(new_output))
            return await original_complete(info, size, pending)

        orchestrator.jobs.complete = complete_after_switch  # type: ignore[method-assign]

        def finished_new() -> bool:
            current = jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})
            return (
                current.get("state") == "finished"
                and current.get("output_path", "").startswith(str(new_output))
            )

        wait_until(finished_new, timeout=90, description="finished in new output directory")
        assert not (stack.output_dir / "Movies" / "Movie - 1080p.mp4").exists()
        assert_optimized_output(new_output / "Movies" / "Movie - 1080p.mp4")
        rows = _job_rows(stack)
        assert rows[0][3] == "cancelled" and rows[-1][3] == "finished"
    finally:
        stack.stop_all()


def test_e2e_output_outage_during_download_keeps_single_transcode(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")
        assert stack.server is not None
        orchestrator = stack.server.app.state.orchestrator
        transfer = orchestrator.jobs.runner.result_transfer
        original_download = transfer.download
        hidden = tmp_path / "output-hidden"
        hid = {"done": False}

        async def download_with_outage(info, size, **kwargs):
            if not hid["done"]:
                hid["done"] = True
                stack.output_dir.rename(hidden)

                async def restore() -> None:
                    await asyncio.sleep(1.5)
                    hidden.rename(stack.output_dir)

                asyncio.create_task(restore())
            return await original_download(info, size, **kwargs)

        transfer.download = download_with_outage  # type: ignore[method-assign]
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state")
            == "finished",
            timeout=60,
            description="finished after output outage during download",
        )
        rows = _job_rows(stack)
        assert [row[3] for row in rows] == ["finished"]
        assert rows[0][4] == 0
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
        assert not hidden.exists()
    finally:
        stack.stop_all()


def test_e2e_output_outage_at_publish_keeps_single_transcode(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")
        assert stack.server is not None
        orchestrator = stack.server.app.state.orchestrator
        original_complete = orchestrator.jobs.complete
        hidden = tmp_path / "output-hidden"
        hid = {"done": False}

        def restore_later() -> None:
            hidden.rename(stack.output_dir)

        async def complete_with_outage(info, size, pending):
            if not hid["done"]:
                hid["done"] = True
                stack.output_dir.rename(hidden)
                asyncio.get_running_loop().call_later(1.5, restore_later)
            return await original_complete(info, size, pending)

        orchestrator.jobs.complete = complete_with_outage  # type: ignore[method-assign]
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state")
            == "finished",
            timeout=60,
            description="finished after output outage at publish",
        )
        rows = _job_rows(stack)
        assert [row[3] for row in rows] == ["finished"]
        assert rows[0][4] == 0
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()


def test_e2e_worker_delete_does_not_dispatch_during_detachment(
    tmp_path: Path, video_4k_long: Path, video_4k_sdr: Path
) -> None:
    import threading

    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_long, stack.library / "Active.mkv")
        server_url = stack.start_server(settle_seconds=0.4)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 50}).raise_for_status()
        stack.start_worker("w1")
        registered = stack.register_worker("w1")
        assert stack.server is not None
        orchestrator = stack.server.app.state.orchestrator
        original_delete = orchestrator.client.delete_job
        speed = {"slow": True}

        async def slow_delete(url: str, api_key: str, attempt_id: str) -> None:
            if speed["slow"]:
                speed["slow"] = False
                await asyncio.sleep(1.5)
            await original_delete(url, api_key, attempt_id)

        orchestrator.client.delete_job = slow_delete  # type: ignore[method-assign]

        def active() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Active.mkv", {})

        def waiting() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Waiting.mkv", {})

        # The low transfer limit keeps the first file uploading. Add the second
        # one only once the first holds the worker.
        wait_until(
            lambda: active().get("state") in ("uploading", "transcoding"),
            timeout=30,
            description="first file active",
        )
        copy_file(video_4k_sdr, stack.library / "Waiting.mkv")
        wait_until(
            lambda: active().get("state") in ("uploading", "transcoding")
            and waiting().get("state") == "queued",
            timeout=30,
            description="one active and one queued",
        )
        result: dict[str, int] = {}

        def delete_worker() -> None:
            result["status"] = httpx.delete(
                f"{server_url}/api/workers/{registered['id']}", timeout=10
            ).status_code

        thread = threading.Thread(target=delete_worker)
        thread.start()
        # While detachment waits for the old worker to delete its job, the
        # scheduler must not assign the queued job to the worker being removed.
        time.sleep(0.6)
        assert waiting().get("state") in ("queued", "pending"), waiting()
        assert active().get("worker_id") in (registered["id"], None)
        thread.join(timeout=10)
        assert result.get("status") == 204
        assert httpx.get(f"{server_url}/api/workers").json() == []
        wait_until(
            lambda: waiting().get("state") in ("queued", "pending"),
            timeout=5,
            description="waiting job has no worker",
        )
        assert waiting().get("worker_id") is None
    finally:
        stack.stop_all()


def test_e2e_failed_worker_update_clears_updating_flag(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        stack.start_worker("w1")
        registered = stack.register_worker("w1")
        assert stack.server is not None
        orchestrator = stack.server.app.state.orchestrator
        wait_until(
            lambda: orchestrator.state.workers[registered["id"]].online,
            timeout=15,
            description="worker online",
        )
        response = httpx.patch(
            f"{server_url}/api/workers/{registered['id']}", json={"url": "ftp://bad"}
        )
        assert response.status_code == 422
        assert orchestrator.state.workers[registered["id"]].updating is False
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state")
            == "finished",
            timeout=60,
            description="worker still dispatchable after failed update",
        )
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()


def test_e2e_commit_failure_after_publish_move_recovers_as_finished(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    from contextlib import asynccontextmanager

    from optimizerr.db.models import Job

    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        assert stack.server is not None
        orchestrator = stack.server.app.state.orchestrator
        original_session = orchestrator.db.session
        failed = {"done": False}

        class FlakySession:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, name):
                return getattr(self._inner, name)

            async def commit(self) -> None:
                if not failed["done"]:
                    for obj in self._inner.dirty:
                        if isinstance(obj, Job) and obj.state == "finished":
                            failed["done"] = True
                            raise RuntimeError("simulated commit failure")
                await self._inner.commit()

        @asynccontextmanager
        async def flaky_sessions():
            async with original_session() as inner:
                yield FlakySession(inner)

        orchestrator.db.session = flaky_sessions  # type: ignore[method-assign]
        stack.start_worker("w1")
        stack.register_worker("w1")
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state")
            == "finished",
            timeout=60,
            description="finished after publish commit failure",
        )
        assert failed["done"] is True
        rows = _job_rows(stack)
        assert [row[3] for row in rows] == ["finished"]
        assert rows[0][4] == 0
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()


def test_e2e_output_dir_change_waits_for_running_publication(
    tmp_path: Path, video_4k_sdr: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from optimizerr.server import job_manager as job_manager_module

    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        new_output = tmp_path / "output2"
        new_output.mkdir()
        original_publish = job_manager_module.publish_no_overwrite
        waited: list[bool] = []

        def change_output_dir() -> None:
            httpx.put(
                f"{server_url}/api/output-directory", json={"path": str(new_output)}, timeout=10
            ).raise_for_status()

        def publish_during_change(*args) -> None:
            if not waited:
                change = threading.Thread(target=change_output_dir)
                change.start()
                time.sleep(0.7)
                waited.append(change.is_alive())
            original_publish(*args)

        monkeypatch.setattr(job_manager_module, "publish_no_overwrite", publish_during_change)
        stack.start_worker("w1")
        stack.register_worker("w1")

        def finished_new() -> bool:
            current = jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})
            return current.get("state") == "finished" and current.get(
                "output_path", ""
            ).startswith(str(new_output))

        wait_until(finished_new, timeout=60, description="finished in new output directory")
        assert waited == [True]
        assert [row[3] for row in _job_rows(stack)] == ["finished", "finished"]
        assert_optimized_output(new_output / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()


def test_e2e_incompatible_worker_loses_active_attempt(
    tmp_path: Path, video_4k_sdr: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from optimizerr import PROTOCOL_VERSION
    from optimizerr.worker import manager as worker_manager_module

    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        # Slow enough that the attempt is still uploading when the protocol changes.
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 100}).raise_for_status()
        worker = stack.start_worker("w1")
        registered = stack.register_worker("w1")

        def job() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        wait_until(
            lambda: job().get("state") == "uploading", timeout=30, description="uploading"
        )
        monkeypatch.setattr(worker_manager_module, "PROTOCOL_VERSION", PROTOCOL_VERSION + 1)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        wait_until(
            lambda: job().get("state") == "queued", timeout=30, description="attempt released"
        )
        result = httpx.post(f"{server_url}/api/workers/{registered['id']}/test").json()
        assert result["ok"] is False and "Incompatible" in result["message"]
        # The server must not send cleanup requests to an incompatible worker.
        status = httpx.get(
            f"{worker.url}/v1/status",
            headers={"Authorization": f"Bearer {stack.api_keys['w1']}"},
        ).json()
        assert status["job"] is not None

        monkeypatch.setattr(worker_manager_module, "PROTOCOL_VERSION", PROTOCOL_VERSION)
        wait_until(
            lambda: job().get("state") == "finished", timeout=60, description="finished"
        )
        assert _job_rows(stack)[0][4] == 0
    finally:
        stack.stop_all()


def test_e2e_redownload_marks_attempt_downloaded_again(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        assert stack.server is not None
        orchestrator = stack.server.app.state.orchestrator
        original_complete = orchestrator.jobs.complete
        downloaded: list[bool] = []

        async def lose_first_download(info, size, pending):
            if not downloaded:
                pending.unlink()
            downloaded.append(orchestrator.state.active_attempts[info.attempt_id].downloaded)
            return await original_complete(info, size, pending)

        orchestrator.jobs.complete = lose_first_download  # type: ignore[method-assign]
        stack.start_worker("w1")
        stack.register_worker("w1")
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state")
            == "finished",
            timeout=60,
            description="finished after redownload",
        )
        assert downloaded == [True, True]
    finally:
        stack.stop_all()


def test_e2e_worker_disk_full_requeues_without_consuming_retry(
    tmp_path: Path, video_4k_sdr: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    from optimizerr.worker.job import WorkerJobRuntime

    original_append = WorkerJobRuntime.append_source_chunk
    calls = {"count": 0}

    def fail_once_append(self: WorkerJobRuntime, offset: int, data: bytes) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            raise OSError(errno.ENOSPC, "No space left on device")
        original_append(self, offset, data)

    monkeypatch.setattr(WorkerJobRuntime, "append_source_chunk", fail_once_append)
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {}).get("state")
            == "finished",
            timeout=60,
            description="finished after one disk-full requeue",
        )
        rows = _job_rows(stack)
        assert [row[3] for row in rows] == ["finished"]
        assert rows[0][4] == 0
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()
