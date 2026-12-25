from __future__ import annotations

from typing import cast

from http_stats import create_app


def build_openapi_document() -> dict[str, object]:
    """Build the OpenAPI document from the FastAPI stats routes and contracts."""
    return cast(dict[str, object], create_app(store=None, frontend_dir=None).openapi())
