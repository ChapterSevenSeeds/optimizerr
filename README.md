# Optimizerr

Converts 4K media to low-bitrate, universally compatible 1080p MP4 files for Plex.

Optimizerr runs in two roles from the same codebase and Docker image:

- **server** — scans media libraries, owns the SQLite database, schedules jobs, serves the web UI/API, enforces the global transfer limit, publishes results, and sends notifications.
- **worker** — a small authenticated HTTP server that accepts one transcoding job at a time. Workers need no access to your media or output directories.

The server always opens connections to workers. Workers are "unmapped": you only register their URL and API key in the UI.

## Modes

```sh
python src/main.py server     # master controller + web UI
python src/main.py worker     # transcoding worker HTTP API
python src/main.py openapi    # print the combined OpenAPI document and exit
```

## Server configuration

Server bootstrap settings come from environment variables (or a `.env` file). Runtime settings — libraries, the output directory, the global transfer limit, workers, and Apprise notification targets — are managed through the web UI and stored in SQLite. The server runs with nothing configured yet and reports what is missing on the dashboard; files are picked up once a library and an output directory are saved.

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `data_dir` | No | `./data` | Directory for `optimizerr.db`. Use a local disk, not a network share (SQLite WAL). |
| `scan_interval_seconds` | No | `300` | Seconds between library scans. |
| `http_host` | No | `0.0.0.0` | Interface for the server UI/API. |
| `http_port` | No | `8080` | Port for the server UI/API. |

**Libraries and the output directory** are added on the **Settings** tab. Paths are as seen by the server (use container paths in Docker). A library name defaults to the last path segment and decides its output folder name; it cannot be changed later. To change a path, remove the library and add it again (removing a library stops its active work and deletes its file and job history; files on disk are untouched). Library paths must be absolute existing readable directories, must not overlap each other, and the output directory must be writable and must not overlap a library. Multiple libraries with the same folder name (for example `/disk1/Movies` and `/disk2/Movies`) are allowed as long as they have different library names.

**Upgrading from v1:** the v1 `libraries`, `output_dir`, `copy_bwlimit_kbps` and `notification_urls` environment variables are no longer read and are ignored. Add your libraries and output directory, and configure the global transfer limit and Apprise notification targets, in the UI instead. Existing optimized outputs at the clean target path are still recognized so they are not re-transcoded.

The server must be able to access every configured library and the output directory. While a library root is missing it is skipped; while the output directory path is missing (not a directory) jobs wait and nothing is published there. Access to mounted shares, and keeping them mounted, is the operator's responsibility.

Advanced tunables (environment variables): `settle_seconds` (default `60`, how long a new or changed source must stay stable before it is processed), `source_watch_interval_seconds` (`5`), `worker_poll_interval_seconds` (`2`), `worker_offline_threshold_seconds` (`15`), `worker_offline_grace_seconds` (`900`), and `max_processing_tries` (`3`).

## Worker configuration

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `worker_api_key` | Yes | | API key required on every incoming worker HTTP request (`Authorization: Bearer <key>`). At least 8 characters. |
| `worker_work_dir` | No | system temp `/optimizerr-worker` | Local scratch directory for in-flight jobs and restart recovery. |
| `worker_host` | No | `0.0.0.0` | Interface for the worker HTTP API. |
| `worker_port` | No | `8081` | Port for the worker HTTP API. |
| `worker_name` | No | hostname | Informational name reported in status. |

Start a worker:

```sh
worker_api_key=change-me-worker-api-key worker_work_dir=/var/lib/optimizerr-worker \
  python src/main.py worker
```

Then open the server UI, go to **Workers**, and add `http://<worker-host>:8081` with the same API key. The API key is write-only in the UI/API, and the worker rejects any request (including health/docs checks) that does not present it.

## How jobs work

### Files, revisions and job states

- `media_files` holds one row per source path. The scanner bumps its `revision` when the file appears, changes, disappears or comes back; a deleted source is marked with `deleted_at_epoch` instead of being removed.
- `jobs` is the full history. Each job snapshots the file revision it was created for (size, modified time and probe result), so older jobs stay meaningful after the file changes. If a file changes while its latest job has not started yet, that job is updated in place; if it is active, the old job is cancelled and a new job is created for the new revision. A new revision never overwrites the old job's snapshot.
- Job states: `pending` (settling or waiting for `ffprobe`), `queued`, `uploading`, `transcoding`, `downloading`, `finished`, `failed` (retry budget exhausted), `skipped` (not 4K, or already optimized), `blocked` (output path conflict, rechecked every scan interval) and `cancelled` (source changed or deleted). `skipped` and `cancelled` rows stay as history and are hidden from the dashboard; deleted sources hide all of their jobs.
- Ownership: `JobManager` is the only writer of `jobs` and decides which worker gets which job. `FileScanner` is the only writer of file facts. `JobRunner` performs upload/wait/download and reports outcomes back through `JobManager`; it has no database access.

