"""The whole application with real ffmpeg: a server, workers and media on disk."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from websockets.sync.client import connect

from optimizerr.media import probe
from optimizerr.server import worker_connection, worker_pool
from optimizerr.server.api import media_files
from optimizerr.server.notifications import NotificationService
from tests.harness import (
    API_KEY,
    Stack,
    assert_optimized,
    generate_video,
    read_streams,
    wait_until,
)


def test_optimizes_4k_and_leaves_the_rest_alone(
    stack: Stack,
    video_4k: Path,
    video_4k_hdr: Path,
    video_1080p: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        NotificationService, "notify", lambda self, title, body: sent.append((title, body))
    )
    (stack.library / "Action").mkdir()
    shutil.copy(video_4k, stack.library / "Action" / "Sdr.mkv")
    shutil.copy(video_4k_hdr, stack.library / "Hdr.mkv")
    shutil.copy(video_1080p, stack.library / "Small.mp4")
    (stack.library / "notes.txt").write_text("not a video")
    stack.add_library()
    stack.add_worker()

    stack.wait_for("finished", "Sdr.mkv")
    stack.wait_for("finished", "Hdr.mkv")
    stack.wait_for("finished", "Small.mp4")

    assert_optimized(stack.output / "Movies" / "Action" / "Sdr - 1080p.mp4")
    assert_optimized(stack.output / "Movies" / "Hdr - 1080p.mp4")
    assert len(list(stack.output.rglob("*.mp4"))) == 2
    assert stack.names("errored") == []
    for name, titles in {
        "Sdr.mkv": ["Optimization started", "Optimization finished"],
        "Hdr.mkv": ["Optimization started", "Optimization finished"],
        "Small.mp4": [],
    }.items():
        assert [title for title, body in sent if name in body] == titles


def test_keeps_all_audio_of_cropped_4k_and_can_be_redone(stack: Stack, tmp_path: Path) -> None:
    one_track = generate_video(tmp_path / "one.mkv", width=3836, height=1600)
    command = ["ffmpeg", "-v", "error", "-i", one_track, "-map", "0:v", "-map", "0:a", "-map", "0:a"]
    command += ["-metadata:s:a:0", "language=rus", "-metadata:s:a:1", "language=eng"]
    command += ["-c", "copy", "-disposition:a:0", "default", "-disposition:a:1", "0"]
    subprocess.run([*command, stack.library / "Movie.mkv"], check=True)
    output = stack.output / "Movies" / "Movie - 1080p.mp4"
    started = time.time()
    stack.add_library()
    stack.add_worker()
    file = stack.wait_for("finished", "Movie.mkv")
    assert started < file["updated_at"] < time.time()

    audio = [stream for stream in read_streams(output) if stream["codec_type"] == "audio"]
    assert [track["tags"]["language"] for track in audio] == ["rus", "eng"]
    assert [track["disposition"]["default"] for track in audio] == [0, 1]

    output.unlink()
    assert stack.api.post(f"/files/{file['id']}/requeue", json={"to": "top"}).status_code == 204
    wait_until(output.exists, "the output to be created again")
    stack.wait_for("finished", "Movie.mkv")


def test_transcodes_during_the_upload_when_the_file_allows_it(
    stack: Stack, video_4k_long: Path, video_4k_long_mp4: Path
) -> None:
    stack.change_settings(transfer_limit_kbps=video_4k_long.stat().st_size // 1024 // 5)
    stack.add_library()
    stack.add_worker()
    for source, step in (
        (video_4k_long, "Uploading and transcoding"),
        (video_4k_long_mp4, "Uploading to worker"),
    ):
        shutil.copy(source, stack.library / source.name)
        stack.wait_for_step("Uploading to worker")
        wait_until(lambda: worker_job(stack)["received_bytes"] > 0.8 * source.stat().st_size, "80%")
        assert stack.current_step() == step
        stack.wait_for("finished", source.name)
        result = stack.output / "Movies" / f"{source.stem} - 1080p.mp4"
        assert_optimized(result)
        assert probe(result).duration_seconds == pytest.approx(40, abs=0.5)
        result.unlink()


def test_changed_file_is_processed_again_but_deleted_output_is_not(
    stack: Stack, video_4k: Path
) -> None:
    source = stack.library / "Movie.mkv"
    output = stack.output / "Movies" / "Movie - 1080p.mp4"
    shutil.copy(video_4k, source)
    stack.add_library()
    stack.add_worker()
    stack.wait_for("finished", "Movie.mkv")

    output.unlink()
    stack.stop_server()
    stack.start_server()
    stack.wait_for("finished", "Movie.mkv")
    assert not output.exists()

    os.utime(source, (1, 1))
    wait_until(output.exists, "the output to be created again")
    stack.wait_for("finished", "Movie.mkv")


def test_queue_can_be_searched_and_files_marked_as_finished(stack: Stack, video_4k: Path) -> None:
    for name in ("Alien.mkv", "Aliens.mkv", "100% Wolf.mkv"):
        shutil.copy(video_4k, stack.library / name)
    stack.add_library()
    wait_until(lambda: len(stack.files("queued")) == 3, "all files to be queued")

    assert sorted(stack.names("queued", "ALIEN")) == ["Alien.mkv", "Aliens.mkv"]
    assert stack.names("queued", "%") == ["100% Wolf.mkv"]

    file = stack.files("queued", "aliens")[0]
    assert stack.api.post(f"/files/{file['id']}/finish").status_code == 204
    assert stack.names("finished") == ["Aliens.mkv"]
    assert stack.api.post(f"/files/{file['id']}/finish").status_code == 409

    stack.add_worker()
    stack.wait_for("finished", "Alien.mkv")
    stack.wait_for("finished", "100% Wolf.mkv")
    assert not (stack.output / "Movies" / "Aliens - 1080p.mp4").exists()


def test_queue_can_be_reordered_and_requeued(stack: Stack) -> None:
    for name in ("A.mkv", "B.mkv", "C.mkv", "D.mkv"):
        (stack.library / name).touch()
    stack.add_library()
    wait_until(lambda: len(stack.files("queued")) == 4, "all files to be queued")
    ids = {Path(file["path"]).stem: file["id"] for file in stack.files("queued")}

    def post(name: str, action: str, to: str | None = None) -> int:
        body = {"to": to} if to else None
        return stack.api.post(f"/files/{ids[name]}/{action}", json=body).status_code

    def queue() -> str:
        return "".join(Path(name).stem for name in stack.names("queued"))

    for name in "ABCD":  # The scan finds them in any order.
        assert post(name, "move", "bottom") == 204
    assert queue() == "ABCD"

    for name, to, expected in (
        ("B", "up", "BACD"),
        ("B", "up", "BACD"),
        ("B", "down", "ABCD"),
        ("D", "down", "ABCD"),
        ("D", "top", "DABC"),
        ("D", "bottom", "ABCD"),
    ):
        assert post(name, "move", to) == 204
        assert queue() == expected

    assert post("B", "requeue", "top") == 409
    assert post("B", "finish") == 204
    assert post("B", "move", "up") == 409
    assert post("C", "move", "up") == 204
    assert queue() == "CAD"
    assert post("B", "requeue", "top") == 204
    assert queue() == "BCAD"
    assert post("B", "finish") == 204
    assert post("B", "requeue", "bottom") == 204
    assert queue() == "CADB"


def test_requeued_file_does_not_have_to_settle(stack: Stack, video_4k: Path) -> None:
    stack.change_settings(settle_seconds=60)
    shutil.copy(video_4k, stack.library / "Ready.mkv")
    shutil.copy(video_4k, stack.library / "Waiting.mkv")
    stack.add_library()
    ready = stack.wait_for("queued", "Ready.mkv")
    assert stack.api.post(f"/files/{ready['id']}/finish").status_code == 204
    assert stack.api.post(f"/files/{ready['id']}/requeue", json={"to": "top"}).status_code == 204
    stack.add_worker()
    stack.wait_for("finished", "Ready.mkv")
    assert stack.names("queued") == ["Waiting.mkv"]


def test_processing_time_is_only_kept_for_processed_files(stack: Stack, video_4k: Path) -> None:
    shutil.copy(video_4k, stack.library / "Good.mkv")
    (stack.library / "Bad.mkv").write_bytes(b"not a video")
    stack.add_library()
    worker = stack.add_worker()
    good = stack.wait_for("finished", "Good.mkv")
    assert 0 < good["processing_seconds"] < 60
    assert 0 < stack.wait_for("errored", "Bad.mkv")["processing_seconds"] < 60

    assert stack.api.post(f"/workers/{worker['id']}/pause").status_code == 204
    assert stack.api.post(f"/files/{good['id']}/requeue", json={"to": "top"}).status_code == 204
    assert stack.files("queued")[0]["processing_seconds"] is None
    assert stack.api.post(f"/files/{good['id']}/finish").status_code == 204
    assert stack.files("finished")[0]["processing_seconds"] is None


def test_worker_reports_its_load(stack: Stack) -> None:
    stack.add_worker()
    stats = wait_until(lambda: stack.api.get("/workers").json()[0]["stats"], "the stats")
    for device in filter(None, (stats["cpu"], stats["gpu"])):
        assert 0 <= device["percent"] <= 100
        assert device["temperature"] is None or 0 < device["temperature"] < 120
        assert 0 < device["memory_used_bytes"] <= device["memory_total_bytes"]


def test_files_are_split_into_pages(
    stack: Stack, video_4k: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(media_files, "PAGE_SIZE", 2)
    for name in ("A.mkv", "B.mkv", "C.mkv"):
        shutil.copy(video_4k, stack.library / name)
    stack.add_library()

    def page(number: int) -> dict[str, Any]:
        return stack.api.get("/files", params={"status": "queued", "page": number}).json()

    wait_until(lambda: page(1)["total"] == 3, "all files to be queued")
    assert page(1)["pages"] == 2
    assert page(1)["files"][0]["size_bytes"] == video_4k.stat().st_size
    assert [len(page(number)["files"]) for number in (1, 2, 3)] == [2, 1, 0]
    names = [Path(file["path"]).name for file in page(1)["files"] + page(2)["files"]]
    assert sorted(names) == ["A.mkv", "B.mkv", "C.mkv"]


def test_failure_is_errored_immediately_and_can_be_retried(stack: Stack, video_4k: Path) -> None:
    source = stack.library / "Movie.mkv"
    source.write_bytes(b"not a video")
    stack.add_library()
    stack.add_worker()
    assert "ffprobe failed" in stack.wait_for("errored", "Movie.mkv")["error"]

    # A failure on the worker: the output folder cannot be created.
    blocker = stack.output / "Movies"
    blocker.write_text("in the way")
    shutil.copy(video_4k, source)
    wait_until(
        lambda: any("Movies" in file["error"] for file in stack.files("errored")),
        "the flow to fail",
    )

    blocker.unlink()
    file = stack.files("errored")[0]
    assert stack.api.post(f"/files/{file['id']}/requeue", json={"to": "top"}).status_code == 204
    stack.wait_for("finished", "Movie.mkv")


def test_change_and_deletion_stop_the_running_flow(stack: Stack, video_4k_long: Path) -> None:
    source = stack.library / "Movie.mkv"
    shutil.copy(video_4k_long, source)
    # An empty library counts as unmounted, which would protect the deleted file.
    (stack.library / "notes.txt").touch()
    stack.add_library()
    stack.add_worker()
    stack.wait_for_step("Transcoding")

    os.utime(source, (1, 1))
    wait_until(lambda: stack.current_step() is None, "the flow to stop")
    stack.wait_for_step("Transcoding")

    source.unlink()
    wait_until(lambda: stack.current_step() is None, "the flow to stop")
    for status in ("queued", "processing", "finished", "errored"):
        assert stack.names(status) == []
    assert list(stack.output.rglob("*.mp4")) == []


def test_unavailable_library_keeps_its_files(stack: Stack, video_4k: Path) -> None:
    shutil.copy(video_4k, stack.library / "Movie.mkv")
    stack.add_library()
    stack.wait_for("queued", "Movie.mkv")

    unmounted = stack.library.rename(stack.root / "unmounted")
    stack.add_worker()
    wait_until(lambda: not stack.api.get("/libraries").json()[0]["available"], "the outage")
    with pytest.raises(AssertionError):
        wait_until(lambda: stack.names("queued") != ["Movie.mkv"], "nothing", timeout=2)

    unmounted.rename(stack.library)
    stack.wait_for("finished", "Movie.mkv")


def test_upload_continues_after_an_outage(
    stack: Stack, video_4k_long: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The connection breaks once, halfway through the upload."""
    offsets: list[int] = []
    real_put = worker_connection.httpx.AsyncClient.put

    async def flaky_put(self, url, *, params, content):
        offsets.append(params["offset"])

        async def broken():
            sent = 0
            async for piece in content:
                if sent > 1024 * 1024:
                    raise worker_connection.httpx.WriteError("connection lost")
                sent += len(piece)
                yield piece

        body = broken() if len(offsets) == 1 else content
        return await real_put(self, url, params=params, content=body)

    monkeypatch.setattr(worker_connection.httpx.AsyncClient, "put", flaky_put)
    shutil.copy(video_4k_long, stack.library / "Movie.mkv")
    stack.add_library()
    stack.add_worker()
    stack.wait_for("finished", "Movie.mkv")

    assert len(offsets) == 2
    assert offsets[1] > 0
    assert_optimized(stack.output / "Movies" / "Movie - 1080p.mp4")


