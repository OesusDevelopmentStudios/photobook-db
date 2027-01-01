# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The authors and the category, which a media's variants have together."""

import pytest

from photobook_db.services.access import Restrictions
from photobook_db.services.auth import UserInfo
from photobook_db.services.media import VariantsService
from photobook_db.services.search import TagMatch
from photobook_db.services.tags import TagName

from ...helpers import PASSWORD, media_id_of, raised_problem
from ..library_services import LibraryServices
from .origins_library import Library

EVERYTHING = Restrictions([])
RESTRICTED = Restrictions([TagMatch("rating", "private")])


@pytest.fixture
def variants(library: Library) -> VariantsService:
    return VariantsService(library.database, library.media)


@pytest.fixture
def admin(library: Library) -> UserInfo:
    return library.auth.create_user("some_user", PASSWORD, may_delete_media=True)


def shared(library: Library, item_id: int) -> list[str]:
    tags = library.media.get_media(item_id).tags
    return [str(tag) for tag in tags if tag.namespace in ("author", "category")]


def folder_names(library: Library, item_id: int) -> tuple[str, ...]:
    path = library.storage.absolute_path(library.media.get_media(item_id).storage_path)
    assert path.exists()
    return path.parts


def test_a_change_is_one_of_all_variants(library: Library, variants: VariantsService) -> None:
    first, second, other = (library.add_media(colour).id for colour in ("red", "green", "blue"))
    variants.link([first, second], EVERYTHING)

    library.change(second, add=("author:sample_artist", "category:photo", "beach"))

    for item in (first, second):
        assert shared(library, item) == ["author:sample_artist", "category:photo"]
        assert "sample_artist" in folder_names(library, item)
    assert "general:beach" not in library.origins(first)
    assert shared(library, other) == ["category:artwork"]

    library.change(first, remove=("author:sample_artist",))

    assert shared(library, second) == ["category:photo"]
    assert "sample_artist" not in folder_names(library, second)


def test_a_new_category_takes_the_taggers_tags_off_every_variant(
    library: Library, variants: VariantsService, admin: UserInfo
) -> None:
    """Also off one the user does not see, and one in Recovery"""
    named = library.add_media("red", ("beach",)).id
    hidden = library.add_media("green", ("beach", "sea", "rating:private")).id
    deleted = library.add_media("blue", ("beach",)).id
    for item in (named, hidden, deleted):
        library.give(item, "auto", "general:beach")
    variants.link([named, hidden, deleted], EVERYTHING)
    library.deletions.delete_media([deleted], admin, EVERYTHING)

    library.media.change_tags(named, ["category:photo"], [], RESTRICTED)

    assert library.origins(named) == {} and library.origins(deleted) == {}
    assert library.origins(hidden) == {"general:sea": "user", "rating:private": "user"}
    assert shared(library, hidden) == shared(library, deleted) == ["category:photo"]
    assert library.blocks(hidden) == set()


def test_an_unseen_variant_refuses_nothing(library: Library, variants: VariantsService) -> None:
    """Its own tags imply two values by now, which nobody could tell the user."""
    named = library.add_media("red").id
    hidden = library.add_media("green", ("swimming", "skiing", "rating:private")).id
    variants.link([named, hidden], EVERYTHING)
    library.imply("general:swimming", "season:summer")
    library.imply("general:skiing", "season:winter")

    library.media.change_tags(named, ["author:sample_artist"], [], RESTRICTED)

    assert shared(library, hidden) == ["author:sample_artist", "category:artwork"]


def test_variants_changed_at_once_get_a_tag_once(library: Library, variants: VariantsService) -> None:
    items = [library.add_media(colour).id for colour in ("red", "green")]
    variants.link(items, EVERYTHING)

    library.media.change_tags_of_many(items, ["author:sample_artist", "category:photo"], [], EVERYTHING)

    author = TagName("author", "sample_artist")
    assert shared(library, items[0]) == ["author:sample_artist", "category:photo"]
    assert library.tags.media_count(author) == 2 and library.tags.namespace_usage("author") == (1, 2)


def test_an_item_of_two_authors_counts_once_for_their_namespace(library: Library, admin: UserInfo) -> None:
    for colour in ("red", "green"):
        library.add_media(colour, ("author:sample_artist", "author:other_artist"))
    library.deletions.delete_media([library.add_media("blue", ("author:sample_artist",)).id], admin, EVERYTHING)

    assert library.tags.namespace_usage("author") == (2, 2)


