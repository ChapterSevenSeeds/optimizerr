from __future__ import annotations

import http.server
import json
import os
import sqlite3
import socketserver
import threading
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
    probe_media,
    wait_until,
)
from tests.stack import Stack


class NotificationCapture:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        capture = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                try:
                    payload = json.loads(body)
                except Exception:
                    payload = {"raw": body.decode("utf-8", errors="replace")}
                capture.requests.append({"path": self.path, "payload": payload})
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, format: str, *args: object) -> None:
                return

        class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True

        self.httpd = Server(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"json://127.0.0.1:{self.port}/hook"

    def all_text(self) -> str:
        return json.dumps(self.requests)

    def titles(self) -> list[str]:
        result: list[str] = []
        for entry in self.requests:
            payload = entry["payload"]
            if isinstance(payload, dict):
                title = payload.get("title")
                if isinstance(title, str):
                    result.append(title)
        return result

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def test_e2e_full_optimizer_capabilities(tmp_path: Path, video_4k_sdr: Path, video_4k_hdr: Path, video_1080p: Path) -> None:
    """Scan -> queue -> worker transfer -> transcode -> publish, including skips, retries and notifications."""
    stack = Stack(tmp_path)
    capture = NotificationCapture()
    try:
        # Library contents: success, HDR, non-4K skip, pre-existing output, broken file.
        regular_src = copy_file(video_4k_sdr, stack.library / "Action" / "Regular Movie.mkv")
        hdr_src = copy_file(video_4k_hdr, stack.library / "HDR" / "HDR Movie.mkv")
        copy_file(video_1080p, stack.library / "Shorts" / "Short.mp4")
        already_src = copy_file(video_4k_sdr, stack.library / "Archive" / "Already Done.mkv")
        already_out = stack.output_dir / "Movies" / "Archive" / "Already Done - 1080p.mp4"
        copy_file(video_1080p, already_out)
        ensure_newer(already_out, already_src)
        already_bytes = already_out.read_bytes()
        (stack.library / "Broken").mkdir(parents=True)
        (stack.library / "Broken" / "Broken.mp4").write_bytes(b"not a video")

        server_url = stack.start_server()

        # Configure transfer limit through the API (0 = unlimited for this scenario).
        assert httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).json() == {
            "transfer_limit_kbps": 0
        }

        # Configure an Apprise notification target through the API and test it
        # before adding the worker so every job event can be observed.
        created_notification = httpx.post(
            f"{server_url}/api/notifications",
            json={"name": "capture", "url": capture.url, "enabled": True},
        )
        assert created_notification.status_code == 201, created_notification.text
        notification = created_notification.json()
        assert "json://" in notification["url_masked"] and "127.0.0.1" not in notification["url_masked"]
        test_result = httpx.post(f"{server_url}/api/notifications/{notification['id']}/test").json()
        assert test_result["ok"] is True, test_result
        wait_until(lambda: "Optimizerr test notification" in capture.all_text(), description="test notification")

        worker = stack.start_worker("fast-worker")
        worker_contract = stack.register_worker("fast-worker")
        assert worker_contract["name"] == "fast-worker"
        assert worker_contract["api_key_set"] is True and "api_key" not in worker_contract

        # Wait until every expected outcome is visible via the HTTP stats API.
        def finished() -> bool:
            jobs = jobs_by_name(fetch_stats(server_url))
            return (
                jobs.get("Regular Movie.mkv", {}).get("state") == "finished"
                and jobs.get("HDR Movie.mkv", {}).get("state") == "finished"
                and jobs.get("Broken.mp4", {}).get("state") == "failed"
                and jobs["Broken.mp4"]["processing_tries"] == 3
                and jobs["Broken.mp4"]["next_retry_at"] is None
                and len(jobs) == 3
                and fetch_stats(server_url)["total_finished_jobs"] == 2
            )

        wait_until(finished, timeout=90, description="all jobs to reach terminal state")
        stats = fetch_stats(server_url)
        jobs = jobs_by_name(stats)
        assert "Short.mp4" not in jobs  # skipped non-4K files stay out of the dashboard list
        assert "Already Done.mkv" not in jobs  # recognized as already optimized
        assert jobs["Regular Movie.mkv"]["worker_name"] == "fast-worker"
        assert jobs["Regular Movie.mkv"]["processing_tries"] == 1
        assert stats["workers"][0]["online"] is True

        regular_out = stack.output_dir / "Movies" / "Action" / "Regular Movie - 1080p.mp4"
        hdr_out = stack.output_dir / "Movies" / "HDR" / "HDR Movie - 1080p.mp4"
        assert_optimized_output(regular_out)
        assert_optimized_output(hdr_out, hdr=True)
        assert not (stack.output_dir / "Movies" / "Shorts" / "Short - 1080p.mp4").exists()
        assert already_out.read_bytes() == already_bytes
        assert not list(stack.output_dir.rglob("*.pending"))

        # Notifications fired for start/finish/failure.
        wait_until(
            lambda: "Optimization finished" in capture.all_text()
            and "Optimization failed" in capture.all_text(),
            timeout=15,
            description="job notifications",
        )
        text = capture.all_text()
        assert "Optimization started" in text
        assert "Started optimizing" in text

        # Worker test endpoint works and config updates round-trip.
        worker_id = stats["workers"][0]["id"]
        test_worker = httpx.post(f"{server_url}/api/workers/{worker_id}/test").json()
        assert test_worker["ok"] is True and test_worker["version"]
        updated = httpx.patch(
            f"{server_url}/api/workers/{worker_id}",
            json={"name": "renamed-worker", "enabled": True},
        ).json()
        assert updated["name"] == "renamed-worker"
        assert httpx.get(f"{server_url}/api/settings").json()["transfer_limit_kbps"] == 0

        # A second scan with unchanged files does not re-queue anything.
        time.sleep(1.0)
        assert len(fetch_stats(server_url)["jobs"]) == 3
        assert jobs_by_name(fetch_stats(server_url))["Regular Movie.mkv"]["state"] == "finished"
        assert fetch_stats(server_url)["total_finished_jobs"] == 2

        # Delete the notification target and make sure it is gone.
        assert httpx.delete(f"{server_url}/api/notifications/{notification['id']}").status_code == 204
        assert httpx.get(f"{server_url}/api/notifications").json() == []
    finally:
        stack.stop_all()
        capture.stop()

