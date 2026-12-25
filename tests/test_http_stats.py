from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import cast

from pydantic import TypeAdapter

from http_stats import start_stats_server
from jobs import CopyLocalState, JobStore
from media import MediaSourceInfo
from openapi import build_openapi_document
from stats import StatsResponseContract
from tests.harness import REPO_ROOT, AppHarness


def test_stats_server_serves_contract_frontend_and_openapi(
    app: AppHarness,
    tmp_path: Path,
) -> None:
    frontend_dir = tmp_path / "frontend"
    frontend_dir.mkdir()
    (frontend_dir / "index.html").write_text("<h1>Stats</h1>", encoding="utf-8")

    source = app.write_bytes_at(app.library / "Movie.mkv", b"x" * 100)
    media = MediaSourceInfo(library=app.library, source=source)
    store = JobStore()
    store.enqueue(media)
    store.set_state(media, CopyLocalState(25.0, 100.0, 5.0))
    server = start_stats_server("127.0.0.1", 0, store, frontend_dir)
    base_url = f"http://127.0.0.1:{server.port}"

    try:
        with urllib.request.urlopen(f"{base_url}/api/stats") as response:
            assert response.headers["Content-Type"].startswith("application/json")
            payload = json.loads(response.read())
        validated = TypeAdapter(StatsResponseContract).validate_python(payload)
        assert validated["jobs"][0]["state"] == "copy_local"
        assert validated["jobs"][0]["progress"]["percent"] == 25.0

        with urllib.request.urlopen(f"{base_url}/") as response:
            assert response.read().decode("utf-8") == "<h1>Stats</h1>"

        with urllib.request.urlopen(f"{base_url}/openapi.json") as response:
            openapi_payload = json.loads(response.read())
        assert openapi_payload == build_openapi_document()
    finally:
        server.stop()


def test_openapi_document_uses_discriminated_job_contract() -> None:
    document = build_openapi_document()

    assert document["openapi"] == "3.1.0"
    paths = cast(dict[str, object], document["paths"])
    assert "/api/stats" in paths
    components = cast(dict[str, object], document["components"])
    schemas = cast(dict[str, object], components["schemas"])
    job_schema = cast(dict[str, object], schemas["JobContract"])
    discriminator = cast(dict[str, object], job_schema["discriminator"])
    assert discriminator["propertyName"] == "state"
    mapping = cast(dict[str, str], discriminator["mapping"])
    assert set(mapping) == {
        "queued",
        "starting",
        "copy_local",
        "ffmpeg",
        "copy_remote",
        "finished",
        "failed",
    }
    assert "oneOf" in job_schema


def test_frontend_mock_stats_matches_contract_shape() -> None:
    mock_path = REPO_ROOT / "frontend" / "mock-stats.json"
    mock = json.loads(mock_path.read_text(encoding="utf-8"))

    validated = TypeAdapter(StatsResponseContract).validate_python(mock)
    assert [job["state"] for job in validated["jobs"]] == ["ffmpeg", "queued", "failed"]
