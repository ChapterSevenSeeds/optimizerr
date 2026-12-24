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

## Tests

The end-to-end tests require `ffmpeg`, `ffprobe`, and `rsync`.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

## TODOs

- [ ] HTTP stats support
- [ ] Plex library scan on optimize finish
- [ ] Queue bumping support over HTTP
