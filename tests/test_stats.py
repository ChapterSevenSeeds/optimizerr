from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

from http_stats import create_stats_server
from stats import JobState, ProgressUnit, StatsResponseContract, StatsTracker


def test_stats_tracker_exposes_contract_state() -> None:
    tracker = StatsTracker()
    tracker.enqueue(Path("/media/Movie A.mkv"), 1000)
    tracker.enqueue(Path("/media/Movie B.mkv"), 2000)

    snapshot = tracker.snapshot()
    assert "generated_at" in snapshot
    assert snapshot["current"] is None
    assert snapshot["queue"] == [
        {"source_path": "/media/Movie A.mkv", "display_name": "Movie A.mkv", "size_bytes": 1000},
        {"source_path": "/media/Movie B.mkv", "display_name": "Movie B.mkv", "size_bytes": 2000},
    ]

    tracker.remove_from_queue(Path("/media/Movie A.mkv"))
    tracker.start_job(Path("/media/Movie A.mkv"), 1000)
    tracker.set_state(JobState.FFMPEG)
    tracker.update_progress(ProgressUnit.SECONDS, 30.0, 120.0, 15.0)

    snapshot = tracker.snapshot()
    assert snapshot["queue"] == [
        {"source_path": "/media/Movie B.mkv", "display_name": "Movie B.mkv", "size_bytes": 2000},
    ]
    assert snapshot["current"] == {
        "source_path": "/media/Movie A.mkv",
        "display_name": "Movie A.mkv",
        "size_bytes": 1000,
        "state": "ffmpeg",
        "progress": {
            "unit": "seconds",
            "processed": 30.0,
            "total": 120.0,
            "percent": 25.0,
            "eta_seconds": 15.0,
        },
    }

    tracker.finish_current()
    assert tracker.snapshot()["current"] is None


def test_http_stats_server_serves_api_and_frontend(tmp_path: Path) -> None:
    frontend_dir = tmp_path / "frontend"
    frontend_dir.mkdir()
    (frontend_dir / "index.html").write_text("<h1>Stats</h1>", encoding="utf-8")

    tracker = StatsTracker()
    tracker.enqueue(Path("/media/Movie.mkv"), 500)
    server = create_stats_server("127.0.0.1", 0, tracker, frontend_dir)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    try:
        with urllib.request.urlopen(f"{base_url}/api/stats") as response:
            assert response.headers["Content-Type"].startswith("application/json")
            payload: StatsResponseContract = json.loads(response.read())
        assert payload["current"] is None
        assert payload["queue"] == [
            {"source_path": "/media/Movie.mkv", "display_name": "Movie.mkv", "size_bytes": 500},
        ]

        with urllib.request.urlopen(f"{base_url}/") as response:
            assert response.read().decode("utf-8") == "<h1>Stats</h1>"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_mock_stats_matches_frontend_contract_shape() -> None:
    mock_path = Path(__file__).resolve().parents[1] / "frontend" / "mock-stats.json"
    mock: StatsResponseContract = json.loads(mock_path.read_text(encoding="utf-8"))

    assert set(mock) == {"generated_at", "queue", "current"}
    assert isinstance(mock["queue"], list)
    current = mock["current"]
    assert current is not None
    assert set(current) == {"source_path", "display_name", "size_bytes", "state", "progress"}
    assert current["state"] in {"rsync_local", "ffmpeg", "rsync_remote"}
    if current["progress"] is not None:
        assert set(current["progress"]) == {"unit", "processed", "total", "percent", "eta_seconds"}
        assert current["progress"]["unit"] in {"bytes", "seconds"}
