from __future__ import annotations

import http.server
import json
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
            )

        wait_until(finished, timeout=90, description="all jobs to reach terminal state")
        stats = fetch_stats(server_url)
        jobs = jobs_by_name(stats)
        assert "Short.mp4" not in jobs
        assert "Already Done.mkv" not in jobs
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

        # Delete the notification target and make sure it is gone.
        assert httpx.delete(f"{server_url}/api/notifications/{notification['id']}").status_code == 204
        assert httpx.get(f"{server_url}/api/notifications").json() == []
    finally:
        stack.stop_all()
        capture.stop()

def _attempt_states(stack: Stack) -> list[tuple[str, str]]:
    connection = sqlite3.connect(stack.data_dir / "optimizerr.db")
    try:
        rows = connection.execute(
            "SELECT id, state FROM attempts ORDER BY started_at_epoch"
        ).fetchall()
        return [(str(row[0]), str(row[1])) for row in rows]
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
        first_attempt_ids = [attempt_id for attempt_id, state in _attempt_states(stack) if state == "transcoding"]
        assert len(first_attempt_ids) == 1

        # Replace the source while the worker is transcoding it.
        copy_file(video_4k_hdr, source)
        wait_until(lambda: job_state().get("state") == "queued", timeout=15, description="job requeued after change")
        assert job_state()["processing_tries"] == 0
        # Must remain in the settle window briefly rather than be re-dispatched instantly.
        time.sleep(0.25)
        assert job_state()["state"] == "queued"

        wait_until(lambda: job_state().get("state") == "finished", timeout=60, description="reprocessed job finished")
        attempts = _attempt_states(stack)
        assert len(attempts) == 2
        assert attempts[0][0] == first_attempt_ids[0]
        assert attempts[0][1] == "cancelled"
        assert attempts[1][1] == "finished"
        assert job_state()["processing_tries"] == 1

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
        states = [state for _, state in _attempt_states(stack)]
        assert states == ["superseded", "finished"]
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
        assert [state for _, state in _attempt_states(stack)] == ["finished"]
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4")
    finally:
        stack.stop_all()


def test_e2e_server_restart_recovers_active_attempt_and_publishes_completed_result(
    tmp_path: Path, video_4k_long: Path
) -> None:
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
        first_attempt_id = _attempt_states(stack)[0][0]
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
        final_attempts = _attempt_states(stack)
        assert final_attempts == [(first_attempt_id, "finished")]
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
        wait_until(lambda: movie().get("state") == "queued", timeout=15, description="requeued during upload")
        assert movie()["processing_tries"] == 0
        wait_until(lambda: movie().get("state") == "finished", timeout=90, description="finished after upload cancel")
        states = [state for _, state in _attempt_states(stack)]
        assert states == ["cancelled", "finished"]
        assert_optimized_output(stack.output_dir / "Movies" / "Movie - 1080p.mp4", hdr=True)
        work_jobs = stack.worker_work_dir / "w1" / "jobs"
        wait_until(lambda: not any(work_jobs.iterdir()), timeout=10, description="partial worker job removed")
    finally:
        stack.stop_all()


def test_e2e_source_deleted_cancels_worker_and_drops_job(
    tmp_path: Path, video_4k_long: Path
) -> None:
    stack = Stack(tmp_path)
    try:
        source = copy_file(video_4k_long, stack.library / "Movie.mkv")
        server_url = stack.start_server()
        httpx.put(f"{server_url}/api/settings", json={"transfer_limit_kbps": 0}).raise_for_status()
        stack.start_worker("w1")
        stack.register_worker("w1")

        def movie() -> dict | None:
            return jobs_by_name(fetch_stats(server_url)).get("Movie.mkv")

        wait_until(lambda: (movie() or {}).get("state") == "transcoding", timeout=30, description="transcoding")
        source.unlink()
        wait_until(lambda: movie() is None, timeout=15, description="job dropped after source deletion")
        assert _attempt_states(stack) == []
        work_jobs = stack.worker_work_dir / "w1" / "jobs"
        wait_until(lambda: not any(work_jobs.iterdir()), timeout=10, description="worker job cancelled")
        assert not (stack.output_dir / "Movies" / "Movie - 1080p.mp4").exists()
        # Recreating the source later makes it a new job again.
        copy_file(video_4k_long, source)
        wait_until(lambda: (movie() or {}).get("state") == "finished", timeout=60, description="recreated source processed")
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
        assert [state for _, state in _attempt_states(stack)] == ["finished"]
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
            jobs = fetch_stats(server_url)["jobs"]
            return len(jobs) == 1 and jobs[0]["state"] == "finished"

        with caplog.at_level("ERROR"):
            wait_until(one_finished, timeout=60, description="one sibling job finished")
            wait_until(
                lambda: "output path is already assigned to another source" in caplog.text,
                timeout=10,
                description="collision error logged",
            )
        stats = fetch_stats(server_url)
        assert len(stats["jobs"]) == 1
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
        assert fetch_stats(server_url)["jobs"] == []
        assert output.read_bytes() == b"pre-existing output"
        assert not list(stack.output_dir.rglob("*.pending"))
    finally:
        stack.stop_all()
