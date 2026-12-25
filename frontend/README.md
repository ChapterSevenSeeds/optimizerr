# Optimizerr frontend

Vite + React + TypeScript + Mantine UI readonly stats interface. The production build is served by the Python backend from `frontend/dist` at `/`.

## Development

```sh
cd frontend
npm install
npm run dev
```

The Vite dev server serves the mock `/api/stats` response from `mock-stats.json`, so no Python backend is needed.

## Production build and mock server

```sh
cd frontend
npm run build
cd ..
python3 frontend/mock_server.py
```

Then open `http://127.0.0.1:8000`.

The mock server is a FastAPI app backed by a simulated store. Configure the simulation with:

```sh
python3 frontend/mock_server.py \
  --initial-jobs 5 \
  --new-job-interval 30 \
  --min-step-seconds 2 \
  --max-step-seconds 8
```

## API contract

The backend can emit its OpenAPI document directly from the Python contract types in `src/stats.py`:

```sh
python src/main.py openapi
```

`npm run generate-api` runs that command, writes the local gitignored `frontend/openapi.json`, and regenerates the typed fetch client and API contracts in `src/api/Api.ts` with `swagger-typescript-api`. Use `npm run api:check` to ensure the generated code is up to date.