def test_one_of_two_authors_is_taken_off(library: Library) -> None:
    item = library.add_media("red", ("author:sample_artist", "author:other_artist")).id

    library.change(item, remove=("author:sample_artist",))

    assert shared(library, item) == ["author:other_artist", "category:artwork"]


def test_a_merged_author_goes_only_from_those_that_had_it(library: Library) -> None:
    both, old, other = (
        library.add_media(colour, tuple(f"author:{name}" for name in names)).id
        for colour, names in (("red", ("old_name", "new_name")), ("green", ("old_name",)), ("blue", ("third",)))
    )

    changed_ids = library.media.replace_tag(TagName("author", "old_name"), TagName("author", "new_name"))

    assert sorted(changed_ids) == [both, old]
    assert shared(library, both) == shared(library, old) == ["author:new_name", "category:artwork"]
    assert shared(library, other) == ["author:third", "category:artwork"]
    assert not library.tags.tag_exists(TagName("author", "old_name"))


def test_counts_leave_out_deleted_variants(library: Library, variants: VariantsService, admin: UserInfo) -> None:
    items = [library.add_media(colour, ("author:sample_artist",)).id for colour in ("red", "green", "blue")]
    variants.link(items[:2], EVERYTHING)

    library.deletions.delete_media(items[:1], admin, EVERYTHING)

    assert library.tags.media_count(TagName("author", "sample_artist")) == 2


@pytest.mark.parametrize("new_tag", ["category:sketch", "category:photo"], ids=["rename", "merge"])
def test_the_taggers_tags_stay_when_their_category_is_renamed_or_merged(library: Library, new_tag: str) -> None:
    item = library.add_media("red", ("beach",)).id
    library.give(item, "auto", "general:beach")
    told: list[tuple[str, list[int]]] = []
    library.media.add_listener(lambda event, item_ids: told.append((event, item_ids)))
    before = library.media.get_media(item).updated_at

    library.rename("category:artwork", new_tag)

    assert library.origins(item) == {"general:beach": "auto"}
    assert shared(library, item) == [new_tag]
    assert told == [("tags", [item])]
    assert library.media.get_media(item).updated_at > before


def test_a_deleted_category_takes_the_taggers_tags_with_it(library: Library) -> None:
    item = library.add_media("red", ("beach", "sea")).id
    library.give(item, "auto", "general:beach")

    library.media.replace_tag(TagName("category", "artwork"), None)

    assert library.origins(item) == {"general:sea": "user"}


def test_a_renamed_or_merged_author_is_that_of_all_variants(library: Library, variants: VariantsService) -> None:
    items = [library.add_media(colour, ("author:old_name", "author:sample_artist")).id for colour in ("red", "green")]
    variants.link(items, EVERYTHING)

    library.rename("author:old_name", "author:new_name")
    assert shared(library, items[1]) == ["author:new_name", "author:sample_artist", "category:artwork"]

    library.rename("author:new_name", "author:sample_artist")
    assert shared(library, items[0]) == shared(library, items[1]) == ["author:sample_artist", "category:artwork"]

    library.tag_admin.delete_tag(TagName("author", "sample_artist"), None)
    assert shared(library, items[1]) == ["category:artwork"]


@pytest.mark.parametrize(
    "first, second, namespaces",
    [
        (("author:one",), ("author:two",), ["author"]),
        (("author:one",), ("author:one", "author:two"), ["author"]),
        (("category:photo",), ("category:artwork",), ["category"]),
        (("author:one", "category:photo"), ("author:two", "category:artwork"), ["author", "category"]),
    ],
)
def test_media_that_differ_are_not_linked(
    library: Library, variants: VariantsService, first: tuple[str, ...], second: tuple[str, ...], namespaces: list[str]
) -> None:
    items = [library.add_media("red", first).id, library.add_media("green").id, library.add_media("blue", second).id]
    library.change(items[1], remove=("category:artwork",))
    before = [shared(library, item) for item in items]

    problem = raised_problem(lambda: variants.link(items, EVERYTHING))

    assert (problem.status, problem.code, problem.extra) == (409, "variants_differ", {"namespaces": namespaces})
    assert [shared(library, item) for item in items] == before
    assert variants.variants_of(media_id_of(library.database, items[0]), EVERYTHING) == [items[0]]


