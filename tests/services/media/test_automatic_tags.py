# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The tagger's own changes: it adds tags as its own and takes back only its own, never against a block, a human's
value or a restriction; and removing all its tags when auto tagging is turned off."""

import random
from pathlib import Path

import pytest
from sqlalchemy import text

from photobook_db.db import Database
from photobook_db.services.auth import Role
from photobook_db.services.media import AutomaticChange, AutomaticChanges
from photobook_db.services.media import _service as media_service
from photobook_db.services.tags import TagName

from ...helpers import PASSWORD, raised_problem, restrict
from .origins_library import TAGGED, Library


@pytest.fixture
def library(database: Database, tmp_path: Path) -> Library:
    return Library(database, tmp_path)


def restricted_user(library: Library, *tags: str) -> int:
    user = library.auth.create_user(f"user_{len(library.auth.list_users())}", PASSWORD, Role.USER)
    restrict(library, user.id, list(tags))
    return user.id


def delete(library: Library, media_id: int) -> None:
    with library.database.engine.begin() as connection:
        connection.execute(text("INSERT INTO deletion (user_id, created_at) VALUES (NULL, datetime('now'))"))
        connection.execute(
            text("UPDATE media SET deletion_id = (SELECT max(id) FROM deletion) WHERE id = :item"), {"item": media_id}
        )


# Adding


def test_the_tagger_adds_its_own_tags_and_what_they_imply(library: Library) -> None:
    library.imply("general:house", "general:building")
    item = library.add_media("red", ("general:summer",)).id

    changed = library.tagger(item, add=("general:house",))

    assert changed == [item]
    assert library.origins(item) == {"general:building": "auto", "general:house": "auto", "general:summer": "user"}
    assert library.blocks(item) == set()


def test_a_tag_the_item_has_already_keeps_its_origin(library: Library) -> None:
    item = library.add_media("red", ("general:house",)).id

    changed = library.tagger(item, add=("general:house",))

    assert changed == []
    assert library.origins(item) == {"general:house": "user"}


def test_the_taggers_owned_tag_brings_its_owner_as_automatic(library: Library) -> None:
    item = library.add_media("red", ("general:summer",)).id

    library.tagger(item, add=("character:hero@sample_studio",))

    assert library.auto_tags(item) == ["character:hero@sample_studio", "copyright:sample_studio"]


@pytest.mark.parametrize(
    "blocked",
    ["general:house@sample_studio", "general:building", "copyright:sample_studio", "copyright:another_studio"],
)
def test_nothing_is_added_against_a_block_of_the_tag_what_it_implies_or_their_owners(
    library: Library, blocked: str
) -> None:
    library.imply("general:house@sample_studio", "general:building@another_studio")
    library.imply("general:house@sample_studio", "general:building")
    library.add_media("blue", ("general:house", "general:barn@another_studio", "general:kid@sample_studio"))
    item = library.add_media("red", ("general:summer",)).id
    library.block(item, blocked)

    library.tagger(item, add=("general:house@sample_studio", "general:kid"))

    assert library.origins(item) == {"general:kid": "auto", "general:summer": "user"}


@pytest.mark.parametrize(("origin", "replaced"), [("user", False), ("kept", False), ("auto", True)])
def test_only_the_taggers_value_of_a_single_value_namespace_is_replaced(
    library: Library, origin: str, replaced: bool
) -> None:
    item = library.add_media("red", ("season:spring",)).id
    library.give(item, origin, "season:spring")

    library.tagger(item, add=("season:winter",))

    assert library.origins(item) == ({"season:winter": "auto"} if replaced else {"season:spring": origin})


def test_a_value_implied_by_an_addition_replaces_no_humans_value(library: Library) -> None:
    library.imply("general:house", "season:winter")
    item = library.add_media("red", ("season:spring",)).id

    library.tagger(item, add=("general:house", "general:kid"))

    assert library.origins(item) == {"general:kid": "auto", "season:spring": "user"}


def test_an_addition_implying_the_value_the_item_has_is_added(library: Library) -> None:
    library.imply("general:house", "season:spring")
    item = library.add_media("red", ("season:spring",)).id

    library.tagger(item, add=("general:house",))

    assert library.origins(item) == {"general:house": "auto", "season:spring": "user"}


def test_the_taggers_value_a_restriction_names_is_not_replaced(library: Library) -> None:
    restricted_user(library, "season:spring")
    item = library.add_media("red", ("season:spring",)).id
    library.give(item, "auto", "season:spring")

    library.tagger(item, add=("season:winter",))

    assert library.origins(item) == {"season:spring": "auto"}


def test_additions_implying_two_values_are_left_out_but_the_rest_is_done(library: Library) -> None:
    library.imply("general:house", "season:spring")
    library.imply("general:barn", "season:winter")
    item = library.add_media("red", ("general:summer",)).id
    library.give(item, "auto", "general:summer")

    library.tagger(item, add=("general:house", "general:barn"), take_back=("general:summer",))

    assert library.origins(item) == {}


def test_an_item_whose_own_tags_imply_two_values_is_left_alone(library: Library) -> None:
    item = library.add_media("red", ("general:house", "general:barn")).id
    library.give(item, "auto", "general:house")
    library.imply("general:house", "season:spring")
    library.imply("general:barn", "season:winter")  # the admin's change, before the items are settled

    changed = library.tagger(item, add=("general:kid",))

    assert changed == []
    assert library.origins(item) == {"general:barn": "user", "general:house": "auto"}


def test_deleted_and_unknown_items_are_left_alone(library: Library) -> None:
    item = library.add_media("red", ("general:summer",)).id
    delete(library, item)

    changes = [AutomaticChange(item, [TagName("general", "house")]), AutomaticChange(9999, [TagName("general", "kid")])]
    changed = library.tagger_many(changes)

    assert changed == []
    assert library.origins(item) == {"general:summer": "user"}


def test_more_items_than_one_transaction_takes_are_all_changed_both_ways(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(media_service, "_TAGGER_BATCH", 4)
    items = [library.add_media(f"#{index * 40:02x}80{255 - index * 40:02x}").id for index in range(6)]
    changes = [AutomaticChange(item, [TagName("general", "house")]) for item in items]

    added = library.tagger_many(changes)
    assert added == items
    assert all(library.origins(item) == {"general:house": "auto"} for item in items)

    removed = library.media.remove_automatic_tags()
    assert removed.media_ids == items
    assert all(library.origins(item) == {} for item in items)


# The category's rules


def set_terms(library: Library, skip: list[str], never: list[str]) -> None:
    library.auto_tagging.change_category(TAGGED, "tagging", None, skip, never)


def test_an_items_rating_is_never_replaced_also_by_what_a_tag_implies(library: Library) -> None:
    library.auto_tagging.change_category(TAGGED, "tagging", None, [], [])  # nothing under "never"
    library.imply("general:barn", "rating:public")
    library.imply("general:house", "rating:private")
    item = library.add_media("red", ("general:summer",)).id  # public

    library.tagger(item, add=("rating:private", "general:house", "general:barn"))

    assert library.origins(item) == {"general:barn": "auto", "general:summer": "user"}
    assert "rating:public" in [str(tag) for tag in library.media.get_media(item).tags]


@pytest.mark.parametrize("never", ["general:house", "general:hou*", "general:building", "copyright:sample_studio"])
def test_nothing_is_added_that_never_names_itself_by_what_it_implies_or_by_its_owner(
    library: Library, never: str
) -> None:
    set_terms(library, [], [never])
    library.imply("general:house@sample_studio", "general:building")
    item = library.add_media("red", ("general:summer",)).id

    library.tagger(item, add=("general:house@sample_studio", "general:kid@another_studio"))

    assert library.origins(item) == {
        "copyright:another_studio": "owner", "general:kid@another_studio": "auto", "general:summer": "user"
    }


def test_an_item_the_skip_terms_name_is_left_alone(library: Library) -> None:
    set_terms(library, ["general:sketch*"], [])
    skipped = library.add_media("red", ("general:sketchy", "general:house")).id
    other = library.add_media("blue", ("general:house",)).id
    for item in (skipped, other):
        library.give(item, "auto", "general:house")

    changed = library.tagger_many([
        AutomaticChange(item, [TagName("general", "kid")], [TagName("general", "house")]) for item in (skipped, other)
    ])

    assert changed == [other]
    assert library.origins(skipped) == {"general:house": "auto", "general:sketchy": "user"}


@pytest.mark.parametrize("tags", [("category:photo", "general:house"), ("general:house",)])
def test_an_item_no_longer_of_the_category_is_left_alone(library: Library, tags: tuple[str, ...]) -> None:
    item = library.add_media("red", tags).id
    if "category:photo" not in tags:
        library.change(item, remove=(str(TAGGED),))
    library.give(item, "auto", "general:house")

    changed = library.tagger(item, add=("general:kid",), take_back=("general:house",))

    assert changed == []
    assert library.origins(item) == {"general:house": "auto"}


def test_the_rules_follow_the_categorys_settings(library: Library) -> None:
    set_terms(library, ["general:sketch"], ["general:kid"])

    rules = library.auto_tagging.tagger_rules(TAGGED)

    assert rules.category == TAGGED
    assert rules.skip.is_tag_hidden(TagName("general", "sketch"))
    assert not rules.skip.is_tag_hidden(TagName("general", "kid"))
    assert rules.never.is_tag_hidden(TagName("general", "kid"))
    assert raised_problem(lambda: library.auto_tagging.tagger_rules(TagName("general", "kid"))).status == 404


# Taking back


@pytest.mark.parametrize(("origin", "taken_back"), [("auto", True), ("kept", False), ("user", False)])
def test_the_tagger_takes_back_only_its_own_tags(library: Library, origin: str, taken_back: bool) -> None:
    item = library.add_media("red", ("general:house", "general:summer")).id
    library.give(item, origin, "general:house")

    library.tagger(item, take_back=("general:house",))

    expected = {"general:summer": "user"} if taken_back else {"general:house": origin, "general:summer": "user"}
    assert library.origins(item) == expected
    assert library.blocks(item) == set()


def test_the_owner_goes_with_the_last_tag_the_tagger_takes_back(library: Library) -> None:
    item = library.add_media("red", ("general:summer",)).id
    library.tagger(item, add=("character:hero@sample_studio",))

    library.tagger(item, take_back=("character:hero@sample_studio",))

    assert library.origins(item) == {"general:summer": "user"}


@pytest.mark.parametrize(
    ("restriction", "tag"),
    [
        ("general:house", "general:house"),
        ("general:hou*", "general:house"),
        ("copyright:sample_studio", "general:kid@sample_studio"),
    ],
)
def test_a_tag_a_restriction_names_is_never_taken_back(library: Library, restriction: str, tag: str) -> None:
    restricted_user(library, restriction)
    item = library.add_media("red", ("general:summer",)).id
    library.tagger(item, add=(tag,))

    library.tagger(item, take_back=(tag,))

    assert tag in library.origins(item)


def test_every_users_restrictions_but_the_admins(library: Library) -> None:
    restricted_user(library, "general:house")
    restricted_user(library, "general:kid", "general:house")
    admin = library.auth.create_user("admin_user", PASSWORD, Role.ADMIN)
    with library.database.engine.begin() as connection:  # left from before the account became the admin's
        connection.execute(
            text("INSERT INTO user_restriction (user_id, term) VALUES (:id, 'general:barn')"), {"id": admin.id}
        )

    everyone = library.access.restrictions_of_everyone()

    hidden = [everyone.is_tag_hidden(TagName("general", name)) for name in ("house", "kid", "barn")]
    assert hidden == [True, True, False]


# Removing all automatic tags


def test_removing_all_takes_every_taggers_tag_also_restricted_ones_but_keeps_kept_ones_and_blocks(
    library: Library,
) -> None:
    restricted_user(library, "season:winter")
    item = library.add_media("red", ("general:house", "general:barn", "season:winter")).id
    untouched = library.add_media("blue", ("general:house",)).id
    library.give(item, "auto", "general:house", "season:winter")
    library.give(item, "kept", "general:barn")
    library.change(item, add=("general:summer",))
    library.give(item, "auto", "general:summer")
    library.change(item, remove=("general:summer",))  # blocked

    changed = library.media.remove_automatic_tags()

    assert changed == AutomaticChanges([item], frozenset({"general", "season"}))
    assert library.origins(item) == {"general:barn": "kept"}
    assert library.blocks(item) == {"general:summer"}
    assert library.origins(untouched) == {"general:house": "user"}


def test_a_categorys_automatic_tags_are_counted_and_removed_without_the_others(library: Library) -> None:
    """The count is what the admin is asked about before removing."""
    drawing = library.add_media("red", ("category:artwork", "general:house", "general:barn")).id
    other = library.add_media("blue", ("category:photo", "general:house")).id
    deleted = library.add_media("green", ("category:artwork", "general:house")).id
    kept = library.add_media("white", ("category:artwork", "general:house")).id
    library.add_media("black", ("category:artwork", "general:house"))
    library.give(drawing, "auto", "general:house", "general:barn")
    for item in (other, deleted):
        library.give(item, "auto", "general:house")
    library.give(kept, "kept", "general:house")
    delete(library, deleted)
    artwork = TagName("category", "artwork")
    assert library.media.count_items_with_automatic_tags() == 3
    assert library.media.count_items_with_automatic_tags(artwork) == 2

    changed = library.media.remove_automatic_tags(artwork)

    assert sorted(changed.media_ids) == sorted([drawing, deleted])  # a deleted item may come back
    assert [library.origins(item).get("general:house") for item in (drawing, other, deleted, kept)] == [
        None, "auto", None, "kept"
    ]
    assert library.media.count_items_with_automatic_tags() == 1


def test_each_automatic_tag_of_a_category_is_counted_without_deleted_items(library: Library) -> None:
    items = [
        library.add_media(colour, ("category:artwork", "general:house", "character:hero@sample_studio")).id
        for colour in ("red", "blue", "green", "white")
    ]
    other = library.add_media("black", ("category:photo", "general:house")).id
    for item in (*items[:3], other):
        library.give(item, "auto", "general:house")
    library.give(items[0], "auto", "character:hero@sample_studio")
    library.give(items[1], "kept", "character:hero@sample_studio")
    delete(library, items[2])

    counts = library.media.automatic_tag_counts(TagName("category", "artwork"))

    assert counts == {
        TagName("general", "house"): 2, TagName("character", "hero", "sample_studio"): 1
    }
    assert library.media.automatic_tag_counts(TagName("category", "scraps")) == {}


# Random sequences of everyone's changes

TAGS = [
    "general:a", "general:b", "general:c", "general:d", "general:e", "general:f",
    "general:hero@sample_studio", "season:spring", "season:winter",
]


class State:
    def __init__(self, library: Library, items: list[int], user: int) -> None:
        restrictions = library.access.restrictions_for(next(one for one in library.auth.list_users() if one.id == user))
        self.origins = {item: library.origins(item) for item in items}
        self.blocks = {item: library.blocks(item) for item in items}
        self.visible = {item for item in items if library.media.is_visible(item, restrictions)}


@pytest.mark.parametrize("seed", range(12))
def test_random_changes_keep_every_rule(library: Library, seed: int) -> None:
    rng = random.Random(seed)
    library.imply("general:a", "general:b")
    library.imply("general:c", "season:winter")
    library.imply("general:hero@sample_studio", "general:d")
    user = restricted_user(library, "season:winter", "copyright:sample_studio")
    items = [library.add_media(colour, ("season:spring",)).id for colour in ("red", "green", "blue", "white", "black")]
    after = State(library, items, user)
    for _step in range(30):
        item = rng.choice(items)
        before = after
        action = rng.choice(["tagger", "tagger", "user", "admin"])
        if action == "tagger":
            own = [tag for tag, origin in before.origins[item].items() if origin == "auto"]
            added = rng.sample(TAGS, rng.randint(0, 2))
            library.tagger(item, add=tuple(added), take_back=tuple(rng.sample(own, min(1, len(own)))))
        elif action == "user":
            removable = [tag for tag in before.origins[item] if not tag.startswith("copyright:")]
            if removable and rng.random() < 0.5:
                library.change(item, remove=(rng.choice(removable),))
            else:
                library.change(item, add=(rng.choice(TAGS),))
        else:
            old, new = rng.sample(["general:e", "general:f"], 2)
            if library.tags.tag_exists(library.tags.parse_tag(old)):
                library.rename(old, new)

        after = State(library, items, user)
        for one in items:
            humans = {tag for tag, origin in after.origins[one].items() if origin != "auto"}
            assert not humans & after.blocks[one], (seed, action)
            if action == "tagger":
                kept = {tag: origin for tag, origin in before.origins[one].items() if origin != "auto"}
                assert {tag: after.origins[one].get(tag) for tag in kept} == kept, seed
                assert not (set(after.origins[one]) - set(before.origins[one])) & before.blocks[one], seed

        if action == "tagger":
            assert after.visible <= before.visible, seed


def test_the_tagger_reports_the_namespaces_it_changed_also_of_tags_brought_along(library: Library) -> None:
    """For a relayout of the files whose path names one of them."""
    item = library.add_media("red", ("general:house",)).id
    rules = library.auto_tagging.tagger_rules(TAGGED)
    change = AutomaticChange(item, library.parsed(("character:hero@owner",)))

    changed = library.media.apply_automatic_tags([change], library.access.restrictions_of_everyone(), rules)

    assert changed == AutomaticChanges([item], frozenset({"character", "copyright"}))
    assert library.media.apply_automatic_tags([change], library.access.restrictions_of_everyone(), rules) == (
        AutomaticChanges()  # nothing changed
    )


# The game belongs to the studio: the studio's terms and copyright tag name the game's tags too, as in a search.
@pytest.mark.parametrize("never", ["copyright:sample_studio", "character:hero@sample_studio", "copyright:sample_game"])
def test_never_names_a_games_tag_through_its_studio(library: Library, never: str) -> None:
    library.add_media("grey", ("copyright:sample_game@sample_studio",))
    set_terms(library, [], [never])
    item = library.add_media("red", ("general:summer",)).id

    library.tagger(item, add=("character:hero@sample_game", "character:villain@another_studio"))

    assert "character:hero@sample_game" not in library.origins(item)
    assert "character:villain@another_studio" in library.origins(item)


@pytest.mark.parametrize("blocked", ["copyright:sample_game@sample_studio", "copyright:sample_studio"])
def test_a_block_of_the_game_or_its_studio_keeps_the_games_tags_off(library: Library, blocked: str) -> None:
    library.add_media("grey", ("copyright:sample_game@sample_studio", "copyright:sample_studio"))
    item = library.add_media("red", ("general:summer",)).id
    library.block(item, blocked)

    library.tagger(item, add=("character:hero@sample_game",))

    assert library.auto_tags(item) == []


@pytest.mark.parametrize("restriction", ["copyright:sample_studio", "character:hero@sample_studio"])
def test_a_games_tag_a_restriction_names_through_its_studio_is_never_taken_back(
    library: Library, restriction: str
) -> None:
    library.add_media("grey", ("copyright:sample_game@sample_studio",))
    restricted_user(library, restriction)
    item = library.add_media("red", ("general:summer",)).id
    library.tagger(item, add=("character:hero@sample_game",))

    library.tagger(item, take_back=("character:hero@sample_game",))

    assert "character:hero@sample_game" in library.origins(item)


# A copyright tag is the tagger's unless a human gave a tag that brings it, also through a game of the studio.
def test_the_studio_of_the_taggers_game_tag_is_automatic_until_a_human_keeps_it(library: Library) -> None:
    library.add_media("grey", ("copyright:sample_game@sample_studio",))
    item = library.add_media("red", ("general:summer",)).id
    library.tagger(item, add=("character:hero@sample_game",))
    assert library.auto_tags(item) == [
        "character:hero@sample_game", "copyright:sample_game@sample_studio", "copyright:sample_studio"
    ]

    library.change(item, add=("character:hero@sample_game",))  # kept

    assert library.auto_tags(item) == []
