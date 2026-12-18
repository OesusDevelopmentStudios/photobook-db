# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What a user's tag change does to the tags the tagger gave: adding one keeps it, taking one off blocks it, so that
the tagger never adds it to that item again. Here the tests give the tagger's tags, through the database."""

from pathlib import Path

import pytest
from sqlalchemy import text

from photobook_db.db import Database
from photobook_db.services.access import Restrictions
from photobook_db.services.tags import TagName

from ..library_services import LibraryServices

TAG_ID = (
    "SELECT tag.id FROM tag JOIN namespace ON namespace.id = tag.namespace_id "
    "LEFT JOIN tag AS owner ON owner.id = tag.owner_id "
    "WHERE namespace.name = :namespace AND tag.name = :name AND owner.name IS :owner"
)
TAG_TEXT = (
    "namespace.name || ':' || tag.name || coalesce('@' || owner.name, '') FROM tag "
    "JOIN namespace ON namespace.id = tag.namespace_id LEFT JOIN tag AS owner ON owner.id = tag.owner_id"
)


class Library(LibraryServices):
    def change(self, media_id: int, add: tuple[str, ...] = (), remove: tuple[str, ...] = ()) -> None:
        self.media.change_tags(media_id, list(add), list(remove), Restrictions([]))

    def give(self, media_id: int, origin: str, *tags: str) -> None:
        """As if the item had these tags, which it has, from `origin`."""
        with self.database.engine.begin() as connection:
            for tag in tags:
                changed = connection.execute(
                    text(f"UPDATE media_tag SET origin = :origin WHERE media_id = :media_id AND tag_id = ({TAG_ID})"),
                    {"origin": origin, "media_id": media_id, **parts(tag)},
                )
                assert changed.rowcount == 1, tag

    def block(self, media_id: int, tag: str) -> None:
        with self.database.engine.begin() as connection:
            connection.execute(
                text(f"INSERT INTO auto_tag_block (media_id, tag_id, created_at) VALUES (:media_id, ({TAG_ID}), :now)"),
                {"media_id": media_id, "now": "2026-12-18 10:00:00", **parts(tag)},
            )

    def origins(self, media_id: int) -> dict[str, str]:
        """Without the meta tags the import gives."""
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                text(f"SELECT media_tag.origin, {TAG_TEXT} JOIN media_tag ON media_tag.tag_id = tag.id "
                     "WHERE media_tag.media_id = :media_id AND namespace.name != 'meta'"),
                {"media_id": media_id},
            )
            return {tag: origin for origin, tag in rows}

    def blocks(self, media_id: int) -> set[str]:
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                text(f"SELECT {TAG_TEXT} JOIN auto_tag_block ON auto_tag_block.tag_id = tag.id "
                     "WHERE auto_tag_block.media_id = :media_id"),
                {"media_id": media_id},
            )
            return {tag for (tag,) in rows}

    def imply(self, tag: str, implied: str) -> None:
        self.tags.add_implication(self.tags.parse_tag(tag), self.tags.parse_tag(implied))


def parts(tag: str) -> dict[str, str | None]:
    namespace, rest = tag.split(":")
    name, _, owner = rest.partition("@")
    return {"namespace": namespace, "name": name, "owner": owner or None}


@pytest.fixture
def library(database: Database, tmp_path: Path) -> Library:
    return Library(database, tmp_path)


# A user's change, row by row


def test_a_new_tag_is_the_users_and_lifts_its_block(library: Library) -> None:
    item = library.add_media("red", ("general:summer",)).id
    library.change(item, add=("general:house",), remove=("general:summer",))
    library.change(item, remove=("general:house",))
    library.block(item, "general:house")

    library.change(item, add=("general:house",))

    assert library.origins(item) == {"general:house": "user"}
    assert library.blocks(item) == set()


def test_adding_a_tag_the_tagger_gave_keeps_it(library: Library) -> None:
    item = library.add_media("red", ("general:house", "general:summer")).id
    library.give(item, "auto", "general:house", "general:summer")

    library.change(item, add=("general:house",))

    assert library.origins(item) == {"general:house": "kept", "general:summer": "auto"}
    assert [str(tag) for tag in library.media.get_media(item).auto_tags] == ["general:summer"]