@pytest.mark.parametrize("filled_first", [True, False])
def test_the_one_without_gets_the_others(library: Library, variants: VariantsService, filled_first: bool) -> None:
    filled = library.add_media("red", ("author:sample_artist", "category:photo")).id
    empty, its_variant = (LibraryServices.add_media(library, colour).id for colour in ("green", "blue"))
    variants.link([empty, its_variant], EVERYTHING)

    variants.link([filled, empty] if filled_first else [empty, filled], EVERYTHING)

    for item in (filled, empty, its_variant):
        assert shared(library, item) == ["author:sample_artist", "category:photo"]
        assert "sample_artist" in folder_names(library, item)


def test_each_may_have_what_the_other_lacks(library: Library, variants: VariantsService) -> None:
    author = LibraryServices.add_media(library, "red", ("author:sample_artist",)).id
    category = library.add_media("green").id

    variants.link([author, category], EVERYTHING)

    assert shared(library, author) == shared(library, category) == ["author:sample_artist", "category:artwork"]


def test_one_taken_out_keeps_them_for_itself(library: Library, variants: VariantsService) -> None:
    stays, leaves = (library.add_media(colour, ("author:sample_artist",)).id for colour in ("red", "green"))
    variants.link([stays, leaves], EVERYTHING)
    variants.unlink(leaves, EVERYTHING)
    assert shared(library, leaves) == ["author:sample_artist", "category:artwork"]

    library.change(leaves, add=("category:photo",), remove=("author:sample_artist",))

    assert shared(library, stays) == ["author:sample_artist", "category:artwork"]
    assert shared(library, leaves) == ["category:photo"]


def test_merging_duplicates_joins_variants_that_differ(
    library: Library, variants: VariantsService, admin: UserInfo
) -> None:
    """Where linking is refused: what was chosen for the kept one counts for all it joins."""
    kept, its_variant = (library.add_media(colour, ("author:one",)).id for colour in ("red", "green"))
    duplicate = library.add_media("blue", ("author:two", "category:photo")).id
    left = library.add_media("yellow", ("author:two", "category:photo", "beach")).id
    library.give(left, "auto", "general:beach")
    variants.link([kept, its_variant], EVERYTHING)
    variants.link([duplicate, left], EVERYTHING)

    library.media.merge_duplicates(kept, [duplicate], {"category": TagName("category", "artwork")}, admin)

    assert variants.variants_of(media_id_of(library.database, kept), EVERYTHING) == [kept, its_variant, left]
    for item in (kept, its_variant, left):
        assert shared(library, item) == ["author:one", "author:two", "category:artwork"]
        assert "photo" not in folder_names(library, item)
    assert library.origins(left) == {}  # without the tagger's tag, learned in the other category


def test_a_merge_says_nothing_of_a_variants_own_tags(
    library: Library, variants: VariantsService, admin: UserInfo
) -> None:
    kept, its_variant = (library.add_media(colour, ("beach",)).id for colour in ("red", "green"))
    duplicate = library.add_media("blue", ("beach", "author:sample_artist")).id
    library.give(its_variant, "auto", "general:beach")
    variants.link([kept, its_variant], EVERYTHING)

    library.media.merge_duplicates(kept, [duplicate], {}, admin)

    assert shared(library, its_variant) == ["author:sample_artist", "category:artwork"]
    assert library.origins(its_variant) == {"general:beach": "auto"}


def test_links_one_whose_own_tags_do_not_fit_together(library: Library, variants: VariantsService) -> None:
    """Until an admin settles it, its tags cannot be completed; it gets the others' author all the same."""
    unsettled = library.add_media("red", ("swimming", "skiing")).id
    other = library.add_media("green", ("author:sample_artist",)).id
    library.imply("general:swimming", "season:summer")
    library.imply("general:skiing", "season:winter")

    variants.link([unsettled, other], EVERYTHING)

    assert shared(library, unsettled) == shared(library, other) == ["author:sample_artist", "category:artwork"]


def test_the_search_finds_every_variant_by_them(library: Library, variants: VariantsService) -> None:
    first, second = (library.add_media(colour).id for colour in ("red", "green"))
    variants.link([first, second], EVERYTHING)

    library.change(first, add=("author:sample_artist",))

    without_author = Restrictions([TagMatch("author", "sample_artist")])
    assert not library.media.is_visible(second, without_author)
    assert [item.id for item in library.media.tagging_items(TagName("category", "artwork"))] == [first, second]
    assert library.media.categories_of([second]) == {second: TagName("category", "artwork")}
