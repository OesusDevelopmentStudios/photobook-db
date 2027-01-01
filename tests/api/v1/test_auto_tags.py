# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Each variant lists the tags the tagger gave apart. Here the tests give them, through the database."""

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from photobook_db.services.tags import TagName

from ...helpers import change_tags, upload_jpeg

TAG_ROW = (
    "SELECT tag.id FROM tag JOIN namespace ON namespace.id = tag.namespace_id "
    "LEFT JOIN tag AS owner ON owner.id = tag.owner_id WHERE namespace.name = ? AND tag.name = ? AND owner.name IS ?"
)


def set_origin(client: TestClient, media_id: int, origin: str, *tags: str) -> None:
    """tags: namespace:name or namespace:name@owner, which the item has."""
    with client.app.state.database.engine.begin() as connection:
        for tag in tags:
            namespace, rest = tag.split(":")
            name, _, owner = rest.partition("@")
            changed = connection.exec_driver_sql(
                f"UPDATE item_tag SET origin = ? WHERE item_id = ? AND tag_id = ({TAG_ROW})",
                (origin, media_id, namespace, name, owner or None),
            )
            assert changed.rowcount == 1, tag


def item(client: TestClient, headers: dict[str, str], media_id: int) -> dict:
    response = client.get(f"/api/v1/items/{media_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def item_in_search(client: TestClient, headers: dict[str, str], media_id: int) -> dict:
    response = client.get("/api/v1/media", headers=headers)
    assert response.status_code == 200, response.text
    [found] = [one["shown"] for one in response.json()["items"] if one["shown"]["id"] == media_id]
    return found


def test_tags_given_by_a_human_are_not_automatic(client: TestClient, user_headers: dict[str, str]) -> None:
    media_id = upload_jpeg(client, user_headers, "red", tags=["general:summer", "character:hero@sample_studio"])

    assert item(client, user_headers, media_id)["auto_tags"] == []


@pytest.mark.parametrize("read", [item, item_in_search])
def test_lists_the_automatic_tags_in_the_order_of_tags(
    client: TestClient, user_headers: dict[str, str], read: Callable[[TestClient, dict[str, str], int], dict]
) -> None:
    media_id = upload_jpeg(client, user_headers, "red", tags=["general:summer", "general:house", "character:kid"])
    set_origin(client, media_id, "auto", "general:summer", "general:house")

    found = read(client, user_headers, media_id)

    assert found["auto_tags"] == ["general:house", "general:summer"]
    assert [tag for tag in found["tags"] if tag in found["auto_tags"]] == found["auto_tags"]


def test_a_kept_tag_is_no_longer_automatic(client: TestClient, user_headers: dict[str, str]) -> None:
    media_id = upload_jpeg(client, user_headers, "red", tags=["general:summer", "general:house"])
    set_origin(client, media_id, "auto", "general:summer")
    set_origin(client, media_id, "kept", "general:house")

    assert item(client, user_headers, media_id)["auto_tags"] == ["general:summer"]


@pytest.mark.parametrize(
    ("automatic", "expected"),
    [
        # The owner's tag that a human gave keeps the copyright tag a human one
        (["character:hero@sample_studio"], ["character:hero@sample_studio"]),
        (
            ["character:hero@sample_studio", "general:kid@sample_studio"],
            ["character:hero@sample_studio", "copyright:sample_studio", "general:kid@sample_studio"],
        ),
        # Another owner's automatic tag changes nothing for this one
        (["character:hero@another_studio"], ["character:hero@another_studio", "copyright:another_studio"]),
    ],
)
def test_a_copyright_tag_is_automatic_when_every_tag_of_its_owner_is(
    client: TestClient, user_headers: dict[str, str], automatic: list[str], expected: list[str]
) -> None:
    tags = ["character:hero@sample_studio", "general:kid@sample_studio", "character:hero@another_studio"]
    media_id = upload_jpeg(client, user_headers, "red", tags=tags)
    set_origin(client, media_id, "auto", *automatic)

    assert item(client, user_headers, media_id)["auto_tags"] == expected


def test_the_origin_of_a_copyright_tag_itself_does_not_count(client: TestClient, user_headers: dict[str, str]) -> None:
    media_id = upload_jpeg(client, user_headers, "red", tags=["character:hero@sample_studio"])
    set_origin(client, media_id, "auto", "copyright:sample_studio")

    assert item(client, user_headers, media_id)["auto_tags"] == []


def test_a_meta_tag_is_never_listed(client: TestClient, user_headers: dict[str, str]) -> None:
    media_id = upload_jpeg(client, user_headers, "red", tags=["general:summer"])
    client.app.state.media.set_meta_tags(media_id, [TagName("meta", "jpeg")])
    set_origin(client, media_id, "auto", "meta:jpeg", "general:summer")

    found = item(client, user_headers, media_id)

    assert "meta:jpeg" in found["tags"]
    assert found["auto_tags"] == ["general:summer"]


def test_the_app_keeps_a_tag_by_adding_it_and_blocks_one_by_taking_it_off(
    client: TestClient, user_headers: dict[str, str]
) -> None:
    media_id = upload_jpeg(client, user_headers, "red", tags=["general:summer", "general:house"])
    set_origin(client, media_id, "auto", "general:summer", "general:house")

    kept = change_tags(client, user_headers, media_id, add_tags=["general:summer"], remove_tags=["general:house"])

    assert kept.status_code == 200, kept.text
    assert item(client, user_headers, media_id)["auto_tags"] == []
    with client.app.state.database.engine.connect() as connection:
        blocked = connection.exec_driver_sql(
            "SELECT tag.name FROM auto_tag_block JOIN tag ON tag.id = auto_tag_block.tag_id WHERE item_id = ?",
            (media_id,),
        ).all()
    assert blocked == [("house",)]