@pytest.mark.parametrize("origin", ["user", "kept"])
def test_adding_a_tag_a_human_gave_changes_nothing(library: Library, origin: str) -> None:
    item = library.add_media("red", ("general:house",)).id
    library.give(item, origin, "general:house")
    before = library.media.get_media(item).updated_at

    library.change(item, add=("general:house",))

    assert library.origins(item) == {"general:house": origin}
    assert library.media.get_media(item).updated_at == before


@pytest.mark.parametrize(
    ("origin", "blocked"), [("auto", {"general:house"}), ("kept", {"general:house"}), ("user", set())]
)
def test_taking_off_a_tag_the_tagger_gave_blocks_it(library: Library, origin: str, blocked: set[str]) -> None:
    item = library.add_media("red", ("general:house", "general:summer")).id
    library.give(item, origin, "general:house")

    library.change(item, remove=("general:house",))

    assert library.origins(item) == {"general:summer": "user"}
    assert library.blocks(item) == blocked


@pytest.mark.parametrize(
    ("origin", "blocked"), [("auto", {"rating:public"}), ("kept", {"rating:public"}), ("user", set())]
)
def test_another_value_of_a_single_value_namespace_blocks_the_taggers_one(
    library: Library, origin: str, blocked: set[str]
) -> None:
    item = library.add_media("red", ("rating:public",)).id
    library.give(item, origin, "rating:public")

    library.change(item, add=("rating:private",))

    assert library.origins(item) == {"rating:private": "user"}
    assert library.blocks(item) == blocked


def test_the_copyright_tag_that_goes_with_the_last_tag_of_its_owner_is_not_blocked(library: Library) -> None:
    item = library.add_media("red", ("character:hero@sample_studio",)).id
    library.give(item, "auto", "character:hero@sample_studio")

    library.change(item, remove=("character:hero@sample_studio",))

    assert library.origins(item) == {}
    assert library.blocks(item) == {"character:hero@sample_studio"}


def test_the_copyright_tag_a_users_tag_brings_is_stored_as_a_humans(library: Library) -> None:
    """Else taking off the owner's last tag would block the copyright tag, and so every tag of that owner."""
    item = library.add_media("red", ("general:summer",)).id

    library.change(item, add=("character:hero@sample_studio",))
    library.change(item, remove=("character:hero@sample_studio",))

    assert library.blocks(item) == set()


def test_a_bulk_change_blocks_on_the_items_where_the_tagger_gave_the_tag(library: Library) -> None:
    by_tagger = library.add_media("red", ("general:house",)).id
    by_human = library.add_media("blue", ("general:house",)).id
    library.give(by_tagger, "auto", "general:house")

    library.media.change_tags_of_many([by_tagger, by_human], [], ["general:house"], Restrictions([]))

    assert (library.blocks(by_tagger), library.blocks(by_human)) == ({"general:house"}, set())


def test_a_tag_given_with_a_restored_item_keeps_the_taggers_tag(library: Library, database: Database) -> None:
    """As an upload of a deleted item's file does: the user gave the tag."""
    item = library.add_media("red", ("general:house",)).id
    library.give(item, "auto", "general:house")
    with database.engine.begin() as connection:
        connection.execute(text("INSERT INTO deletion (id, user_id, created_at) VALUES (1, NULL, datetime('now'))"))
        connection.execute(text("UPDATE media SET deletion_id = 1 WHERE id = :item"), {"item": item})

    library.media.undo_media_deletion(item, [TagName("general", "house")])

    assert library.origins(item) == {"general:house": "kept"}


# Implications


def test_a_tag_that_a_humans_tag_implies_is_the_humans(library: Library) -> None:
    library.imply("general:house", "general:building")
    item = library.add_media("red", ("general:summer",)).id

    library.change(item, add=("general:house",))

    assert library.origins(item) == {"general:building": "user", "general:house": "user", "general:summer": "user"}


def test_keeping_a_tag_makes_what_it_implies_the_users(library: Library) -> None:
    library.imply("general:house", "general:building")
    item = library.add_media("red", ("general:house",)).id
    library.give(item, "auto", "general:house", "general:building")

    library.change(item, add=("general:house",))

    assert library.origins(item) == {"general:building": "user", "general:house": "kept"}


