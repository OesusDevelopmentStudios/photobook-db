# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios


import pytest
from fastapi.testclient import TestClient

from photobook_db.utils.cursor import encode_cursor

from ...helpers import change_tags, jpeg_bytes, upload, upload_jpeg, user_tags


def test_returns_items_with_tag_and_count(client: TestClient, user_headers: dict[str, str]) -> None:
    with client.app.state.database.engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO tag (namespace_id, name) SELECT id, 'summer' FROM namespace WHERE name = 'general'"
        )

    response = client.get("/api/v1/tags", params={"prefix": "sum"}, headers=user_headers)

    assert response.status_code == 200
    assert response.json() == {"items": [{"tag": "general:summer", "media_count": 0}], "next_cursor": None}


@pytest.mark.parametrize("limit", [0, 101])
def test_limit_must_be_between_1_and_100(client: TestClient, user_headers: dict[str, str], limit: int) -> None:
    response = client.get("/api/v1/tags", params={"limit": limit}, headers=user_headers)

    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "query.limit"


def general_tag_pages(client: TestClient, headers: dict[str, str], limit: int) -> list[list[tuple[str, int]]]:
    """Every page of the general tags, as (tag, count); stops after 10, so a cursor that never ends fails."""
    pages: list[list[tuple[str, int]]] = []
    cursor = None
    while len(pages) < 10:
        params = {"namespace": "general", "limit": limit} | ({} if cursor is None else {"cursor": cursor})
        body = client.get("/api/v1/tags", params=params, headers=headers).json()
        pages.append([(item["tag"], item["media_count"]) for item in body["items"]])
        cursor = body["next_cursor"]
        if cursor is None:
            break

    return pages


def test_pages_through_a_namespace(client: TestClient, user_headers: dict[str, str]) -> None:
    with client.app.state.database.engine.begin() as connection:
        for name in ("harbour", "hills", "lake", "market", "station"):
            connection.exec_driver_sql(
                f"INSERT INTO tag (namespace_id, name) SELECT id, '{name}' FROM namespace WHERE name = 'general'"
            )

    pages = general_tag_pages(client, user_headers, limit=2)

    assert [[tag for tag, _count in page] for page in pages] == [  # the same count: by name
        ["general:harbour", "general:hills"], ["general:lake", "general:market"], ["general:station"]
    ]


@pytest.mark.parametrize(
    "cursor",
    [
        "not a cursor",
        encode_cursor({"count": 1, "tag": "beach"}),
        encode_cursor({"count": 2**63, "tag": "general:beach"}),  # more than SQLite can compare with
    ],
    ids=["not base64", "no namespace", "a huge count"],
)
def test_a_damaged_cursor_is_refused(client: TestClient, user_headers: dict[str, str], cursor: str) -> None:
    response = client.get("/api/v1/tags", params={"cursor": cursor}, headers=user_headers)

    assert (response.status_code, response.json()["errors"][0]["field"]) == (422, "query.cursor")


def test_a_tag_nothing_has_yet_is_suggested_last(client: TestClient, user_headers: dict[str, str]) -> None:
    upload_jpeg(client, user_headers, "red", ["summer", "beach"])
    upload_jpeg(client, user_headers, "green", ["summer"])
    client.app.state.tag_admin.create_tag("lake")

    pages = general_tag_pages(client, user_headers, limit=1)

    assert pages == [[("general:summer", 2)], [("general:beach", 1)], [("general:lake", 0)]]


def test_an_item_gets_lists_and_loses_an_owned_tag(client: TestClient, user_headers: dict[str, str]) -> None:
    media_id = upload_jpeg(client, user_headers, "teal", tags=["character:hero", "kid@Sample Studio"])

    response = change_tags(
        client, user_headers, media_id, add_tags=["character:Hero@Sample Studio"], remove_tags=["character:hero"]
    )

    assert response.status_code == 200, response.text
    item = client.get(f"/api/v1/media/{media_id}", headers=user_headers).json()
    assert user_tags(item["tags"]) == [
        "character:hero@sample_studio", "copyright:sample_studio", "general:kid@sample_studio"
    ]
    listed = client.get("/api/v1/tags", params={"prefix": "hero"}, headers=user_headers).json()["items"]
    assert listed == [
        {"tag": "character:hero@sample_studio", "media_count": 1},
        {"tag": "character:hero", "media_count": 0},  # a tag stays when its last item loses it
    ]

    change_tags(client, user_headers, media_id, remove_tags=["character:hero@sample_studio"])

    item = client.get(f"/api/v1/media/{media_id}", headers=user_headers).json()
    assert user_tags(item["tags"]) == ["copyright:sample_studio", "general:kid@sample_studio"]  # kid keeps the owner


def test_an_owner_where_tags_have_none_is_refused(client: TestClient, user_headers: dict[str, str]) -> None:
    media_id = upload_jpeg(client, user_headers, "teal")

    response = change_tags(client, user_headers, media_id, add_tags=["album:trip@sample_studio"])

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_tag"


def test_an_upload_can_come_with_a_copyright_tag(client: TestClient, user_headers: dict[str, str]) -> None:
    """It stays when the tag that would bring it goes; the other owner's goes along."""
    tags = ["copyright:Studio A", "character:hero@studio_a", "character:kid@studio_b"]
    item = upload(client, user_headers, jpeg_bytes(), tags=tags).json()
    assert [tag for tag in item["tags"] if tag.startswith("copyright:")] == ["copyright:studio_a", "copyright:studio_b"]

    changed = change_tags(client, user_headers, item["id"], remove_tags=tags[1:]).json()["items"][0]

    assert user_tags(changed["tags"]) == ["copyright:studio_a"]
