from __future__ import annotations

import json
import mimetypes
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast
from urllib.parse import unquote, urlsplit

from openapi import build_openapi_document
from stats import StatsResponseContract, StatsTracker

DEFAULT_FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend" / "dist"


class StatsRequestHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        server = cast(StatsHTTPServer, self.server)
        parsed = urlsplit(self.path)
        if parsed.path == "/api/stats":
            self._send_json(server.tracker.snapshot())
            return
        if parsed.path == "/openapi.json":
            self._send_json(build_openapi_document())
            return
        self._send_static(server.frontend_dir, parsed.path)

    def _send_json(self, payload: object) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_static(self, frontend_dir: Path, request_path: str) -> None:
        relative_path = unquote(request_path.lstrip("/")) or "index.html"
        candidate = (frontend_dir / relative_path).resolve()
        if not candidate.is_relative_to(frontend_dir) or not candidate.is_file():
            self.send_error(404)
            return

        body = candidate.read_bytes()
        content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


class StatsHTTPServer(ThreadingHTTPServer):
    def __init__(
        self,
        server_address: tuple[str, int],
        tracker: StatsTracker,
        frontend_dir: Path = DEFAULT_FRONTEND_DIR,
    ) -> None:
        self.tracker = tracker
        self.frontend_dir = frontend_dir.resolve()
        super().__init__(server_address, StatsRequestHandler)


def create_stats_server(
    host: str,
    port: int,
    tracker: StatsTracker,
    frontend_dir: Path = DEFAULT_FRONTEND_DIR,
) -> StatsHTTPServer:
    return StatsHTTPServer((host, port), tracker, frontend_dir)


def start_stats_server(
    host: str,
    port: int,
    tracker: StatsTracker,
    frontend_dir: Path = DEFAULT_FRONTEND_DIR,
) -> StatsHTTPServer:
    server = create_stats_server(host, port, tracker, frontend_dir)
    thread = threading.Thread(target=server.serve_forever, name="stats-http", daemon=True)
    thread.start()
    return server
