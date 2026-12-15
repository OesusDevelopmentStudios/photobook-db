# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The API schema is committed as docs/openapi.json, so every API change shows up in review."""

import json
from pathlib import Path
from typing import Any

from photobook_db.app import create_app
from photobook_db.config import Config

SCHEMA_PATH = Path(__file__).parent.parent / "docs" / "openapi.json"


def test_the_api_calls_them_media(config: Config) -> None:
    """Paths, parameters, operations, tags, schemas and fields; an image is only a media kind or a content type."""
    schema = create_app(config).openapi()
    operations = [operation for path_item in schema["paths"].values() for operation in path_item.values()]
    names = [
        *schema["paths"],
        *(operation["operationId"] for operation in operations),
        *(tag for operation in operations for tag in operation.get("tags", [])),
        *(parameter["name"] for operation in operations for parameter in operation.get("parameters", [])),
        *schema["components"]["schemas"],
        *(field for model in schema["components"]["schemas"].values() for field in model.get("properties", {})),
    ]

    assert [name for name in names if "image" in name.lower()] == []


def test_only_the_hidden_filters_are_deprecated(config: Config) -> None:
    """Apps before 0.3.2 use them; later ones keep library tabs instead. Removed in 0.4.0."""
    schema = create_app(config).openapi()
    deprecated = [
        f"{method.upper()} {path}{'' if detail is operation else '?' + detail['name']}"
        for path, path_item in schema["paths"].items()
        for method, operation in path_item.items()
        for detail in [operation, *operation.get("parameters", [])]
        if detail.get("deprecated")
    ]

    assert sorted(deprecated) == [
        "GET /api/v1/albums?include_hidden",
        "GET /api/v1/media?include_hidden",
        "GET /api/v1/preferences",
        "PUT /api/v1/preferences",
    ]
    preferences = schema["paths"]["/api/v1/preferences"]
    assert all("Removed in 0.4.0." in preferences[method]["description"] for method in ("get", "put"))


def test_every_number_the_api_takes_has_limits(config: Config) -> None:
    """Else one that SQLite cannot hold fails with a server error: photobook_db.utils.integers.Int64."""
    schema = create_app(config).openapi()
    operations = [
        (f"{method.upper()} {path}", operation)
        for path, path_item in schema["paths"].items()
        for method, operation in path_item.items()
    ]
    inputs = [
        (f"{name}?{parameter['name']}", parameter["schema"])
        for name, operation in operations
        for parameter in operation.get("parameters", [])
    ] + [
        (name, content["schema"])
        for name, operation in operations
        for content in operation.get("requestBody", {}).get("content", {}).values()
    ]
    integers = [(name, number) for name, part in inputs for number in _integers_in(part, schema)]

    assert len(integers) > 15
    assert [name for name, number in integers if not number.keys() & {"format", "maximum", "enum"}] == []


def _integers_in(part: object, schema: dict[str, Any]) -> list[dict[str, Any]]:
    if isinstance(part, list):
        return [number for item in part for number in _integers_in(item, schema)]

    if not isinstance(part, dict):
        return []

    if "$ref" in part:
        return _integers_in(schema["components"]["schemas"][part["$ref"].split("/")[-1]], schema)

    return [part] if part.get("type") == "integer" else _integers_in(list(part.values()), schema)


def test_api_matches_committed_schema(config: Config) -> None:
    committed_schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    assert create_app(config).openapi() == committed_schema, (
        "The API differs from docs/openapi.json. If the change is intended, update the file with:\n"
        "    photobook-db openapi > docs/openapi.json"
    )
