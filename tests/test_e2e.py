"""The whole application with real ffmpeg: a server, workers and media on disk."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from optimizerr.server import worker_connection
from tests.harness import API_KEY, Stack, assert_optimized, wait_until


def test_optimizes_4k_and_skips_the_rest(
    stack: Stack, video_4k: Path, video_4k_hdr: Path, video_1080p: Path
) -> None:
    (stack.library / "Action").mkdir()
    shutil.copy(video_4k, stack.library / "Action" / "Sdr.mkv")
    shutil.copy(video_4k_hdr, stack.library / "Hdr.mkv")
    shutil.copy(video_1080p, stack.library / "Small.mp4")
    (stack.library / "notes.txt").write_text("not a video")
    stack.add_library()
    stack.add_worker()

    stack.wait_for("finished", "Sdr.mkv")
    stack.wait_for("finished", "Hdr.mkv")
    stack.wait_for("skipped", "Small.mp4")

    assert_optimized(stack.output / "Movies" / "Action" / "Sdr - 1080p.mp4")
    assert_optimized(stack.output / "Movies" / "Hdr - 1080p.mp4")
    assert len(list(stack.output.rglob("*.mp4"))) == 2
    assert stack.names("errored") == []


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


def test_failure_is_errored_immediately_and_can_be_retried(stack: Stack, video_4k: Path) -> None:
    source = stack.library / "Movie.mkv"
    source.write_bytes(b"not a video")
    stack.add_library()
    assert "ffprobe failed" in stack.wait_for("errored", "Movie.mkv")["error"]

    # A failure on the worker: the output folder cannot be created.
    blocker = stack.output / "Movies"
    blocker.write_text("in the way")
    shutil.copy(video_4k, source)
    stack.add_worker()
    wait_until(
        lambda: any("Movies" in file["error"] for file in stack.files("errored")),
        "the flow to fail",
    )

    blocker.unlink()
    file = stack.files("errored")[0]
    assert stack.api.post(f"/files/{file['id']}/retry").status_code == 204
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
    for status in ("pending", "queued", "processing", "finished", "errored"):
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


def test_disabling_a_worker_or_restarting_the_server_requeues_its_file(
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
    stack.wait_for_step("Transcoding")
    stack.stop_server()
    stack.start_server()
    stack.wait_for("finished", "Movie.mkv")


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
    settings = stack.api.put("/settings", json={"transfer_limit_kbps": 512}).json()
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
