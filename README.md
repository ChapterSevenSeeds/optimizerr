# Optimizerr

Converts 4K media to small, widely compatible 1080p MP4 files for Plex.

- The **server** scans your libraries, keeps the queue and serves the web UI.
- **Workers** transcode, one file at a time. They only need to be reachable from the server and do not need access to your media.

## Running with Docker

```sh
docker run -d --name optimizerr-server -p 8080:8080 \
  -e output_dir=/output -e data_dir=/data \
  -v /path/to/media:/media:ro -v /path/to/output:/output -v optimizerr-data:/data \
  <user>/optimizerr-server

docker run -d --name optimizerr-worker -p 8081:8081 \
  -e worker_api_key=change-me-please -e worker_work_dir=/work \
  -v optimizerr-worker:/work \
  <user>/optimizerr-worker
```

Then open `http://<server>:8080`, add the worker (`http://<worker>:8081` and its API key) on the **Workers** tab, and add your libraries on the **Settings** tab.

A worker uses hardware encoding when it can. For that, the container needs access to the GPU: `--gpus all -e NVIDIA_DRIVER_CAPABILITIES=all` for NVIDIA, or `--device /dev/dri` for Intel and AMD. The UI shows which encoder each worker uses.

The UI has no login, so only expose it to a network you trust.

## Configuration

Environment variables, or a `.env` file in the working directory.

| Server | Default | |
| --- | --- | --- |
| `output_dir` | required | Where optimized files are placed. |
| `data_dir` | `./data` | Where the database is kept. Use a local disk, not a network share. |
| `scan_interval_seconds` | `300` | Time between library scans. |
| `settle_seconds` | `10` | How long a new or changed file has to stay the same before it is used. |
| `http_host`, `http_port` | `0.0.0.0`, `8080` | Address of the web UI. |

| Worker | Default | |
| --- | --- | --- |
| `worker_api_key` | required | Shared secret, at least 8 characters. |
| `worker_work_dir` | system temp | Holds the file being transcoded. Needs room for your largest source. |
| `worker_host`, `worker_port` | `0.0.0.0`, `8081` | Address of the worker. |

## How it works

The `media_files` table has one row per video, and its `status` is the only record of what was done with it:

| Status | |
| --- | --- |
| `pending` | New or changed, waiting for the checks. |
| `queued` | Waiting for a worker. |
| `processing` | Going through the flow on a worker. |
| `finished` | Done, or marked as finished in the UI. |
| `skipped` | Not 4K. |
| `errored` | Something failed. It stays there until you retry it or the file changes. |

Every file goes through one fixed flow, defined in [`flow.py`](src/optimizerr/server/flow.py):

1. Check that it is 4K.
2. Upload it to a worker.
3. Transcode it.
4. Download the result.
5. Place it at `<output_dir>/<library>/<folders>/<name> - 1080p.mp4`, replacing any existing file.

Good to know:

- A file is processed again when its size or modification time changes. Deleting an optimized file does not bring it back.
- Optimizerr does not look at what is already in the output directory. Use **Mark as finished** on the dashboard for files you optimized earlier. Add your workers after that, or keep them disabled, so they don't start on those files first.
- Two sources in one folder that only differ in their extension share one output, so the last one wins.
- When a source is deleted, its optimized file is kept.
- A missing or empty library counts as unmounted: its files are left alone until it is back.
- Transfers continue after a connection problem. If a worker stays away for 5 minutes, or either side restarts, the file goes back to the queue and starts over.

## Development

```sh
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest          # needs ffmpeg
.venv/bin/pyright

python src/main.py server           # or: worker, openapi
```

```sh
cd frontend
npm ci
npm run dev                         # uses the server on localhost:8080
npm test
npm run build
npm run generate-api                # after changing the server's API
```

| | |
| --- | --- |
| `server/flow.py` | The flow and its steps. |
| `server/scanner.py` | Finds new, changed and deleted files, and runs the checks. |
| `server/worker_pool.py` | Hands queued files to workers. |
| `server/worker_connection.py` | Talks to one worker. |
| `server/api/` | What the web UI uses. |
| `worker/` | The worker's HTTP API and ffmpeg. |

There is a single database migration, `0001_initial.py`. After changing it, delete `optimizerr.db` and start fresh.
