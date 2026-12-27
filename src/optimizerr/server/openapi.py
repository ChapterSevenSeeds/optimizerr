from __future__ import annotations

from typing import Any

from optimizerr.server.app import create_server_app
from optimizerr.worker.app import create_worker_app


def build_openapi_document() -> dict[str, Any]:
    """Build one OpenAPI document covering the server and worker APIs."""
    server_doc = create_server_app(settings=None, frontend_dir=None).openapi()
    worker_doc = create_worker_app(None).openapi()
    merged_paths: dict[str, Any] = dict(server_doc.get("paths", {}))
    merged_paths.update(worker_doc.get("paths", {}))
    server_components = server_doc.setdefault("components", {})
    worker_components = worker_doc.get("components", {})
    schemas = server_components.setdefault("schemas", {})
    for name, schema in worker_components.get("schemas", {}).items():
        if name not in schemas:
            schemas[name] = schema
    for section in ("securitySchemes", "parameters", "responses", "requestBodies", "headers", "examples", "links", "callbacks"):
        if section in worker_components:
            target = server_components.setdefault(section, {})
            for name, value in worker_components[section].items():
                target.setdefault(name, value)
    server_doc["paths"] = merged_paths
    server_doc["info"] = {
        "title": "Optimizerr API",
        "version": server_doc.get("info", {}).get("version", "2.0.0"),
        "description": "Server UI/control API and worker transfer/execution protocol.",
    }
    server_doc["tags"] = [
        {"name": "server", "description": "Optimizerr server control API"},
        {"name": "worker", "description": "Optimizerr worker HTTP protocol"},
    ]
    return server_doc
