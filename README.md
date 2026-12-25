# Optimizerr

Converts 4K media to low-bitrate, universally compatible 1080p MP4 files for Plex.

## Environment variables

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `libraries` | Yes | | Comma-separated absolute paths to media libraries. The last path segment is used as the library name. |
| `output_dir` | Yes | | Absolute path to the directory where optimized files are written. |
| `scan_interval_seconds` | No | `300` | Seconds to wait between library scans. |
| `rsync_bwlimit_kbps` | No | `20000` | Bandwidth limit for rsync transfers, in KiB/s. |
| `max_jobs` | No | | If set, exit after processing this many media files. |
| `notification_urls` | No | | Comma-separated Apprise notification URLs, e.g. `mailtos://user:password@example.com?to=you@example.com`. |
| `http_host` | No | `0.0.0.0` | Host interface for the readonly HTTP stats UI/API. |
| `http_port` | No | `8080` | Port for the readonly HTTP stats UI/API. |

## HTTP stats

The backend serves a readonly stats UI at `http://<host>:<http_port>/` and JSON data at `GET /api/stats`. It exposes the queued items, the current job (name, source path, size, state, progress, and ETA), and uses `rsync_local`, `ffmpeg`, and `rsync_remote` as job states.

The frontend can be run independently with a mock backend:

```sh
python3 frontend/mock_server.py
```

The API contract is defined in `frontend/api-contract.d.ts` and mirrored by the backend types in `src/stats.py`.

## Tests

The end-to-end tests require `ffmpeg`, `ffprobe`, and `rsync`.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

## TODOs

- [x] HTTP stats support
- [ ] Plex library scan on optimize finish
- [ ] Queue bumping support over HTTP