1. The server scans libraries and runs `ffprobe` locally. Only 4K files become jobs.
2. A queued job is dispatched to an idle, online, enabled worker whose reported free disk space fits the source; each dispatch gets a unique **attempt** ID stored on the job. If no worker has enough space the job waits with an explanatory message instead of retrying.
3. The server uploads the source to the worker in 64 MiB checksummed chunks. Interrupted uploads resume from the last accepted chunk.
4. The worker runs the fixed 1080p/HDR-capable ffmpeg profile and reports progress/status.
5. The server downloads the result in bounded checksummed ranges, writes to a `.pending` file, verifies the source is still unchanged, then atomically renames it into `output_dir`.
6. The server tells the worker to delete its copy after the database commit.

### Global transfer limit

One shared token bucket in the server covers **all** uploads and downloads between the server and workers, across every worker. Changes in the UI apply to active transfers. `0` means unlimited. Only one source upload runs at a time so a fast worker can start transcoding sooner; result downloads share the same bucket.

### Source changes and deletion

Source change detection is best-effort and uses only size and modified time; files are never hashed for change detection.

- Sources of pending, queued and active jobs are checked every few seconds, and active ones again before each transfer chunk and before publishing.
- If a source changes, the server tells the worker to kill ffmpeg and delete its files, cancels the active job, and creates a new job that runs once the file has been stable for `settle_seconds`. The previous 1080p output stays in place until the replacement is published.
- If a source disappears, its unfinished jobs are cancelled and the worker is told to cancel; recreating the file bumps the revision and creates a new job.
- Deletion is only accepted after a direct `stat` confirms the file is gone, and never while its library root is missing, unreadable or empty (for example an unmounted share). An unavailable library therefore cannot cancel jobs or consume probe retries, and its jobs resume when it returns.

### Output naming and conflicts

- New jobs always target the clean path `output_dir/<library>/<relative path>/<stem> - 1080p.mp4`.
- If a newer file already exists at the output path, it is adopted and the job is recorded as `skipped` (never redone). An output owned by an older revision of the source is only adopted when that revision had the same size and modified time, so a source that vanished and came back unchanged keeps its output while a replacement is processed again. If an older file that the server does not own is there, or another live source owns the path, the job becomes `blocked` with an error logged once. It is rechecked every scan interval and finishes automatically once the path is free. A file that appears at the target while a result is downloading blocks the job at publish time instead of being overwritten.
- Two sources with the same stem (for example `Movie.mkv` and `Movie.mp4`) both start, but only the first to publish owns the output; the other becomes `blocked`. A same-stem sibling added later is blocked instead of adopting the first source's output.
- Changing the output directory re-evaluates every live file against the new location: outputs already there (for example moved by you) are adopted as `skipped`, everything else is queued and written to the new directory. Active attempts are stopped and replaced (an obsolete attempt never publishes into the old directory). Move your existing optimized files first, or they will be transcoded again.
- Publishing never overwrites a foreign file, including an empty one. A leftover fallback placeholder (`optimizerr-placeholder:<attempt id>`) is verified by its token and removed instead of blocking or being adopted.
- **Deleted optimized outputs are rebuilt.** On each full scan, a file whose latest job is `finished` (or an adopted `skipped` output it owns) and whose output file no longer exists is queued again for a new revision; the old job stays in history. Detection takes up to one scan interval plus the settle time. Deleting an output is therefore not a way to opt a file out. Deleting the source as well does not re-queue anything, files skipped for not being 4K are never re-queued, and a foreign file placed at the path is never overwritten (the job becomes `blocked`). This check is skipped while the output directory or the file's library is unavailable.

### Worker failures and recovery

- The server polls every enabled worker's status. After `worker_offline_threshold_seconds` without a response the worker is marked offline and a notification is sent.
- Its in-flight job is kept for `worker_offline_grace_seconds`; if the worker returns in time, work resumes. Otherwise the job is requeued for another online worker without consuming a retry.
- Every dispatched attempt has a unique ID stored on the job. Stale results from old workers are deleted when those workers reconnect.
- Workers persist their active job to disk. After a worker restart, an incomplete upload resumes and an interrupted transcode restarts from the local source; completed results remain available for pickup.
- After a server restart, the server reconciles active jobs with worker status, resuming uploads/transcodes/downloads without starting over where possible.
- Transport failures, lost upload replies, offline reassignment, worker connection changes and output-path conflicts do not count against the retry budget. Actual probe/ffmpeg failures count, with a maximum of `max_processing_tries` (default 3) automatic tries before a failed job waits for a manual **Retry**. A manual retry resets the budget and probes the file again.
- Each download attempt uses its own pending file (`<output>.<attempt id>.pending`). Download chunks are fsynced before the offset advances, and after a restart only verified chunk boundaries are trusted (the last chunk is downloaded again). Orphaned pending files are removed after a restart, and interrupted publications are inspected without moving any file: a target of the expected size marks the job finished, a pending file that is the same file as the target is finished too, and an incomplete publication is cleared and retried. A foreign zero-byte file is never treated as ours; our fallback publication placeholder carries an attempt token so it can be verified and cleaned up.
- Short storage outages (output directory or library path unavailable, transient source-stat errors) wait and keep finished downloads and worker results instead of forcing another transcode. Output-directory or source checks run before every download write. A publish `OSError` while storage is available is retried a few times before counting a failure. Changing a worker's URL or API key pauses dispatch for that worker, releases its in-flight attempts through the old connection, and ignores stale health responses from the old connection; stale jobs are only cleaned up on workers with a compatible protocol.
- The server rejects cross-origin browser writes to `/api/*` (mismatched `Origin`/`Host` or `Sec-Fetch-Site: cross-site`), since the UI itself has no login.

