# Optimizerr frontend

Vite + React + TypeScript + Mantine UI for Optimizerr. The production build is served by the Python server from `frontend/dist` at `/`.

## Pages

- **Dashboard** — polls `/api/stats` every 2 seconds: active jobs with progress/ETA, workers, queued/finished/error lists and manual retry.
- **Workers** — add, edit, test, enable/disable and delete workers via `/api/workers`.
- **Settings** — global transfer limit (`/api/settings`) and Apprise notification targets (`/api/notifications`), including send-test actions. Saved worker API keys and Apprise URLs are masked and never returned by the API.

## Development

```sh
cd frontend
npm install
npm run dev
```

The Vite dev server runs an in-memory mock API for all `/api/*` routes (seeded from `mock-stats.json`), so the UI can be developed without Python.

## Tests and build

```sh
npm test        # Vitest + Testing Library tests for dashboard, workers, settings and notifications
npm run build   # tsc --noEmit && vite build
```

## API contract

The backend emits one combined OpenAPI document (server UI API plus worker protocol):

```sh
python src/main.py openapi
```

`npm run generate-api` runs that command, writes the gitignored `frontend/openapi.json`, and regenerates the typed fetch client in `src/api/Api.ts` with `swagger-typescript-api`. Use `npm run api:check` to verify generated code is up to date.