def test_file_returns_to_the_queue_when_its_worker_restarts(
    stack: Stack, video_4k_long: Path
) -> None:
    shutil.copy(video_4k_long, stack.library / "Movie.mkv")
    stack.add_library()
    stack.add_worker()
    stack.wait_for_step("Transcoding")

    worker = stack.workers[0]
    stack.stop_worker(worker)
    stack.start_worker(worker.port)
    stack.wait_for("finished", "Movie.mkv")
    assert_optimized(stack.output / "Movies" / "Movie - 1080p.mp4")


def test_disabling_a_worker_requeues_its_file(
    stack: Stack, video_4k_long: Path
) -> None:
    shutil.copy(video_4k_long, stack.library / "Movie.mkv")
    stack.add_library()
    worker = stack.add_worker()
    stack.wait_for_step("Transcoding")

    del worker["api_key"]  # Keeps the current one.
    stack.api.put(f"/workers/{worker['id']}", json={**worker, "enabled": False}).raise_for_status()
    assert stack.names("queued") == ["Movie.mkv"]

    stack.api.put(f"/workers/{worker['id']}", json=worker).raise_for_status()
    stack.wait_for("finished", "Movie.mkv")


def test_paused_worker_finishes_its_file_and_gets_no_new_ones(
    stack: Stack, video_4k: Path, video_4k_long: Path
) -> None:
    shutil.copy(video_4k_long, stack.library / "First.mkv")
    stack.add_library()
    worker = stack.add_worker()
    stack.wait_for_step("Transcoding")
    shutil.copy(video_4k, stack.library / "Second.mkv")

    assert stack.api.post(f"/workers/{worker['id']}/pause").status_code == 204
    stack.wait_for("finished", "First.mkv")
    stack.stop_server()
    stack.start_server()
    wait_until(lambda: stack.api.get("/workers").json()[0]["online"], "the worker to be online")
    with pytest.raises(AssertionError):
        wait_until(lambda: stack.names("queued") != ["Second.mkv"], "nothing", timeout=2)

    assert stack.api.post(f"/workers/{worker['id']}/resume").status_code == 204
    stack.wait_for("finished", "Second.mkv")


