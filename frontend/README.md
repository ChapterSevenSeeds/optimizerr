# Optimizerr frontend

Readonly stats UI served by the Optimizerr backend at `/` and backed by `GET /api/stats`.

## Run standalone with mock data

```sh
python3 frontend/mock_server.py
```

Then open `http://127.0.0.1:8000`. The mock response lives in `mock-stats.json`; edit it to exercise different states, queue contents, progress units, or missing/complete progress.

The API response is defined in `api-contract.d.ts` and mirrored by the backend contract types in `src/stats.py`.
