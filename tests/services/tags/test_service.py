# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import pytest

from photobook_db.db import Database
from photobook_db.db.models import Namespace, Tag
from photobook_db.services.tags import (
    MergedImplications,
    TagName,
    TagsService,
    implied_tags,
    merged_implications,
    stored_tag_id,
)

from ...helpers import raised_problem, recorded_queries

PATH_TEMPLATE_NAMESPACES = frozenset({"category", "author"})


@pytest.fixture
def tags(database: Database) -> TagsService:
    return TagsService(database, lambda: PATH_TEMPLATE_NAMESPACES)


def add_tag(database: Database, namespace_name: str, tag_name: str) -> None:
    with database.session() as session:
        namespace = session.query(Namespace).filter_by(name=namespace_name).one()
        session.add(Tag(namespace_id=namespace.id, name=tag_name))
        session.commit()


def test_a_category_is_there_once_and_only_as_a_category(database: Database, tags: TagsService) -> None:
    sketch = TagName("category", "sketch")
    assert not tags.tag_exists(sketch) and tags.media_count(sketch) is None

    tags.create_tag(sketch)

    assert tags.tag_exists(sketch) and tags.media_count(sketch) == 0
    assert tags.fixed_values()["category"] == ["photo", "artwork", "sketch"]
    assert not tags.tag_exists(TagName("general", "sketch"))
    problem = raised_problem(lambda: tags.create_tag(sketch))
    assert (problem.status, problem.code) == (409, "already_exists")
    with database.session() as session, pytest.raises(ValueError):
        stored_tag_id(session, sketch)


def test_refuses_tags_only_the_server_sets(tags: TagsService) -> None:
    problem = raised_problem(lambda: tags.resolve_tags(["summer", "Meta:Hi Res"]))

    assert (problem.status, problem.code, problem.extra["tags"]) == (422, "tag_read_only", ["meta:hi_res"])


def test_lists_the_builtin_namespaces(tags: TagsService) -> None:
    namespaces = {namespace.name: namespace for namespace in tags.list_namespaces()}

    assert list(namespaces) == ["category", "author", "character", "rating", "album", "general", "meta", "copyright"]
    assert all(namespace.is_builtin for namespace in namespaces.values())
    assert [name for name, namespace in namespaces.items() if not namespace.user_editable] == ["meta"]
    assert {name for name, namespace in namespaces.items() if namespace.in_path_template} == {"category", "author"}
    assert {name: namespace.allowed_values for name, namespace in namespaces.items() if namespace.allowed_values} == {
        "category": ("photo", "artwork"),
        "rating": ("public", "private"),
    }


def test_creates_a_namespace(tags: TagsService) -> None:
    created = tags.create_namespace(" Weather ", single_value=True)

    assert (created.name, created.single_value, created.is_builtin) == ("weather", True, False)
    assert tags.list_namespaces()[-1] == created


def test_existing_namespace_is_a_conflict(tags: TagsService) -> None:
    problem = raised_problem(lambda: tags.create_namespace("Album", single_value=False))

    assert (problem.status, problem.code) == (409, "already_exists")


def test_deletes_an_unused_custom_namespace(tags: TagsService) -> None:
    tags.create_namespace("weather", single_value=False)

    tags.delete_namespace("weather")

    assert "weather" not in tags.namespace_names()


def test_builtin_namespace_cannot_be_deleted(tags: TagsService) -> None:
    problem = raised_problem(lambda: tags.delete_namespace("album"))

    assert (problem.status, problem.code) == (409, "namespace_in_use")
    assert problem.detail == "Built-in namespaces cannot be deleted."


def test_namespace_in_the_path_template_cannot_be_deleted(database: Database) -> None:
    tags = TagsService(database, lambda: frozenset({"category", "weather"}))
    tags.create_namespace("weather", single_value=True)

    problem = raised_problem(lambda: tags.delete_namespace("weather"))

    assert problem.detail == "The library's path template uses this namespace."


def test_namespace_with_tags_is_not_deleted_on_its_own(tags: TagsService, database: Database) -> None:
    """The tag admin takes the tags first, so that media and restrictions follow."""
    tags.create_namespace("weather", single_value=False)
    add_tag(database, "weather", "sunny")

    problem = raised_problem(lambda: tags.delete_namespace("weather"))

    assert (problem.code, problem.detail) == ("namespace_in_use", "It still has tags.")