def test_what_the_taggers_tags_come_to_imply_is_the_taggers(library: Library) -> None:
    item = library.add_media("red", ("general:house", "general:summer")).id
    library.give(item, "auto", "general:house")
    library.imply("general:house", "general:roof")
    library.imply("general:summer", "general:sun")

    library.media.reapply_implications(TagName("general", "house"))
    library.media.reapply_implications(TagName("general", "summer"))

    assert library.origins(item) == {
        "general:house": "auto", "general:roof": "auto", "general:summer": "user", "general:sun": "user"
    }


def test_a_tag_a_humans_tag_implies_comes_back_unblocked(library: Library) -> None:
    library.imply("general:house", "general:building")
    item = library.add_media("red", ("general:house",)).id

    library.change(item, remove=("general:building",))

    assert library.origins(item) == {"general:building": "user", "general:house": "user"}
    assert library.blocks(item) == set()


@pytest.mark.parametrize("removed_origin", ["auto", "user"])
def test_a_tag_only_the_taggers_tags_imply_goes_with_them_and_all_are_blocked(
    library: Library, removed_origin: str
) -> None:
    library.imply("general:house", "general:building")
    library.imply("general:building", "general:structure")
    item = library.add_media("red", ("general:house", "general:summer")).id
    library.give(item, "auto", "general:house", "general:building")
    library.give(item, removed_origin, "general:structure")

    library.change(item, remove=("general:structure",))

    assert library.origins(item) == {"general:summer": "user"}
    assert library.blocks(item) == {"general:house", "general:building", "general:structure"}


def test_a_kept_tag_implying_it_keeps_the_taggers_tags_too(library: Library) -> None:
    library.imply("general:house", "general:building")
    library.imply("general:barn", "general:building")
    item = library.add_media("red", ("general:house", "general:barn")).id
    library.give(item, "auto", "general:house", "general:building")
    library.give(item, "kept", "general:barn")

    library.change(item, remove=("general:building",))

    assert library.origins(item) == {"general:barn": "kept", "general:building": "user", "general:house": "auto"}
    assert library.blocks(item) == set()


def test_the_removal_holds_before_an_implication_reached_the_item(library: Library) -> None:
    """An admin's new implication reaches the items in a job; a change before it completes the item already."""
    item = library.add_media("red", ("general:house",)).id
    library.give(item, "auto", "general:house")
    library.imply("general:house", "general:building")

    library.change(item, remove=("general:building",))

    assert library.origins(item) == {}
    assert library.blocks(item) == {"general:house", "general:building"}


def blocked_tag_implied_by_the_taggers_tag(library: Library) -> int:
    """An admin's implication gives a tag the item is blocked from, as the tagger's tag implies it."""
    item = library.add_media("red", ("general:house",)).id
    library.give(item, "auto", "general:house")
    library.imply("general:house", "general:building")
    library.block(item, "general:building")
    library.media.reapply_implications(TagName("general", "house"))
    assert library.origins(item) == {"general:building": "auto", "general:house": "auto"}
    return item


def test_keeping_the_implying_tag_lifts_the_block_of_the_implied_one(library: Library) -> None:
    item = blocked_tag_implied_by_the_taggers_tag(library)

    library.change(item, add=("general:house",))

    assert library.origins(item) == {"general:building": "user", "general:house": "kept"}
    assert library.blocks(item) == set()


def test_a_tag_blocked_already_can_be_blocked_again(library: Library) -> None:
    item = blocked_tag_implied_by_the_taggers_tag(library)

    library.change(item, remove=("general:building",))

    assert library.origins(item) == {}
    assert library.blocks(item) == {"general:building", "general:house"}


# Other changes block nothing


def test_a_value_an_admins_implication_replaces_is_not_blocked(library: Library) -> None:
    item = library.add_media("red", ("general:house", "rating:public")).id
    library.give(item, "auto", "rating:public")
    library.imply("general:house", "rating:private")

    library.media.reapply_implications(TagName("general", "house"))

    assert library.origins(item) == {"general:house": "user", "rating:private": "user"}
    assert library.blocks(item) == set()
