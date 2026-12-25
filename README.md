# Optimizerr

Converts 4K media to low-bitrate, universally compatible 1080p MP4 files for Plex.

## Environment variables

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `libraries` | Yes | | Comma-separated absolute paths to media libraries. The last path segment is used as the library name. |
| `output_dir` | Yes | | Absolute path to the directory where optimized files are written. |
| `scan_interval_seconds` | No | `300` | Seconds to wait between library scans. |
| `copy_bwlimit_kbps` | No | `20000` | Bandwidth limit for file copies, in KiB/s. |
| `notification_urls` | No | | Comma-separated Apprise notification URLs, e.g. `mailtos://user:password@example.com?to=you@example.com`. |
| `http_host` | No | `0.0.0.0` | Host interface for the readonly HTTP stats UI/API. |
| `http_port` | No | `8080` | Port for the readonly HTTP stats UI/API. |

## HTTP stats

The backend serves a readonly stats UI at `http://<host>:<http_port>/` and JSON data at `GET /api/stats`. It exposes the queued items, the current job (name, source path, size, state, progress, and ETA), and uses `copy_local`, `ffmpeg`, and `copy_remote` as job states.

The OpenAPI 3.1 document is generated from the Python contract types in `src/stats.py`, served at `GET /openapi.json`, and can also be emitted directly with:

```sh
python src/main.py openapi
```

The Vite/React/TypeScript/Mantine frontend can be run independently with a mock backend:

```sh
cd frontend
npm install
npm run dev
```

To build and serve the production frontend with the mock backend:

```sh
cd frontend
npm run build
cd ..
python3 frontend/mock_server.py
```

The mock server accepts `--initial-jobs`, `--new-job-interval`, `--min-step-seconds`, and `--max-step-seconds` to control the simulated queue and job step durations.

Frontend types are generated from `frontend/openapi.json` with `npm run generate-api`; see `frontend/README.md` for details.

## Tests

The end-to-end tests require `ffmpeg` and `ffprobe`.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

## TODOs

- [x] HTTP stats support
- [ ] Plex library scan on optimize finish
- [ ] Queue bumping support over HTTP