def test_tells_how_much_a_namespace_is_used(tags: TagsService, database: Database) -> None:
    tags.create_namespace("weather", single_value=False)
    add_tag(database, "weather", "sunny")
    add_tag(database, "weather", "rainy")

    assert tags.namespace_usage("weather") == (2, 0)  # no image has them


def test_unknown_namespace_is_not_found(tags: TagsService) -> None:
    assert raised_problem(lambda: tags.delete_namespace("weather")).status == 404


def test_parses_and_normalises_a_tag(tags: TagsService) -> None:
    assert tags.parse_tag("Author:Sample Artist") == TagName("author", "sample_artist")


def test_parses_an_owner_by_the_name_rules(tags: TagsService) -> None:
    assert tags.parse_tag("Character:Hero@Sample Studio") == TagName("character", "hero", "sample_studio")
    assert tags.parse_tag("kid@sample_studio") == TagName("general", "kid", "sample_studio")


@pytest.mark.parametrize(
    ("text", "detail"),
    [
        ("hero@", "An owner's name cannot be empty."),
        ("hero@a@b", "An owner's name cannot contain '@': it separates a tag from its owner."),
        ("@sample_studio", "A tag name cannot be empty."),
        ("album:trip@sample_studio", "Tags in album cannot have an owner."),
        ("author:sample_artist@sample_studio", "Tags in author cannot have an owner."),
        ("rating:private@sample_studio", "Tags in rating cannot have an owner."),
        ("meta:video@sample_studio", "Tags in meta cannot have an owner."),
    ],
)
def test_refuses_a_broken_owner_or_one_where_tags_have_none(tags: TagsService, text: str, detail: str) -> None:
    problem = raised_problem(lambda: tags.parse_tag(text))

    assert (problem.status, problem.code, problem.detail) == (422, "invalid_tag", detail)


def test_a_copyright_tag_may_have_an_owner(tags: TagsService) -> None:
    assert tags.parse_tag("Copyright:Sample Game@Sample Studio") == TagName("copyright", "sample_game", "sample_studio")


# A copyright name is one tag: written without its owner, it is still the one with its owner.
def test_resolves_a_copyright_tag_to_the_one_there_is(tags: TagsService) -> None:
    [new] = tags.resolve_tags(["copyright:sample_game@sample_studio"])
    tags.create_tag(new)

    assert tags.resolve_tags(["copyright:sample_game", "copyright:Sample Game@Sample Studio"]) == [new]  # one tag
    assert tags.copyright_owners() == {"sample_game": "sample_studio"}
    assert tags.resolve_tags(["character:hero@sample_game"]) == [TagName("character", "hero", "sample_game")]


@pytest.mark.parametrize(
    ("existing", "typed", "detail"),
    [
        ("copyright:sample_game", "copyright:sample_game@sample_studio",
         "copyright:sample_game has no owner. An admin sets one on its page."),
        ("copyright:sample_game@sample_studio", "copyright:sample_game@another_studio",
         "copyright:sample_game belongs to sample_studio. An admin changes that on its page."),
    ],
)
def test_refuses_another_owner_of_a_copyright_tag_there_is(
    tags: TagsService, existing: str, typed: str, detail: str
) -> None:
    tags.create_tag(tags.resolve_tags([existing])[0])

    problem = raised_problem(lambda: tags.resolve_tags([typed]))

    assert (problem.status, problem.code, problem.detail) == (422, "invalid_tag", detail)


# Two levels: a copyright tag that owns another has no owner itself, which also rules out circles.
@pytest.mark.parametrize(
    ("typed", "detail"),
    [
        (["copyright:sample_studio@sample_studio"], "A copyright tag cannot own itself."),
        (["copyright:sample_level@sample_game"],
         "copyright:sample_game belongs to sample_studio: a copyright tag that has an owner owns no other one."),
        (["copyright:first@second", "copyright:second@third"],
         "copyright:second belongs to third: a copyright tag that has an owner owns no other one."),
    ],
)
def test_owners_of_copyright_tags_go_two_levels_deep(tags: TagsService, typed: list[str], detail: str) -> None:
    tags.create_tag(tags.resolve_tags(["copyright:sample_game@sample_studio"])[0])

    problem = raised_problem(lambda: tags.resolve_tags(typed))

    assert (problem.status, problem.code, problem.detail) == (422, "invalid_tag", detail)


