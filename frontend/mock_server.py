#!/usr/bin/env python3
"""Serve the built frontend with a static mock /api/stats response."""

from __future__ import annotations

import argparse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

FRONTEND_DIR = Path(__file__).resolve().parent
STATIC_DIR = FRONTEND_DIR / "dist"


class MockHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def _send_file(self, path: Path, content_type: str) -> None:
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/stats":
            self._send_file(FRONTEND_DIR / "mock-stats.json", "application/json; charset=utf-8")
            return
        super().do_GET()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the built Optimizerr frontend with a mock backend")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    if not (STATIC_DIR / "index.html").is_file():
        raise SystemExit("frontend/dist is missing; run `npm run build` in frontend/ first")

    server = ThreadingHTTPServer((args.host, args.port), MockHandler)
    print(f"Mock stats UI available at http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