## HTTP API and web UI

The server serves the React UI at `http://<host>:<port>/`, its own OpenAPI document at `/openapi.json`, and the combined server+worker protocol document via `python src/main.py openapi`. The UI has three tabs:

- **Dashboard** — a setup banner when no library or output directory is configured or one is unavailable, active job cards with progress/ETA, workers, transfer limit, and queued/finished/errored lists with manual retry for failed jobs. Pending jobs are shown as queued with any waiting reason; blocked jobs are shown under Errored with their reason. Each dashboard list shows at most 100 rows and the total count (latest job per live file): queued/pending jobs in dispatch order, errored jobs with failed before blocked and most recently updated first, and finished jobs by completion time (the 100 most recent).
- **Workers** — add/edit/delete/test/enable/disable workers. Worker API keys and Apprise URLs are never returned after saving.
- **Settings** — manage libraries and the output directory, configure the global transfer limit, and manage Apprise notification targets (with a test button).

The UI is intentionally open (no authentication) for trusted LAN use. All UI endpoints live under `/api/*`; worker endpoints live under `/v1/*`.

## Database and migrations

SQLite is accessed exclusively through SQLAlchemy 2.0 async ORM models in `src/optimizerr/db/models.py`. Alembic migrations live in `src/optimizerr/db/migrations/`.

- The server upgrades its database automatically at startup by running Alembic migrations.
- V2 has not been deployed yet, so the schema is currently represented by a single initial migration. Until V2 is in active use, schema changes should be folded into that migration instead of adding migration compatibility code.
- A test (`test_alembic_schema_matches_orm_models`) fails if the ORM models drift from the migration chain.
- Tables: `libraries` (name, path), `media_files` (library, relative path, file facts, `revision`, `handled_revision`, `deleted_at_epoch`), `jobs` (one row per file revision: source snapshot, `output_path`, `owns_output`, `publish_size_bytes` for interrupted-publication recovery, state, failure count, run-after time, `attempt_id`, `worker_id`), `workers`, `notification_targets` and `app_settings` (transfer limit and output directory). There is no separate attempts table; an attempt is one execution of a job, identified by the job's `attempt_id`.

## Docker

The image contains ffmpeg, the server, the built frontend and the worker mode.

```sh
docker build -t optimizerr .

# Server (mount media and output; data volume must be local to the container).
# Then add the container paths (/media/Movies, /output) on the Settings tab.
docker run -d --name optimizerr-server -p 8080:8080 \
  -e data_dir=/data \
  -v /path/to/media:/media:ro -v /path/to/output:/output -v optimizerr-data:/data \
  optimizerr

# Worker (no media or output mounts required)
docker run -d --name optimizerr-worker -p 8081:8081 \
  -e worker_api_key=change-me-worker-api-key -e worker_work_dir=/work \
  -v optimizerr-worker:/work \
  optimizerr python -u src/main.py worker
```

## Development and tests

Backend:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

The backend suite includes real-ffmpeg E2E tests covering scanning, HDR/SDR transcoding, skips, retries and retry exhaustion, notifications, source changes during transcode and upload, source deletion, an unavailable library root, keeping old outputs until replacement, foreign files at the output path, lost upload replies, worker failover/stale cleanup and connection changes, worker and server restart recovery, crash recovery of unhandled revisions and interrupted publications, publish commit failure recovery, the global transfer limit, per-attempt pending files, durable chunk resume, library/output-directory management, concurrent validation and rebuilding deleted outputs, storage outages during download and publish, output-directory-change races, library root mount guards, cross-origin write protection, worker protocol auth/chunk validation/resume, disk-full requeueing, database migrations/schema checks, and serving the built frontend. `ffmpeg` and `ffprobe` must be installed.

Frontend:

```sh
cd frontend
npm ci
npm run dev        # Vite with in-memory mock API
npm test           # Vitest + Testing Library behavior tests
npm run build
npm run generate-api
```

`npm run generate-api` writes the gitignored `frontend/openapi.json` from `python src/main.py openapi`, keeps only the browser-facing `/api/*` paths (and the schemas they reference), and regenerates `src/api/Api.ts`. The worker protocol is server-to-server and stays in the combined OpenAPI document, not the browser client. CI runs `npm run api:check`, frontend tests/build, and the full backend suite.

## TODOs

- [ ] Authentication for the UI/API
- [ ] Plex library scan on optimize finish
- [ ] Expose transcoding/filtering configuration options
