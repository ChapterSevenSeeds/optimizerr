# <img src="frontend/public/logo.png" width="40" alt=""> Optimizerr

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

Then open `http://<server>:8080`, add the worker (`http://<worker>:8081` and its API key) on the **Workers** tab, and add your libraries on the **Settings** tab. A new worker is disabled, so nothing starts until you enable it.

A worker uses hardware encoding when it can. For that, the container needs access to the GPU: `--gpus all -e NVIDIA_DRIVER_CAPABILITIES=all` for NVIDIA, or `--device /dev/dri` for Intel and AMD. The UI shows which encoder each worker uses, and how busy it is. GPU stats are only available for NVIDIA, and the CPU temperature only for workers on Linux.

The UI has no login, so only expose it to a network you trust.

## Configuration

Environment variables, or a `.env` file in the working directory. Everything else is on the **Settings** tab.

| Server | Default | |
| --- | --- | --- |
| `output_dir` | required | Where optimized files are placed. |
| `data_dir` | `./data` | Where the database is kept. Use a local disk, not a network share. |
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
| `queued` | New or changed, waiting for a worker. |
| `processing` | Going through the flow on a worker. |
| `finished` | Optimized, not 4K, or marked as finished in the UI. |
| `errored` | Something failed. It stays there until you retry it or the file changes. |

Every file goes through one fixed flow, defined in [`flow.py`](src/optimizerr/server/flow.py). It starts when a worker is free to take the file, so until then every video is `queued`, 4K or not:

1. Check that it is 4K: at least 3200 pixels wide or 2000 high, because many 4K videos have their black bars cut off. If not, it is finished right away.
2. Send a notification that it started.
3. Upload it to a worker and transcode it. The worker transcodes during the upload, except for MP4 files with their index at the end and less common formats: those have to arrive completely first. All audio tracks are kept, as stereo AAC. The default one is the best guess: English if there is any, no commentary, and no labeled dub. Subtitles are left out.
4. Download the result.
5. Place it at `<output_dir>/<library>/<folders>/<name> - 1080p.mp4`, replacing any existing file.
6. Send a notification that it finished.

Good to know:

- A file is processed again when its size or modification time changes, or when you requeue it. Deleting an optimized file does not bring it back.
- Optimizerr does not look at what is already in the output directory. Use **Mark as finished** on the dashboard for files you optimized earlier. Do that before you enable your workers, so they don't start on those files first.
- Two sources in one folder that only differ in their extension share one output, so the last one wins.
- When a source is deleted, its optimized file is kept.
- A missing or empty library counts as unmounted: its files are left alone until it is back.
- Workers keep going when the server restarts or the connection drops, and the server continues where they are when it is back. That works because a worker remembers its file, and every step skips what is already done.
- **Pause** lets a worker finish its current file and then gives it no new ones until you resume it. **Disable** stops it right away and puts its file back in the queue.
- When a worker itself restarts, or stays away for 5 minutes, its file goes back to the queue and starts over.
- Nothing polls: workers push their state to the server, and the server pushes it on to the web UI, both over a [ChanX](https://github.com/chanx-dev/chanx) WebSocket. Files and commands go over HTTP.

## Development

```sh
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest          # needs ffmpeg
.venv/bin/pyright

python src/main.py server           # or: worker, openapi
                                    # VS Code: "Debug Both" starts both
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
| `server/scanner.py` | Finds and queues new and changed files, and forgets deleted ones. |
| `server/worker_pool.py` | Hands queued files to workers. |
| `server/worker_connection.py` | Talks to one worker. |
| `server/api/` | What the web UI uses. `live.py` pushes changes to it. |
| `worker/` | The worker's API and ffmpeg. |
| `protocol.py` | What the server and workers send each other. Increase `PROTOCOL_VERSION` when an older server or worker can no longer talk to the new one. |

The server migrates its database when it starts. Existing databases have to keep working, so never change a migration that is already on `master`. For a schema change, update `db/models.py` and add the next file to `db/migrations/versions/`.