def _jobs_dump(stack: Stack, name: str | None = None) -> list[tuple[str, int, int, str]]:
    """(display name, job id, file revision, state) for job rows, oldest first."""
    connection = sqlite3.connect(stack.data_dir / "optimizerr.db")
    try:
        rows = connection.execute(
            "SELECT m.relative_path, j.id, j.file_revision, j.state "
            "FROM jobs j JOIN media_files m ON m.id = j.file_id ORDER BY j.id"
        ).fetchall()
        result = [(str(row[0]), int(row[1]), int(row[2]), str(row[3])) for row in rows]
        return [row for row in result if name is None or row[0] == name]
    finally:
        connection.close()


def _release_port() -> int:
    import socket

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def test_e2e_source_change_cancels_worker_requeues_and_reprocesses(
    tmp_path: Path, video_4k_long: Path, video_4k_hdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        source = copy_file(video_4k_long, stack.library / "Movie.mkv")
        server_url = stack.start_server(settle_seconds=0.8)
        stack.start_worker("w1")
        stack.register_worker("w1")
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()

        def job_state() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        wait_until(lambda: job_state().get("state") == "transcoding", timeout=30, description="transcoding start")
        first_job = _jobs_dump(stack)
        assert len(first_job) == 1 and first_job[0][3] == "transcoding"
        _name, original_job_id, original_revision, _ = first_job[0]

        # Replace the source while the worker is transcoding it.
        copy_file(video_4k_hdr, source)
        wait_until(
            lambda: job_state().get("state") in ("pending", "queued"),
            timeout=15,
            description="job requeued after change",
        )
        requeued_id = job_state()["id"]
        assert job_state()["processing_tries"] == 0
        # Must remain in the settle window briefly rather than be re-dispatched instantly.
        time.sleep(0.25)
        assert job_state()["state"] in ("pending", "queued")
        assert job_state()["id"] == requeued_id

        wait_until(lambda: job_state().get("state") == "finished", timeout=60, description="reprocessed job finished")
        history = _jobs_dump(stack)
        assert len(history) == 2
        # The old job keeps its original revision and snapshot; it is only cancelled.
        assert history[0][1:] == (original_job_id, original_revision, "cancelled")
        assert history[1][2] == original_revision + 1 and history[1][3] == "finished"
        assert job_state()["processing_tries"] == 1
        assert job_state()["id"] != original_job_id  # the replacement is a new job row

        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        assert_optimized_output(output, hdr=True)  # proves the replacement HDR source was used
        work_jobs = stack.worker_work_dir / "w1" / "jobs"
        wait_until(lambda: not any(work_jobs.iterdir()), timeout=10, description="worker cleanup")
    finally:
        stack.stop_all()


def test_e2e_worker_offline_failover_requeues_and_cleans_stale_work(
    tmp_path: Path, video_4k_long: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_long, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        # Throttle the upload so the job stays active long enough to simulate the
        # worker becoming unreachable in the middle of sending source data.
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 512}).raise_for_status()
        w1_port = _release_port()
        stack.start_worker("w1", port=w1_port)
        stack.start_worker("w2")
        stack.register_worker("w1")
        stack.register_worker("w2")
        w1_url = stack.workers["w1"].url

        def movie() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        wait_until(
            lambda: movie().get("state") == "uploading" and movie().get("worker_name") == "w1",
            timeout=30,
            description="w1 receiving upload",
        )
        # Make w1 unreachable from the server while it is receiving source data.
        # The server must stop polling it, mark it offline, and move the job to w2
        # after the grace period.
        w1_contract = next(worker for worker in fetch_stats(server_url)["workers"] if worker["name"] == "w1")
        unreachable_port = _release_port()
        httpx.patch(
            f"{server_url}/api/workers/{w1_contract['id']}",
            json={"url": f"http://127.0.0.1:{unreachable_port}"},
        ).raise_for_status()
        wait_until(
            lambda: movie().get("state") == "finished" and movie().get("worker_name") == "w2",
            timeout=60,
            description="w2 finishes reassigned job",
        )
        assert movie()["processing_tries"] == 1
        # A transport/offline release does not consume the retry budget, so the
        # job keeps its single row and revision.
        history = _jobs_dump(stack)
        assert len(history) == 1 and history[0][3] == "finished"
        stats = fetch_stats(server_url)
        w1_contract = next(worker for worker in stats["workers"] if worker["name"] == "w1")
        assert w1_contract["online"] is False
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")

        # Restore w1's real URL. Its stale job must be deleted by the server.
        httpx.patch(
            f"{server_url}/api/workers/{w1_contract['id']}",
            json={"url": w1_url},
        ).raise_for_status()
        wait_until(
            lambda: next(
                worker for worker in fetch_stats(server_url)["workers"] if worker["name"] == "w1"
            )["online"],
            timeout=15,
            description="w1 back online",
        )
        work_jobs = stack.worker_work_dir / "w1" / "jobs"
        wait_until(lambda: not any(work_jobs.iterdir()), timeout=15, description="stale job cleanup on w1")
        worker_status = httpx.get(
            f"http://127.0.0.1:{w1_port}/v1/status",
            headers={"Authorization": f"Bearer {stack.api_keys['w1']}"},
        ).json()
        assert worker_status["job"] is None

        # Disable w2 and confirm w1 can accept and finish fresh work.
        w2 = next(worker for worker in fetch_stats(server_url)["workers"] if worker["name"] == "w2")
        httpx.patch(f"{server_url}/api/workers/{w2['id']}", json={"enabled": False}).raise_for_status()
        copy_file(video_4k_sdr, stack.library / "Second.mkv")
        wait_until(
            lambda: jobs_by_name(fetch_stats(server_url)).get("Second.mkv", {}).get("state") == "finished",
            timeout=60,
            description="second job on w1",
        )
        assert jobs_by_name(fetch_stats(server_url))["Second.mkv"]["worker_name"] == "w1"
        assert_optimized_output(stack.output_dir / "Movies" / "Second - 1080p.mp4")
    finally:
        stack.stop_all()