def test_new_worker_is_disabled(stack: Stack) -> None:
    body = {"name": "PC", "url": "http://localhost:1", "api_key": API_KEY}
    assert stack.api.post("/workers", json=body).json()["enabled"] is False


def worker_job(stack: Stack) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {API_KEY}"}
    return httpx.get(f"{stack.workers[0].url}/v1/job", headers=headers).json()


def test_processing_continues_after_a_server_restart(
    stack: Stack, video_4k_long: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server stops halfway through the upload, and again during the transcode."""
    size = video_4k_long.stat().st_size
    shutil.copy(video_4k_long, stack.library / "Movie.mkv")
    stack.change_settings(transfer_limit_kbps=size // 1024 // 4)
    stack.add_library()
    stack.add_worker()
    stack.wait_for_step("Uploading to worker")
    wait_until(lambda: worker_job(stack)["received_bytes"] > size / 4, "a part of the upload")
    stack.stop_server()
    received = worker_job(stack)["received_bytes"]
    assert received < size

    offsets: list[int] = []
    real_put = worker_connection.httpx.AsyncClient.put

    async def recording_put(self, url, *, params, content):
        offsets.append(params["offset"])
        return await real_put(self, url, params=params, content=content)

    monkeypatch.setattr(worker_connection.httpx.AsyncClient, "put", recording_put)
    stack.start_server()
    stack.change_settings(transfer_limit_kbps=0)
    stack.wait_for_step("Transcoding")
    assert offsets == [received]

    restarted_at = time.time()
    stack.stop_server()
    wait_until(lambda: worker_job(stack)["state"] == "finished", "the worker to finish alone")
    stack.start_server()
    file = stack.wait_for("finished", "Movie.mkv")
    assert file["updated_at"] - file["processing_seconds"] < restarted_at
    assert offsets == [received]
    assert_optimized(stack.output / "Movies" / "Movie - 1080p.mp4")


def test_interrupted_file_is_queued_when_its_worker_stays_away(
    stack: Stack, video_4k_long: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shutil.copy(video_4k_long, stack.library / "Movie.mkv")
    stack.add_library()
    stack.add_worker()
    stack.wait_for_step("Transcoding")
    stack.stop_server()
    stack.stop_worker(stack.workers[0])

    monkeypatch.setattr(worker_pool, "OUTAGE_LIMIT_SECONDS", 1)
    stack.start_server()
    assert stack.names("processing") == ["Movie.mkv"]
    stack.wait_for("queued", "Movie.mkv")

    requeued_at = time.time()
    stack.add_worker()
    file = stack.wait_for("finished", "Movie.mkv")
    assert file["updated_at"] - file["processing_seconds"] > requeued_at


def test_files_stay_queued_until_workers_are_started(
    stack: Stack, video_4k: Path, video_1080p: Path
) -> None:
    stack.change_settings(start_workers_automatically=False)
    stack.stop_server()
    stack.start_server()
    shutil.copy(video_4k, stack.library / "Movie.mkv")
    shutil.copy(video_1080p, stack.library / "Small.mp4")
    stack.add_library()
    stack.add_worker()
    stack.wait_for("queued", "Movie.mkv")
    wait_until(lambda: stack.api.get("/workers").json()[0]["online"], "the worker to be online")
    with pytest.raises(AssertionError):
        wait_until(lambda: len(stack.names("queued")) != 2, "nothing", timeout=2)

    assert stack.api.get("/settings").json()["workers_started"] is False
    assert stack.api.post("/workers/start").status_code == 204
    assert stack.api.get("/settings").json()["workers_started"] is True
    stack.wait_for("finished", "Movie.mkv")
    stack.wait_for("finished", "Small.mp4")


def test_file_that_is_still_being_copied_is_left_alone(stack: Stack, video_4k: Path) -> None:
    stack.change_settings(settle_seconds=1)
    stack.add_library()
    stack.add_worker()
    content = video_4k.read_bytes()
    piece = len(content) // 10 + 1
    with (stack.library / "Movie.mkv").open("wb") as file:
        for start in range(0, len(content), piece):
            file.write(content[start : start + piece])
            file.flush()
            time.sleep(0.3)
            assert stack.current_step() is None
    stack.wait_for("finished", "Movie.mkv")


def test_ui_receives_the_same_data_as_from_the_api(stack: Stack, video_4k: Path) -> None:
    assert stack.server is not None
    (stack.library / "Action" / "Old").mkdir(parents=True)
    with connect(f"{stack.server.url.replace('http', 'ws')}/api/live") as live:
        shutil.copy(video_4k, stack.library / "Action" / "Old" / "Movie.mkv")
        stack.add_library()
        stack.add_worker()
        stack.wait_for("finished", "Movie.mkv")
        expected = {name: stack.api.get(f"/{name}").json() for name in ("libraries", "settings")}
        expected["files_changed"] = None
        [library] = expected["libraries"]
        assert (library["video_count"], library["folder_count"]) == (1, 2)
        assert library["size_bytes"] == video_4k.stat().st_size

        received: dict[str, Any] = {}

        def is_up_to_date() -> bool:
            message = json.loads(live.recv(timeout=20))
            received[message["action"]] = message["payload"]
            has_worker = any(worker["online"] for worker in received.get("workers", []))
            return has_worker and expected.items() <= received.items()

        wait_until(is_up_to_date, "all data to arrive")


def test_two_workers_share_the_queue(stack: Stack, video_4k: Path) -> None:
    names = [f"Movie {number}.mkv" for number in range(4)]
    for name in names:
        shutil.copy(video_4k, stack.library / name)
    stack.add_worker()
    stack.add_worker()
    stack.add_library()
    for name in names:
        stack.wait_for("finished", name)
    assert len(list(stack.output.rglob("*.mp4"))) == 4


def test_removing_a_library_removes_its_files(stack: Stack, video_4k_long: Path) -> None:
    shutil.copy(video_4k_long, stack.library / "Movie.mkv")
    library_id = stack.add_library()
    stack.add_worker()
    stack.wait_for_step("Transcoding")

    assert stack.api.delete(f"/libraries/{library_id}").status_code == 204
    wait_until(lambda: stack.current_step() is None, "the flow to stop")
    assert stack.names("queued") == []
    assert (stack.library / "Movie.mkv").exists()


def test_settings_api(stack: Stack) -> None:
    settings = stack.change_settings(transfer_limit_kbps=512, scan_interval_seconds=60)
    assert settings["transfer_limit_kbps"] == 512
    assert settings["output_dir_available"] is True
    stack.stop_server()
    stack.start_server()
    assert stack.api.get("/settings").json() == settings

    for body in (
        {"name": "Movies", "path": "relative"},
        {"name": "Movies", "path": str(stack.root / "missing")},
        {"name": "../up", "path": str(stack.library)},
        {"name": "..", "path": str(stack.library)},
    ):
        assert stack.api.post("/libraries", json=body).status_code == 422
    stack.add_library()
    body = {"name": "movies", "path": str(stack.output)}
    assert stack.api.post("/libraries", json=body).status_code == 409


def test_secrets_are_never_returned(stack: Stack) -> None:
    worker = stack.add_worker()
    assert API_KEY not in stack.api.get("/workers").text
    worker["api_key"] = ""
    assert stack.api.post("/workers", json=worker).status_code == 422

    body = {"name": "Alerts", "url": "json://secret-host/path"}
    created = stack.api.post("/notifications", json=body)
    assert created.status_code == 200
    renamed = stack.api.put(f"/notifications/{created.json()['id']}", json={"name": "Renamed"})
    assert renamed.json()["name"] == "Renamed"
    assert "secret-host" not in stack.api.get("/notifications").text
    assert stack.api.post("/notifications", json={"name": "Bad", "url": "nope"}).status_code == 422