def test_an_owned_tag_brings_its_owner(tags: TagsService) -> None:
    tags.create_tag(TagName("character", "hero", "sample_studio"))

    assert tags.tag_exists(TagName("character", "hero", "sample_studio"))
    assert tags.tag_exists(TagName("copyright", "sample_studio"))
    assert not tags.tag_exists(TagName("character", "hero"))  # another tag


def test_lists_each_owners_tag_on_its_own(tags: TagsService) -> None:
    for owner in ("studio_b", None, "studio_a"):
        tags.create_tag(TagName("character", "hero", owner))

    pages = []
    cursor = None
    while len(pages) < 5:
        page = tags.tag_page("hero", limit=1, cursor=cursor)
        pages.append([str(match.tag) for match in page.items])
        cursor = page.next_cursor
        if cursor is None:
            break

    assert pages == [["character:hero"], ["character:hero@studio_a"], ["character:hero@studio_b"]]


def test_new_namespace_becomes_a_tag_prefix(tags: TagsService) -> None:
    assert tags.parse_tag("weather:sunny") == TagName("general", "weather:sunny")

    tags.create_namespace("weather", single_value=False)

    assert tags.parse_tag("weather:sunny") == TagName("weather", "sunny")


def test_resolve_keeps_each_tag_once_in_the_given_order(tags: TagsService) -> None:
    resolved = tags.resolve_tags(["summer", "Beach", "general:summer"])

    assert [str(tag) for tag in resolved] == ["general:summer", "general:beach"]


def test_resolve_keeps_the_last_tag_of_a_single_value_namespace(tags: TagsService) -> None:
    resolved = tags.resolve_tags(["category:photo", "summer", "category:artwork", "rating:public"])

    assert [str(tag) for tag in resolved] == ["general:summer", "category:artwork", "rating:public"]


def test_resolve_keeps_every_tag_of_a_multi_value_namespace(tags: TagsService) -> None:
    resolved = tags.resolve_tags(["author:first_artist", "author:second_artist"])

    assert [str(tag) for tag in resolved] == ["author:first_artist", "author:second_artist"]


def test_resolving_many_tags_reads_the_namespaces_once(tags: TagsService) -> None:
    with recorded_queries() as for_one:
        tags.resolve_tags(["character:hero@sample_studio"])
    with recorded_queries() as for_many:
        tags.resolve_tags([f"character:hero_{number}@sample_studio" for number in range(50)])

    assert for_one and len(for_many) == len(for_one)


def test_ratings_are_public_and_private_by_default(tags: TagsService) -> None:
    assert tags.fixed_values()["rating"] == ["public", "private"]
    assert tags.resolve_tags(["Rating:PRIVATE"]) == [TagName("rating", "private")]


def test_rating_that_is_not_listed_is_refused(tags: TagsService) -> None:
    problem = raised_problem(lambda: tags.resolve_tags(["summer", "rating:privat"]))

    assert (problem.status, problem.code, problem.extra["tag"]) == (422, "invalid_tag", "rating:privat")
    assert "public, private" in problem.detail


def test_a_new_rating_is_a_value_an_admin_adds(tags: TagsService) -> None:
    [secret] = tags.resolve_tags(["rating:Secret"], new_values_allowed=True)
    tags.create_tag(secret)

    assert tags.fixed_values()["rating"] == ["public", "private", "secret"]
    assert tags.resolve_tags(["rating:secret"]) == [TagName("rating", "secret")]
    assert next(info for info in tags.list_namespaces() if info.name == "rating").allowed_values == (
        "public", "private", "secret"
    )


def test_counts_media_of_given_tags_in_their_order(tags: TagsService, database: Database) -> None:
    add_tag(database, "general", "beach")

    counts = tags.media_counts([TagName("rating", "public"), TagName("general", "beach"), TagName("general", "none")])

    assert [(str(count.tag), count.media_count) for count in counts] == [
        ("rating:public", 0), ("general:beach", 0), ("general:none", 0)  # one that does not exist counts 0
    ]
    assert tags.media_counts([]) == []