def test_e2e_worker_restart_resumes_persisted_transcode(
    tmp_path: Path, video_4k_long: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_long, stack.library / "Movie.mkv")
        server_url = stack.start_server(
            worker_offline_threshold_seconds=3.0, worker_offline_grace_seconds=3.0
        )
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        worker_port = _release_port()
        stack.start_worker("w1", port=worker_port)
        stack.register_worker("w1")

        def movie() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        wait_until(lambda: movie().get("state") == "transcoding", timeout=30, description="transcoding")
        stack.stop_worker("w1")
        time.sleep(0.3)
        # Same work directory and URL: the worker reloads its manifest and restarts ffmpeg.
        stack.start_worker("w1", port=worker_port, work_dir=stack.worker_work_dir / "w1")
        wait_until(lambda: movie().get("state") == "finished", timeout=60, description="finished after worker restart")
        assert movie()["worker_name"] == "w1"
        assert movie()["processing_tries"] == 1
        assert [state for *_, state in _jobs_dump(stack)] == ["finished"]
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()


def test_e2e_server_restart_recovers_active_attempt_and_publishes_completed_result(
    tmp_path: Path, video_4k_long: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Transcode at real-time speed so the worker cannot finish during the
    # server's shutdown window; it must still be working while the server is down.
    from optimizerr.worker import transcoder as transcoder_module

    original_command = transcoder_module.build_ffmpeg_command

    def realtime_command(*args, **kwargs):
        command = original_command(*args, **kwargs)
        index = command.index("-i")
        return [*command[:index], "-re", *command[index:]]

    monkeypatch.setattr(transcoder_module, "build_ffmpeg_command", realtime_command)
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_long, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        worker_port = _release_port()
        stack.start_worker("w1", port=worker_port)
        stack.register_worker("w1")

        def movie() -> dict:
            assert stack.server is not None
            return jobs_by_name(fetch_stats(stack.server.url)).get("Movie.mkv", {})

        wait_until(lambda: movie().get("state") == "transcoding", timeout=30, description="transcoding")
        stack.stop_server()

        # The worker keeps working while the server is down and finishes its transcode.
        def worker_completed() -> bool:
            response = httpx.get(
                f"http://127.0.0.1:{worker_port}/v1/status",
                headers={"Authorization": f"Bearer {stack.api_keys['w1']}"},
            )
            response.raise_for_status()
            job = response.json().get("job")
            return job is not None and job["state"] == "transcoded"

        wait_until(worker_completed, timeout=60, description="worker completes transcode while server is down")

        # Restart on the same database/output directory. The new server must resume the
        # attempt, download the completed result, and publish it without re-uploading.
        stack.start_server()
        assert stack.server is not None
        wait_until(lambda: movie().get("state") == "finished", timeout=60, description="recovered job finished")
        assert movie()["processing_tries"] == 1
        # Recovered in place: one job row, no re-upload, no cancelled attempt.
        assert [state for *_, state in _jobs_dump(stack)] == ["finished"]
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()


def test_e2e_global_transfer_limit_is_enforced(tmp_path: Path, video_4k_long: Path) -> None:
    stack = Stack(tmp_path)
    try:
        source = copy_file(video_4k_long, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        limit_kbps = 1024
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": limit_kbps}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")

        def movie() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        wait_until(lambda: movie().get("state") == "uploading", timeout=30, interval=0.02, description="uploading")
        upload_started = time.monotonic()
        assert fetch_stats(server_url)["transfer_limit_kbps"] == limit_kbps
        wait_until(
            lambda: movie().get("state") in ("transcoding", "finished"),
            timeout=60,
            interval=0.02,
            description="upload complete",
        )
        upload_elapsed = time.monotonic() - upload_started
        expected_min = source.stat().st_size / (limit_kbps * 1024)
        # The upload starts slightly before it is first observed; allow a modest margin.
        assert upload_elapsed >= expected_min * 0.8, (upload_elapsed, expected_min)
        wait_until(lambda: movie().get("state") == "finished", timeout=90, description="finished")
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()



def test_e2e_source_change_during_upload_cancels_worker_and_requeues(
    tmp_path: Path, video_4k_long: Path, video_4k_hdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        source = copy_file(video_4k_long, stack.library / "Movie.mkv")
        server_url = stack.start_server(settle_seconds=0.5)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 512}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")

        def movie() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        wait_until(lambda: movie().get("state") == "uploading", timeout=30, description="uploading")
        time.sleep(0.4)  # let the server send part of the source
        copy_file(video_4k_hdr, source)
        wait_until(
            lambda: movie().get("state") in ("pending", "queued"),
            timeout=15,
            description="requeued during upload",
        )
        assert movie()["processing_tries"] == 0
        wait_until(lambda: movie().get("state") == "finished", timeout=90, description="finished after upload cancel")
        assert [state for *_, state in _jobs_dump(stack)] == ["cancelled", "finished"]
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4", hdr=True)
        work_jobs = stack.worker_work_dir / "w1" / "jobs"
        wait_until(lambda: not any(work_jobs.iterdir()), timeout=10, description="partial worker job removed")
    finally:
        stack.stop_all()


def test_e2e_source_deleted_cancels_worker_and_drops_job(
    tmp_path: Path, video_4k_long: Path, video_1080p: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        source = copy_file(video_4k_long, stack.library / "Movie.mkv")
        # A second video keeps the library non-empty so the mount guard allows
        # the missing source to be treated as a real deletion.
        copy_file(video_1080p, stack.library / "Keep.mp4")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")

        def movie() -> dict | None:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv")

        wait_until(lambda: (movie() or {}).get("state") == "transcoding", timeout=30, description="transcoding")
        source.unlink()
        wait_until(lambda: movie() is None, timeout=15, description="job dropped after source deletion")
        # The row is kept as history; only deleted-file logic touches it.
        assert [state for *_, state in _jobs_dump(stack, "Movie.mkv")] == ["cancelled"]
        work_jobs = stack.worker_work_dir / "w1" / "jobs"
        wait_until(lambda: not any(work_jobs.iterdir()), timeout=10, description="worker job cancelled")
        assert not (stack.output_dir / "Movies" / "Movie - 1080p.mp4").exists()
        # Recreating the source later makes it a new job again.
        copy_file(video_4k_long, source)
        wait_until(lambda: (movie() or {}).get("state") == "finished", timeout=60, description="recreated source processed")
        history = _jobs_dump(stack, "Movie.mkv")
        # Reappearing file bumps the revision; the finished job can replace the
        # output it owns even though the old file was still on disk.
        assert [state for *_, state in history] == ["cancelled", "finished"]
        assert history[1][2] > history[0][2]
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()



def test_e2e_manual_retry_of_failed_job_after_source_is_fixed(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        broken = stack.library / "Movie.mkv"
        broken.write_bytes(b"not a video")
        server_url = stack.start_server(scan_interval_seconds=2)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")

        def movie() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        wait_until(
            lambda: movie().get("state") == "failed"
            and movie().get("processing_tries") == 3
            and movie().get("next_retry_at") is None,
            timeout=30,
            description="broken file exhausts retries",
        )
        job_id = movie()["id"]
        copy_file(video_4k_sdr, broken)
        response = httpx.post(f"{server_url}/api/jobs/{job_id}/retry")
        assert response.status_code == 200, response.text
        wait_until(lambda: movie().get("state") == "finished", timeout=60, description="fixed file finished")
        assert movie()["processing_tries"] == 1
        # If the scanner notices the fixed file while the retried job is still
        # pending it is updated in place (["finished"]); if the retry is already
        # active under the old revision it is cancelled and replaced.
        states = [state for *_, state in _jobs_dump(stack, "Movie.mkv")]
        assert states in (["finished"], ["cancelled", "finished"]), states
        assert movie()["worker_name"] == "w1"
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
        # Retrying a non-failed job is rejected.
        assert httpx.post(f"{server_url}/api/jobs/{job_id}/retry").status_code == 409
    finally:
        stack.stop_all()




def test_e2e_same_stem_siblings_skip_collision_with_error(
    tmp_path: Path, video_4k_sdr: Path, caplog: pytest.LogCaptureFixture
) -> None:
    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        copy_file(video_4k_sdr, stack.library / "Movie.mp4")
        server_url = stack.start_server()
        stack.start_worker("w1")
        stack.register_worker("w1")

        def one_finished() -> bool:
            states = sorted(job["state"] for job in fetch_stats(server_url)["jobs"])
            return states == ["blocked", "finished"]

        with caplog.at_level("ERROR"):
            wait_until(one_finished, timeout=60, description="one sibling job finished")
            wait_until(
                lambda: "output path is already assigned to another source" in caplog.text,
                timeout=10,
                description="collision error logged",
            )
        stats = fetch_stats(server_url)
        states = sorted(job["state"] for job in stats["jobs"])
        assert states == ["blocked", "finished"]
        blocked = next(job for job in stats["jobs"] if job["state"] == "blocked")
        assert "already assigned to another source" in blocked["error_string"]
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        assert_optimized_output(output)
        assert not (stack.output_dir / "Movies" / "Movie.mkv - 1080p.mp4").exists()
        assert not (stack.output_dir / "Movies" / "Movie.mp4 - 1080p.mp4").exists()
    finally:
        stack.stop_all()


def test_e2e_existing_file_at_output_path_is_logged_and_skipped(
    tmp_path: Path, video_4k_sdr: Path, caplog: pytest.LogCaptureFixture
) -> None:
    stack = Stack(tmp_path)
    try:
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        output.parent.mkdir(parents=True)
        output.write_bytes(b"pre-existing output")
        source = copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        ensure_newer(source, output)  # existing placement is older than the source

        server_url = stack.start_server()
        stack.start_worker("w1")
        stack.register_worker("w1")
        with caplog.at_level("ERROR"):
            wait_until(
                lambda: "good output path already exists" in caplog.text,
                timeout=15,
                description="existing output path error logged",
            )
        # Give the scheduler a moment to prove no job is dispatched.
        time.sleep(1.0)
        jobs = fetch_stats(server_url)["jobs"]
        assert len(jobs) == 1 and jobs[0]["state"] == "blocked"
        assert "good output path already exists" in jobs[0]["error_string"]
        assert jobs[0]["processing_tries"] == 0
        assert output.read_bytes() == b"pre-existing output"
        assert not list(stack.output_dir.rglob("*.pending"))
        # The error is logged once, not on every recheck.
        assert caplog.text.count("good output path already exists") == 1
    finally:
        stack.stop_all()


def test_e2e_lost_final_chunk_reply_does_not_fail_job(
    tmp_path: Path, video_4k_sdr: Path
) -> None:
    from optimizerr.server.worker_client import WorkerConnectionError

    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")

        # Drop the reply to the chunk that completes the source upload, as if
        # the connection broke after the worker accepted it.
        assert stack.server is not None
        orchestrator = stack.server.app.state.orchestrator
        client = orchestrator.client
        original = client.upload_chunk
        dropped = {"count": 0}

        async def flaky_upload(*args, **kwargs):
            response = await original(*args, **kwargs)
            if (
                dropped["count"] == 0
                and response.state in ("transcoding", "transcoded")
            ):
                dropped["count"] += 1
                raise WorkerConnectionError("simulated lost reply")
            return response

        client.upload_chunk = flaky_upload

        def movie() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        wait_until(lambda: movie().get("state") == "finished", timeout=60, description="finished after lost reply")
        assert dropped["count"] == 1
        assert movie()["processing_tries"] == 1
        assert [state for *_, state in _jobs_dump(stack)] == ["finished"]
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()


def test_e2e_unavailable_library_does_not_cancel_jobs(tmp_path: Path, video_4k_sdr: Path) -> None:
    stack = Stack(tmp_path)
    try:
        for index in range(3):
            copy_file(video_4k_sdr, stack.library / f"Movie {index}.mkv")
        # No worker yet: the jobs stay pending so a wrongly detected deletion is visible.
        server_url = stack.start_server()

        def queued_count() -> int:
            return sum(1 for job in fetch_stats(server_url)["jobs"] if job["state"] in ("pending", "queued"))

        wait_until(lambda: queued_count() == 3, timeout=30, description="three files queued")
        # Simulate an unmounted share: the library root disappears entirely.
        stack.library.rename(tmp_path / "unmounted")
        time.sleep(3.5)  # several scan intervals
        assert queued_count() == 3
        # Coming back with the same files changes nothing either.
        (tmp_path / "unmounted").rename(stack.library)
        time.sleep(2.5)
        assert queued_count() == 3
        # Once a worker appears, the untouched files are processed normally.
        stack.start_worker("w1")
        stack.register_worker("w1")
        wait_until(
            lambda: sorted(job["state"] for job in fetch_stats(server_url)["jobs"]) == ["finished"] * 3,
            timeout=60,
            description="files processed once library is back",
        )
        # Probes that failed while the share was gone did not consume the retry budget.
        assert [job["processing_tries"] for job in fetch_stats(server_url)["jobs"]] == [1, 1, 1]
    finally:
        stack.stop_all()


def test_e2e_change_keeps_old_output_until_replacement_is_published(
    tmp_path: Path, video_4k_sdr: Path, video_4k_hdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        source = copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        # Keep a second file so later deletions/renames are irrelevant to the mount guard.
        copy_file(video_4k_sdr, stack.library / "Other.mkv")
        server_url = stack.start_server(settle_seconds=1.5)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")

        def movie() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        wait_until(lambda: movie().get("state") == "finished", timeout=60, description="first version finished")
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        first_info = assert_optimized_output(output, hdr=False)

        # Replace the source with HDR content while the old output exists.
        copy_file(video_4k_hdr, source)
        wait_until(lambda: movie().get("state") == "pending", timeout=15, description="replacement pending")
        # During the settle window and the new attempt the old 1080p file stays playable.
        assert output.is_file()
        probe_media(output)
        assert first_info["streams"]
        assert movie()["id"] != 1
        wait_until(lambda: movie().get("state") == "finished", timeout=60, description="replacement finished")
        assert_optimized_output(output, hdr=True)
        assert not list(stack.output_dir.rglob("*.pending"))
    finally:
        stack.stop_all()


def test_e2e_foreign_file_appearing_before_publish_blocks_job(
    tmp_path: Path, video_4k_sdr: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import asyncio

    stack = Stack(tmp_path)
    try:
        copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")
        assert stack.server is not None
        orchestrator = stack.server.app.state.orchestrator
        result_transfer = orchestrator.jobs.runner.result_transfer
        original_download = result_transfer.download
        planted = False
        output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"

        async def slow_download(info, size, **kwargs):
            nonlocal planted
            path = await original_download(info, size, **kwargs)
            if not planted:
                planted = True
                # Someone else writes to the target while the result is pending.
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(b"foreign file")
            return path

        result_transfer.download = slow_download

        def movie() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        with caplog.at_level("ERROR"):
            wait_until(lambda: movie().get("state") == "blocked", timeout=60, description="blocked at publish")
            wait_until(
                lambda: "good output path already exists" in caplog.text,
                timeout=10,
                description="publish conflict logged",
            )
        assert output.read_bytes() == b"foreign file"
        assert "good output path already exists" in movie()["error_string"]
        assert movie()["processing_tries"] == 0  # blocked publishing does not consume a try
        assert [state for *_, state in _jobs_dump(stack)] == ["blocked"]
        assert not list(stack.output_dir.rglob("*.pending"))

        # Removing the foreign file lets the blocked job finish without a new row.
        output.unlink()
        wait_until(lambda: movie().get("state") == "finished", timeout=60, description="unblocked job finished")
        assert [state for *_, state in _jobs_dump(stack)] == ["finished"]
        assert_optimized_output(output)
        assert asyncio is not None
    finally:
        stack.stop_all()


def test_e2e_restart_between_file_change_and_handling_is_not_lost(
    tmp_path: Path, video_4k_sdr: Path, video_4k_hdr: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        source = copy_file(video_4k_sdr, stack.library / "Movie.mkv")
        server_url = stack.start_server(worker_offline_grace_seconds=0.3)
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")

        def movie() -> dict:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv", {})

        wait_until(lambda: movie().get("state") == "finished", timeout=60, description="first version finished")
        stack.stop_server()

        # Simulate a crash after the scanner recorded a change but before the job
        # manager handled it: the file on disk and the row agree (new mtime), the
        # revision is newer than handled_revision.
        stat = source.stat()
        existing_output = stack.output_dir / "Movies" / "Movie - 1080p.mp4"
        # Newer than the existing output so the replacement is not mistaken for done.
        new_mtime_ns = max(stat.st_mtime_ns, existing_output.stat().st_mtime_ns) + 5_000_000
        os.utime(source, ns=(stat.st_atime_ns, new_mtime_ns))
        connection = sqlite3.connect(stack.data_dir / "optimizerr.db")
        try:
            connection.execute(
                "UPDATE media_files SET revision = revision + 1, "
                "handled_revision = revision - 1, mtime_ns = ?",
                (new_mtime_ns,),
            )
            connection.commit()
        finally:
            connection.close()

        restarted_url = stack.start_server(worker_offline_grace_seconds=0.3)

        # The manager picks up the unhandled revision on startup and makes a new job.
        def replacement_created() -> bool:
            stats = fetch_stats(restarted_url)
            jobs = jobs_by_name(stats)
            return "Movie.mkv" in jobs and jobs["Movie.mkv"]["id"] != 1

        wait_until(
            replacement_created,
            timeout=30,
            description="unhandled revision reconciled after restart",
        )
        # The on-disk file no longer matches the recorded size, so the job settles
        # on the real stat and then finishes with a clean output.
        wait_until(
            lambda: jobs_by_name(fetch_stats(restarted_url)).get("Movie.mkv", {}).get("state") == "finished",
            timeout=60,
            description="reprocessed after restart",
        )
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()


def test_e2e_legacy_optimized_outputs_are_recognized_automatically(
    tmp_path: Path, video_4k_sdr: Path, video_1080p: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        # v1 wrote the clean name normally and "<name> - 1080p.mp4" when a
        # same-stem sibling existed; older development builds always wrote the
        # extension-bearing name. All of them must be recognized on first scan.
        pair_mkv = copy_file(video_4k_sdr, stack.library / "Pair.mkv")
        pair_mp4 = copy_file(video_4k_sdr, stack.library / "Pair.mp4")
        lone = copy_file(video_4k_sdr, stack.library / "Lone.mkv")
        clean = copy_file(video_4k_sdr, stack.library / "Clean.mkv")
        out = stack.output_dir / "Movies"
        pair_mkv_out = copy_file(video_1080p, out / "Pair.mkv - 1080p.mp4")
        pair_mp4_out = copy_file(video_1080p, out / "Pair.mp4 - 1080p.mp4")
        lone_out = copy_file(video_1080p, out / "Lone.mkv - 1080p.mp4")
        clean_out = copy_file(video_1080p, out / "Clean - 1080p.mp4")
        for source, output in (
            (pair_mkv, pair_mkv_out),
            (pair_mp4, pair_mp4_out),
            (lone, lone_out),
            (clean, clean_out),
        ):
            ensure_newer(output, source)
        originals = [pair_mkv_out, pair_mp4_out, lone_out, clean_out]
        bytes_before = {path: path.read_bytes() for path in originals}

        server_url = stack.start_server()
        stack.start_worker("w1")
        stack.register_worker("w1")
        # Enough time for several scans: nothing is queued, dispatched or rewritten.
        time.sleep(3.0)
        stats = fetch_stats(server_url)
        assert stats["jobs"] == []
        assert stats["total_finished_jobs"] == 0
        assert not list(stack.output_dir.rglob("*.pending"))
        for path, data in bytes_before.items():
            assert path.read_bytes() == data
        rows = _jobs_dump(stack)
        assert sorted(row[3] for row in rows) == ["skipped"] * 4

        # When an adopted source changes, the new job writes the clean canonical
        # name and removes the old extension-bearing output it owned.
        copy_file(video_4k_sdr, lone)
        assert lone.stat().st_mtime_ns != clean_out.stat().st_mtime_ns

        def lone_finished() -> bool:
            return jobs_by_name(fetch_stats(server_url)).get("Lone.mkv", {}).get("state") == "finished"

        wait_until(lone_finished, timeout=60, description="changed source replaced its adopted output")
        canonical = out / "Lone - 1080p.mp4"
        assert_optimized_output(canonical)
        assert not lone_out.exists()
        # Untouched adopted outputs are still in place.
        assert pair_mkv_out.read_bytes() == bytes_before[pair_mkv_out]
        assert clean_out.read_bytes() == bytes_before[clean_out]
    finally:
        stack.stop_all()
