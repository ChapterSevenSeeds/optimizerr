from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from optimizerr import __version__
from optimizerr.config import WorkerSettings
from optimizerr.shared.models import (
    WorkerJobSpec,
    WorkerJobStatus,
    WorkerStatusResponse,
    WorkerUploadResponse,
)
from optimizerr.worker.manager import WorkerHttpError, WorkerManager

log = logging.getLogger(f"optimizerr.{__name__}")

MAX_RANGE_CHUNK = 64 * 1024 * 1024


async def _read_limited_body(request: Request, limit_bytes: int) -> bytes:
    """Read the request body, rejecting payloads larger than the chunk limit."""
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > limit_bytes:
                raise WorkerHttpError(413, "Request body exceeds the chunk size limit")
        except ValueError:
            raise WorkerHttpError(400, "Invalid Content-Length header") from None
    chunks: list[bytes] = []
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > limit_bytes:
            raise WorkerHttpError(413, "Request body exceeds the chunk size limit")
        chunks.append(chunk)
    return b"".join(chunks)


def create_worker_app(settings: WorkerSettings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if settings is None:
            raise RuntimeError("Worker settings are required to run worker mode")
        manager = WorkerManager(settings)
        await manager.load()
        app.state.manager = manager
        log.info(
            f"Worker {settings.worker_name} listening on http://{settings.worker_host}:{settings.worker_port}"
        )
        try:
            yield
        finally:
            await manager.shutdown()

    bearer_scheme = HTTPBearer(
        auto_error=False,
        description="Worker API key sent as Authorization: Bearer <api key>",
    )

    def valid_key(key: str) -> bool:
        assert settings is not None
        return secrets.compare_digest(
            key.encode("utf-8"), settings.worker_api_key.encode("utf-8")
        )

    def valid_authorization(header: str | None) -> bool:
        if header is None:
            return False
        scheme, _, key = header.partition(" ")
        return scheme.lower() == "bearer" and valid_key(key)

    def require_api_key(
        credentials: HTTPAuthorizationCredentials | None = Security(bearer_scheme),
    ) -> None:
        # Declares the bearer scheme in OpenAPI. Actual enforcement happens in
        # the middleware below so every route (health, docs, unknown) is covered.
        if settings is None:
            raise HTTPException(status_code=503, detail="Worker is not configured")
        if credentials is None or credentials.scheme.lower() != "bearer" or not valid_key(
            credentials.credentials
        ):
            raise HTTPException(
                status_code=401,
                detail="Invalid or missing API key",
                headers={"WWW-Authenticate": "Bearer"},
            )

    app = FastAPI(
        title="Optimizerr Worker API",
        version=__version__,
        lifespan=lifespan,
        dependencies=[Depends(require_api_key)],
    )

    if settings is not None:

        @app.middleware("http")
        async def validate_api_key(request: Request, call_next):
            # Every worker HTTP request, including health and unknown routes,
            # must present the configured API key.
            if not valid_authorization(request.headers.get("Authorization")):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Invalid or missing API key"},
                    headers={"WWW-Authenticate": "Bearer"},
                )
            return await call_next(request)

    def get_manager(request: Request) -> WorkerManager:
        manager = getattr(request.app.state, "manager", None)
        if manager is None:
            raise HTTPException(status_code=503, detail="Worker is starting")
        return manager

    def error_response(exc: WorkerHttpError) -> JSONResponse:
        payload: dict[str, object] = {"detail": exc.detail}
        if exc.received_bytes is not None:
            payload["received_bytes"] = exc.received_bytes
        if exc.code is not None:
            payload["code"] = exc.code
        return JSONResponse(status_code=exc.status_code, content=payload)

    @app.get("/healthz", operation_id="workerHealth")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get(
        "/v1/status",
        operation_id="workerGetStatus",
        response_model=WorkerStatusResponse,
    )
    async def get_status(manager: WorkerManager = Depends(get_manager)) -> WorkerStatusResponse:
        return await manager.status()

    @app.put(
        "/v1/jobs/{attempt_id}",
        operation_id="workerCreateJob",
        response_model=WorkerJobStatus,
    )
    async def create_job(
        attempt_id: str,
        spec: WorkerJobSpec,
        manager: WorkerManager = Depends(get_manager),
    ) -> WorkerJobStatus | Response:
        try:
            return await manager.create_job(attempt_id, spec)
        except WorkerHttpError as exc:
            return error_response(exc)

    @app.get(
        "/v1/jobs/{attempt_id}",
        operation_id="workerGetJob",
        response_model=WorkerJobStatus,
    )
    async def get_job(
        attempt_id: str,
        manager: WorkerManager = Depends(get_manager),
    ) -> WorkerJobStatus | Response:
        try:
            return await manager.get_job_status(attempt_id)
        except WorkerHttpError as exc:
            return error_response(exc)

    @app.put(
        "/v1/jobs/{attempt_id}/source",
        operation_id="workerUploadSourceChunk",
        response_model=WorkerUploadResponse,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/octet-stream": {
                        "schema": {"type": "string", "format": "binary"}
                    }
                },
            }
        },
    )
    async def upload_source_chunk(
        attempt_id: str,
        request: Request,
        offset: int,
        x_chunk_sha256: str = Header(alias="X-Chunk-SHA256"),
        manager: WorkerManager = Depends(get_manager),
    ) -> WorkerUploadResponse | Response:
        try:
            try:
                data = await _read_limited_body(request, MAX_RANGE_CHUNK)
            except ClientDisconnect:
                return JSONResponse(
                    status_code=400,
                    content={"detail": "Client disconnected before the chunk was complete"},
                )
            await manager.accept_chunk(
                attempt_id,
                offset=offset,
                data=data,
                sha256_hex=x_chunk_sha256,
            )
            status = await manager.get_job_status(attempt_id)
            return WorkerUploadResponse(
                received_bytes=status.received_bytes,
                state=status.state,
            )
        except WorkerHttpError as exc:
            return error_response(exc)

    @app.get(
        "/v1/jobs/{attempt_id}/result",
        operation_id="workerDownloadResultChunk",
        response_class=Response,
        responses={
            200: {
                "description": "Result chunk",
                "content": {
                    "application/octet-stream": {
                        "schema": {"type": "string", "format": "binary"}
                    }
                },
            },
            206: {
                "description": "Result range chunk",
                "content": {
                    "application/octet-stream": {
                        "schema": {"type": "string", "format": "binary"}
                    }
                },
            },
        },
    )
    async def download_result_chunk(
        attempt_id: str,
        request: Request,
        manager: WorkerManager = Depends(get_manager),
        range_header: str | None = Header(default=None, alias="Range"),
    ) -> Response:
        try:
            path, size = await manager.result_descriptor(attempt_id)
        except WorkerHttpError as exc:
            return error_response(exc)

        start = 0
        end = min(size - 1, MAX_RANGE_CHUNK - 1) if size > 0 else 0
        is_range = False
        if range_header is not None:
            try:
                unit, spec = range_header.split("=", 1)
                if unit.strip() != "bytes":
                    raise ValueError
                start_raw, end_raw = spec.split("-", 1)
                start = int(start_raw)
                end = min(int(end_raw), start + MAX_RANGE_CHUNK - 1, size - 1)
                if start < 0 or end < start or start >= size:
                    raise ValueError
                is_range = True
            except ValueError:
                return JSONResponse(
                    status_code=416,
                    content={"detail": "Invalid range"},
                    headers={"Content-Range": f"bytes */{size}"},
                )

        if size == 0:
            body = b""
        else:
            length = end - start + 1

            def _read() -> bytes:
                with path.open("rb") as handle:
                    handle.seek(start)
                    return handle.read(length)

            body = await asyncio.to_thread(_read)
        digest = hashlib.sha256(body).hexdigest()
        headers = {
            "Accept-Ranges": "bytes",
            "Content-Range": f"bytes {start}-{end}/{size}" if size > 0 else "bytes 0-0/0",
            "Content-Length": str(len(body)),
            "X-Chunk-SHA256": digest,
            "X-Result-Size": str(size),
        }
        return Response(
            content=body,
            status_code=206 if is_range else 200,
            media_type="application/octet-stream",
            headers=headers,
        )

    @app.delete(
        "/v1/jobs/{attempt_id}",
        operation_id="workerCancelJob",
        status_code=204,
    )
    async def cancel_job(
        attempt_id: str,
        manager: WorkerManager = Depends(get_manager),
    ) -> Response:
        try:
            await manager.cancel_job(attempt_id)
        except WorkerHttpError as exc:
            return error_response(exc)
        return Response(status_code=204)

    return app