HOUSE, BUILDING, STRUCTURE, ROOF = (TagName("general", name) for name in ("house", "building", "structure", "roof"))


def test_follows_implications_to_the_end_in_the_order_found() -> None:
    implications = {HOUSE: [BUILDING, ROOF], BUILDING: [STRUCTURE]}

    assert implied_tags([HOUSE], implications) == [BUILDING, ROOF, STRUCTURE]
    assert implied_tags([BUILDING, HOUSE], implications) == [STRUCTURE, BUILDING, ROOF]  # building: also implied
    assert implied_tags([ROOF], implications) == []


def test_a_cycle_ends_where_it_started() -> None:
    """The tag admin refuses cycles; this only shows the closure cannot loop."""
    assert implied_tags([HOUSE], {HOUSE: [BUILDING], BUILDING: [HOUSE]}) == [BUILDING, HOUSE]


SKETCH, SNAPSHOT, DRAWING, PENCIL, HOME = (
    TagName("general", name) for name in ("sketch", "snapshot", "drawing", "pencil", "home")
)
ARTWORK, PHOTO = TagName("category", "artwork"), TagName("category", "photo")


def merged(
    implications: dict[TagName, list[TagName]], old: TagName, new: TagName, items: list[list[TagName]] | None = None
) -> MergedImplications:
    return merged_implications(implications, old, new, {"category"}, items or [])


def test_a_renamed_tags_implications_follow_it_both_ways() -> None:
    assert merged({HOUSE: [BUILDING], ROOF: [HOUSE]}, HOUSE, HOME) == MergedImplications(
        {HOME: [BUILDING], ROOF: [HOME]}, dropped=[]
    )


def test_a_merge_unites_the_implications_without_repeating_one_or_implying_itself() -> None:
    result = merged({SKETCH: [PENCIL, SNAPSHOT, ROOF], SNAPSHOT: [PENCIL]}, SKETCH, SNAPSHOT)

    assert result == MergedImplications({SNAPSHOT: [PENCIL, ROOF]}, dropped=[(SKETCH, PENCIL), (SKETCH, SNAPSHOT)])


def test_a_merge_drops_an_implication_that_would_close_a_cycle() -> None:
    result = merged({SNAPSHOT: [DRAWING], DRAWING: [SKETCH]}, SKETCH, SNAPSHOT)

    assert result == MergedImplications({SNAPSHOT: [DRAWING]}, dropped=[(DRAWING, SKETCH)])


def test_a_merge_that_would_imply_two_values_drops_all_the_old_tags_own_implications() -> None:
    result = merged({SKETCH: [ARTWORK, PENCIL], SNAPSHOT: [PHOTO]}, SKETCH, SNAPSHOT)

    assert result == MergedImplications({SNAPSHOT: [PHOTO]}, dropped=[(SKETCH, ARTWORK), (SKETCH, PENCIL)])


def test_the_merged_tags_value_wins_over_another_tag_of_an_item() -> None:
    implications = {SNAPSHOT: [PHOTO], DRAWING: [ARTWORK]}

    assert merged(implications, SKETCH, SNAPSHOT, [[SKETCH, DRAWING]]) == MergedImplications(
        {SNAPSHOT: [PHOTO]}, dropped=[(DRAWING, ARTWORK)]
    )
    assert merged(implications, SKETCH, SNAPSHOT, [[SKETCH, ARTWORK], [DRAWING]]).dropped == []  # given, not implied


def test_the_merged_tags_value_wins_over_another_of_a_tag_that_reaches_it() -> None:
    result = merged({DRAWING: [SKETCH, ARTWORK], SNAPSHOT: [PHOTO]}, SKETCH, SNAPSHOT)

    assert result == MergedImplications({DRAWING: [SNAPSHOT], SNAPSHOT: [PHOTO]}, dropped=[(DRAWING, ARTWORK)])


def test_stores_an_implication_with_tags_new_to_it(tags: TagsService) -> None:
    tags.add_implication(HOUSE, TagName("character", "hero", "sample_studio"))
    tags.add_implication(HOUSE, BUILDING)
    tags.add_implication(HOUSE, BUILDING)  # once only

    assert tags.implications() == {HOUSE: [TagName("character", "hero", "sample_studio"), BUILDING]}
    assert tags.tag_exists(TagName("copyright", "sample_studio"))
