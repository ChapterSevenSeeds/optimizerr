from __future__ import annotations

from typing import cast

from pydantic import TypeAdapter

from stats import StatsResponseContract


def build_openapi_document() -> dict[str, object]:
    """Build the OpenAPI document from the Python stats contract types."""
    schema = TypeAdapter(StatsResponseContract).json_schema(
        ref_template="#/components/schemas/{model}"
    )
    schema_defs = cast(dict[str, object], schema.pop("$defs", {}))
    component_schemas: dict[str, object] = {**schema_defs, "StatsResponseContract": schema}

    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Optimizerr Stats API",
            "version": "1.0.0",
        },
        "paths": {
            "/api/stats": {
                "get": {
                    "operationId": "getStats",
                    "summary": "Get the current optimizer queue and job progress",
                    "responses": {
                        "200": {
                            "description": "Current stats snapshot",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/StatsResponseContract"}
                                }
                            },
                        }
                    },
                }
            }
        },
        "components": {
            "schemas": component_schemas,
        },
    }
