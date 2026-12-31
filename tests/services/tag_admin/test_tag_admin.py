# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Renaming, merging and deleting tags, with real files and the real worker."""

from collections.abc import Callable
from pathlib import Path, PurePosixPath

import pytest

from photobook_db.db import Database
from photobook_db.services.access import AccessService, Restrictions
from photobook_db.services.auth import AuthService, Role, UserLimits
from photobook_db.services.auto_tagging import AutoTaggingSettings
from photobook_db.services.media import MediaRecord
from photobook_db.services.jobs import JobInfo, JobKind, Relayout
from photobook_db.services.tag_admin import TagAdmin
from photobook_db.services.tags import TagName

from ...helpers import PASSWORD, raised_problem, restrict, user_tags, wait_for_job
from ..library_services import LibraryServices

pytestmark = pytest.mark.usefixtures("running_jobs")


class Library(LibraryServices):
    def __init__(self, database: Database, tmp_path: Path) -> None:
        super().__init__(database, tmp_path)
        self.access = AccessService(database, self.tags.namespace_names)
        relayout = Relayout(self.jobs, self.media)
        self.jobs.register(JobKind.RELAYOUT, relayout.run)
        self.auto_tagging = AutoTaggingSettings(database, self.settings, self.tags, self.access)
        self.tag_admin = TagAdmin(self.tags, self.media, self.access, self.storage, relayout, self.auto_tagging)
        self.auth = AuthService(database)
        self.admin = self.auth.create_user("admin_user", PASSWORD, Role.ADMIN)
        self.restricted_user = self.auth.create_user("restricted_user", PASSWORD, Role.USER)

    def rename(self, old_tag: str, new_tag: str) -> tuple[TagName, JobInfo | None]:
        return self.tag_admin.rename_tag(TagName(*old_tag.split(":")), new_tag, self.admin.id)

    def delete(self, tag: str) -> JobInfo | None:
        return self.tag_admin.delete_tag(TagName(*tag.split(":")), self.admin.id)

    def restricted_tags(self) -> list[str]:
        return list(self.access.limits(self.restricted_user.id).restricted_tags)

    def tags_of(self, image: MediaRecord) -> list[str]:
        return user_tags(self.media.get_media(image.id).tags)

    def folder_of(self, image: MediaRecord) -> str:
        return str(PurePosixPath(self.media.get_media(image.id).storage_path).parent)

    def exists(self, tag: str) -> bool:
        return self.tags.tag_exists(TagName(*tag.split(":")))

    def wait_for(self, job: JobInfo | None) -> JobInfo:
        assert job is not None
        return wait_for_job(self.jobs, job.id)


def test_renames_a_tag_on_every_item(library: Library) -> None:
    images = [library.add_media(colour, ("sunset",)) for colour in ("red", "green")]

    new_tag, job = library.rename("general:sunset", "Golden Hour")

    assert (str(new_tag), job) == ("general:golden_hour", None)  # general forms no folder: nothing moves
    assert [library.tags_of(image) for image in images] == [["general:golden_hour"]] * 2
    assert not library.exists("general:sunset")


def test_merges_into_an_existing_tag(library: Library) -> None:
    both = library.add_media("red", ("sea", "ocean"))
    one = library.add_media("green", ("sea",))

    library.rename("general:sea", "ocean")

    assert library.tags_of(both) == library.tags_of(one) == ["general:ocean"]
    assert not library.exists("general:sea")


def test_renaming_a_folder_tag_moves_the_files(library: Library) -> None:
    image = library.add_media("red", ("category:photo", "author:anon_one"))

    _new_tag, job = library.rename("author:anon_one", "author:anon_two")

    assert library.wait_for(job).result == {"moved": 1, "unchanged": 0, "failed": []}
    assert library.folder_of(image) == "photo/anon_two/2024"
    assert (library.library_dir / library.media.get_media(image.id).storage_path).is_file()


@pytest.mark.parametrize(
    ("old_tag", "new_tag"),
    [
        ("general:painting", "category:artwork"),
        ("general:painting", "album:painting"),
        ("character:hero", "copyright:hero"),
        ("copyright:studio_a", "general:studio_a"),
        ("general:painting", "meta:painting"),
    ],
)
def test_a_tag_stays_in_its_namespace(library: Library, old_tag: str, new_tag: str) -> None:
    image = library.add_media("red", ("category:photo", "painting", "character:hero@studio_a", "character:hero"))
    before = library.tags_of(image), library.exists(new_tag)

    problem = raised_problem(lambda: library.rename(old_tag, new_tag))

    assert (problem.status, problem.code) == (422, "invalid_tag")
    assert "A tag stays in its namespace" in problem.detail
    assert (library.tags_of(image), library.exists(new_tag)) == before
    assert library.exists(old_tag)


@pytest.mark.parametrize(
    ("new_name", "categories"), [("sketch", ["sketch", "artwork"]), ("artwork", ["artwork"])], ids=["rename", "merge"]
)
def test_a_renamed_or_merged_category_is_that_of_its_items(
    library: Library, new_name: str, categories: list[str]
) -> None:
    """A renamed one keeps its place among the categories."""
    image, other = library.add_media("red", ("category:photo", "beach")), library.add_media("blue")

    _new_tag, job = library.rename("category:photo", f"category:{new_name}")

    library.wait_for(job)
    assert library.tags_of(image) == [f"category:{new_name}", "general:beach"]
    assert library.tags_of(other) == []
    assert library.folder_of(image) == f"{new_name}/_unknown/2024"
    assert library.tags.fixed_values()["category"] == categories


def test_a_deleted_category_leaves_its_items_without_one(library: Library) -> None:
    image = library.add_media("red", ("category:photo", "beach"))

    library.wait_for(library.delete("category:photo"))

    assert library.tags_of(image) == ["general:beach"]
    assert library.tags.fixed_values()["category"] == ["artwork"]
    assert raised_problem(lambda: library.media.replace_tag(TagName("category", "photo"), None)).status == 404


def test_tag_without_media_is_renamed_too(library: Library) -> None:
    image = library.add_media("red", ("sunset",))
    library.media.change_tags(image.id, add_tags=[], remove_tags=["sunset"], restrictions=Restrictions([]))

    assert library.rename("general:sunset", "dusk") == (TagName("general", "dusk"), None)
    assert library.exists("general:dusk") and not library.exists("general:sunset")


def test_renaming_to_the_same_tag_changes_nothing(library: Library) -> None:
    image = library.add_media("red", ("sunset",))

    assert library.rename("general:sunset", "Sunset") == (TagName("general", "sunset"), None)
    assert library.tags_of(image) == ["general:sunset"]


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda library: library.rename("general:sunset", "sunset"), id="unknown_tag_is_not_found-sunset"),
        pytest.param(lambda library: library.rename("general:sunset", "dusk"), id="unknown_tag_is_not_found-dusk"),
        pytest.param(lambda library: library.delete("general:sunset"), id="deleting_an_unknown_tag_is_not_found"),
    ],
)
def test_unknown_tag_is_not_found(library: Library, change: Callable[[Library], object]) -> None:
    assert raised_problem(lambda: change(library)).status == 404


def test_invalid_new_tag_changes_nothing(library: Library) -> None:
    image = library.add_media("red", ("rating:private",))

    problem = raised_problem(lambda: library.rename("rating:private", "rating:a|b"))

    assert problem.code == "invalid_tag"
    assert library.tags_of(image) == ["rating:private"]


@pytest.mark.parametrize(
    "change",
    [
        *(pytest.param(lambda library, old=old, new=new: library.rename(old, new),
                       id=f"the_servers_own_tags_are_not_renamed-{old}-{new}")
          for old, new in [("meta:jpeg", "meta:png"), ("meta:jpeg", "general:jpeg")]),
        pytest.param(lambda library: library.delete("meta:jpeg"), id="the_servers_own_tags_are_not_deleted"),
    ],
)
def test_the_servers_own_tags_are_not_changed(library: Library, change: Callable[[Library], object]) -> None:
    image = library.add_media("red", ("sunset",))
    before = [str(tag) for tag in library.media.get_media(image.id).tags]

    problem = raised_problem(lambda: change(library))

    assert (problem.status, problem.code) == (422, "namespace_read_only")
    assert [str(tag) for tag in library.media.get_media(image.id).tags] == before


def test_deletes_a_tag_from_every_item(library: Library) -> None:
    images = [library.add_media(colour, ("sunset", "beach")) for colour in ("red", "green")]

    assert library.delete("general:sunset") is None
    assert [library.tags_of(image) for image in images] == [["general:beach"]] * 2
    assert not library.exists("general:sunset")


def test_deleting_a_folder_tag_moves_the_files(library: Library) -> None:
    image = library.add_media("red", ("category:photo", "author:anon_one"))

    library.wait_for(library.delete("author:anon_one"))

    assert library.folder_of(image) == "photo/_unknown/2024"


def test_restrictions_follow_a_rename(library: Library) -> None:
    restrict(library, library.restricted_user.id, ["rating:private", "character:*"])
    image = library.add_media("red", ("rating:private",))

    library.rename("rating:private", "rating:secret")

    assert library.access.limits(library.restricted_user.id) == UserLimits(("character:*",), "public")
    restricted_user_restrictions = library.access.restrictions_for(library.restricted_user)
    assert not library.media.is_visible(image.id, restricted_user_restrictions)


def test_removing_a_namespace_takes_its_tags_and_their_terms(library: Library) -> None:
    library.tags.create_namespace("weather", single_value=False)
    image = library.add_media("red", ("weather:sunny", "beach"))
    restrict(library, library.restricted_user.id, ["weather:*", "general:draft"])

    library.tag_admin.delete_namespace("weather")

    assert "weather" not in library.tags.namespace_names()
    assert library.tags_of(image) == ["general:beach"]
    assert library.restricted_tags() == ["general:draft"]


# Built in; in the path template
@pytest.mark.parametrize(("name", "restricted"), [("album", "album:trip"), ("author", "author:*")])
def test_namespaces_that_cannot_go_change_nothing(library: Library, name: str, restricted: str) -> None:
    library.add_media("red", ("album:trip",))
    restrict(library, library.restricted_user.id, [restricted])

    problem = raised_problem(lambda: library.tag_admin.delete_namespace(name))

    assert (problem.status, problem.code) == (409, "namespace_in_use")
    assert library.restricted_tags() == [restricted]


def test_restrictions_lose_a_deleted_tag(library: Library) -> None:
    restrict(library, library.restricted_user.id, ["general:draft", "character:*"])
    image = library.add_media("red", ("general:draft",))

    library.delete("general:draft")

    assert library.restricted_tags() == ["character:*"]
    assert library.media.is_visible(image.id, library.access.restrictions_for(library.restricted_user))


def test_unknown_tag_leaves_the_lists_alone(library: Library) -> None:
    restrict(library, library.restricted_user.id, ["general:nobody_has_it"])

    raised_problem(lambda: library.delete("general:nobody_has_it"))

    assert library.restricted_tags() == ["general:nobody_has_it"]


def rename_hero(library: Library, old_tag: str, new_tag: str) -> None:
    library.tag_admin.rename_tag(library.tags.parse_tag(old_tag), new_tag, library.admin.id)


def test_a_restriction_without_owner_keeps_blocking_the_namesakes_of_a_renamed_tag(library: Library) -> None:
    restrict(library, library.restricted_user.id, ["character:hero"])
    renamed = library.add_media("red", ("character:hero",))
    namesake = library.add_media("green", ("character:hero@studio_a",))

    rename_hero(library, "character:hero", "character:villain")

    assert library.restricted_tags() == ["character:hero", "character:villain"]
    restrictions = library.access.restrictions_for(library.restricted_user)
    assert not library.media.is_visible(renamed.id, restrictions)
    assert not library.media.is_visible(namesake.id, restrictions)


def test_a_restriction_without_owner_keeps_blocking_when_an_owned_namesake_is_renamed(library: Library) -> None:
    restrict(library, library.restricted_user.id, ["character:hero"])
    renamed = library.add_media("red", ("character:hero@studio_a",))
    namesake = library.add_media("green", ("character:hero",))

    rename_hero(library, "character:hero@studio_a", "character:villain@studio_a")

    restrictions = library.access.restrictions_for(library.restricted_user)
    assert "character:hero" in library.restricted_tags()
    assert not library.media.is_visible(renamed.id, restrictions)
    assert not library.media.is_visible(namesake.id, restrictions)


def test_a_restriction_without_owner_stays_when_an_owned_namesake_is_deleted(library: Library) -> None:
    restrict(library, library.restricted_user.id, ["character:hero"])
    library.add_media("red", ("character:hero@studio_a",))
    namesake = library.add_media("green", ("character:hero",))

    library.tag_admin.delete_tag(library.tags.parse_tag("character:hero@studio_a"), library.admin.id)

    assert library.restricted_tags() == ["character:hero"]
    assert not library.media.is_visible(namesake.id, library.access.restrictions_for(library.restricted_user))


def test_a_restriction_holds_with_the_longest_names(library: Library) -> None:
    name, owner = "h" * 100, "s" * 100
    restrict(library, library.restricted_user.id, [f"character:{name}@studio_a"])
    image = library.add_media("red", (f"character:{name}@studio_a",))

    library.rename("copyright:studio_a", f"copyright:{owner}")

    renamed = [f"character:{name}@{owner}"]
    assert library.restricted_tags() == renamed
    assert library.access.checked_terms(renamed, "body.restricted_tags") == renamed  # as when an admin saves the user
    assert not library.media.is_visible(image.id, library.access.restrictions_for(library.restricted_user))


def test_an_owner_given_to_a_restricted_tag_leaves_the_restriction(library: Library) -> None:
    restrict(library, library.restricted_user.id, ["character:hero"])
    library.add_media("red", ("character:hero",))

    rename_hero(library, "character:hero", "character:hero@studio_a")

    assert library.restricted_tags() == ["character:hero"]


def test_deleting_one_owners_tag_keeps_a_restriction_on_the_name(library: Library) -> None:
    restrict(library, library.restricted_user.id, ["character:hero", "character:hero@studio_a"])
    library.add_media("red", ("character:hero@studio_a",))
    library.add_media("green", ("character:hero@studio_b",))

    library.tag_admin.delete_tag(library.tags.parse_tag("character:hero@studio_a"), library.admin.id)

    assert library.restricted_tags() == ["character:hero"]


def test_an_owner_set_for_a_tag_reaches_every_item_and_merges(library: Library) -> None:
    plain = library.add_media("red", ("character:hero",))
    owned = library.add_media("blue", ("character:hero@studio_a",))

    library.tag_admin.set_owner(TagName("character", "hero"), "studio_a", library.admin.id)

    for image in (plain, owned):
        assert library.tags_of(image) == ["character:hero@studio_a", "copyright:studio_a"]
    assert not library.exists("character:hero")


def test_an_owner_taken_from_a_tag_leaves_its_items(library: Library) -> None:
    image = library.add_media("red", ("character:hero@studio_a",))

    library.tag_admin.set_owner(TagName("character", "hero", "studio_a"), None, library.admin.id)

    assert library.tags_of(image) == ["character:hero"]
    assert library.tags.owned_tags("studio_a") == []


def test_a_renamed_owner_takes_its_tags_along_and_merges_them(library: Library) -> None:
    restrict(library, library.restricted_user.id, ["character:hero@studio_a", "copyright:studio_a"])
    hero = library.add_media("red", ("character:hero@studio_a",))
    kid = library.add_media("blue", ("kid@studio_a",))
    other = library.add_media("green", ("character:hero@studio_b",))

    library.rename("copyright:studio_a", "copyright:studio_b")

    assert library.tags_of(hero) == library.tags_of(other) == ["character:hero@studio_b", "copyright:studio_b"]
    assert library.tags_of(kid) == ["copyright:studio_b", "general:kid@studio_b"]
    assert not library.exists("copyright:studio_a")
    assert library.restricted_tags() == [
        "character:hero@studio_b", "copyright:studio_b"
    ]


def test_a_deleted_owners_tags_stay_without_owner_and_its_restriction_blocks_them(library: Library) -> None:
    restrict(library, library.restricted_user.id, ["copyright:studio_a"])
    hero = library.add_media("red", ("character:hero@studio_a",))
    kid = library.add_media("blue", ("kid@studio_a",))
    namesake = library.add_media("green", ("character:hero",))

    library.delete("copyright:studio_a")

    assert library.tags_of(hero) == library.tags_of(namesake) == ["character:hero"]
    assert library.tags_of(kid) == ["general:kid"]
    assert not library.exists("copyright:studio_a")
    # Never more visible than before: the owner's restriction names the tags it owned, which blocks the namesake too
    assert library.restricted_tags() == ["character:hero", "general:kid"]
    restrictions = library.access.restrictions_for(library.restricted_user)
    assert not any(library.media.is_visible(image.id, restrictions) for image in (hero, kid, namesake))


class Crash(Exception):
    pass


def crash_after_the_first_media_change(library: Library, monkeypatch: pytest.MonkeyPatch) -> None:
    """As if the server stopped right after the first tag changed on the media."""
    replace_tag = library.media.replace_tag

    def replace_once(*args: object) -> list[int]:
        monkeypatch.setattr(library.media, "replace_tag", replace_tag)
        replace_tag(*args)
        raise Crash

    monkeypatch.setattr(library.media, "replace_tag", replace_once)


def visible_to_restricted_user(library: Library, image: MediaRecord) -> bool:
    return library.media.is_visible(image.id, library.access.restrictions_for(library.restricted_user))


# The owner's restriction is rewritten before any item changes: never visible in between, and done again in full
def test_a_deleted_owners_restriction_holds_through_a_crash(library: Library, monkeypatch: pytest.MonkeyPatch) -> None:
    restrict(library, library.restricted_user.id, ["copyright:studio_a"])
    hero = library.add_media("red", ("character:hero@studio_a",))
    crash_after_the_first_media_change(library, monkeypatch)

    with pytest.raises(Crash):
        library.delete("copyright:studio_a")
    assert not visible_to_restricted_user(library, hero)

    library.delete("copyright:studio_a")
    assert not visible_to_restricted_user(library, hero)


def test_a_renamed_owners_restriction_holds_through_a_crash(library: Library, monkeypatch: pytest.MonkeyPatch) -> None:
    restrict(library, library.restricted_user.id, ["copyright:studio_a"])
    hero = library.add_media("red", ("character:hero@studio_a",))
    crash_after_the_first_media_change(library, monkeypatch)

    with pytest.raises(Crash):
        library.rename("copyright:studio_a", "copyright:studio_b")
    assert not visible_to_restricted_user(library, hero)

    library.rename("copyright:studio_a", "copyright:studio_b")
    assert not visible_to_restricted_user(library, hero)
    assert library.restricted_tags() == ["copyright:studio_b"]


def test_an_owner_can_be_made_before_any_tag_has_it(library: Library) -> None:
    library.tag_admin.create_tag("copyright:Studio C")

    assert library.exists("copyright:studio_c")


def add_implication(library: Library, tag: str, implied: str) -> JobInfo | None:
    return library.tag_admin.add_implication(library.tags.parse_tag(tag), implied, library.admin.id)


def test_a_new_implication_reaches_the_items_that_have_the_tag(library: Library) -> None:
    images = [library.add_media(colour, ("house",)) for colour in ("red", "blue")]

    job = add_implication(library, "house", "building")

    assert job is None  # nothing in the path template changed
    for image in images:
        assert library.tags_of(image) == ["general:building", "general:house"]
    later = library.add_media("green", ("house",))
    assert library.tags_of(later) == ["general:building", "general:house"]


def test_an_implied_folder_tag_moves_the_files(library: Library) -> None:
    library.tags.create_namespace("form", single_value=True)
    library.storage.set_path_template("{form}/{author}/{year}")
    image = library.add_media("red", ("form:photo", "painting"))

    job = add_implication(library, "painting", "form:artwork")

    assert library.wait_for(job).result == {"moved": 1, "unchanged": 0, "failed": []}
    assert library.folder_of(image) == "artwork/_unknown/2024"


def test_a_removed_implication_leaves_the_items_their_tags(library: Library) -> None:
    image = library.add_media("red", ("house",))
    add_implication(library, "house", "building")

    library.tag_admin.remove_implication(TagName("general", "house"), TagName("general", "building"))

    assert library.tags_of(image) == ["general:building", "general:house"]
    assert library.tags_of(library.add_media("blue", ("house",))) == ["general:house"]
    problem = raised_problem(
        lambda: library.tag_admin.remove_implication(TagName("general", "house"), TagName("general", "building"))
    )
    assert problem.status == 404


@pytest.mark.parametrize(
    ("implications", "tag", "implied", "detail"),
    [
        pytest.param([], "house", "house", "a tag cannot imply itself", id="itself"),
        pytest.param([("house", "building")], "building", "house", "a tag cannot imply itself", id="a_cycle"),
        pytest.param(
            [("house", "building"), ("building", "structure")], "structure", "house", "cannot imply itself",
            id="a_longer_cycle",
        ),
        pytest.param([], "house", "author:sample_artist", "neither imply nor are implied", id="an_author"),
        pytest.param([], "house", "category:photo", "neither imply nor are implied", id="a_category"),
        pytest.param([], "category:photo", "house", "neither imply nor are implied", id="of_a_category"),
        pytest.param([], "house", "album:trip", "neither imply nor are implied", id="an_album"),
        pytest.param([], "house", "copyright:sample_studio", "neither imply nor are implied", id="an_owner"),
        pytest.param([], "house", "meta:video", "neither imply nor are implied", id="a_meta_tag"),
        pytest.param([], "house", "rating:secret", "rating is one of", id="an_unknown_rating"),
        pytest.param(
            [("house", "form:photo")], "house", "form:artwork", "two values of form", id="two_values"
        ),
        pytest.param(
            [("house", "building"), ("building", "form:photo")], "house", "form:artwork",
            "two values of form", id="two_values_through_another_tag",
        ),
    ],
)
def test_refuses_an_implication_that_cannot_hold(
    library: Library, implications: list[tuple[str, str]], tag: str, implied: str, detail: str
) -> None:
    library.tags.create_namespace("form", single_value=True)
    library.add_media("red", ("house", "building", "structure", "category:photo"))
    for implying, implied_tag in implications:
        add_implication(library, implying, implied_tag)
    before = library.tags.implications()

    problem = raised_problem(lambda: add_implication(library, tag, implied))

    assert (problem.status, problem.code) == (422, "invalid_implication")
    assert detail in problem.detail
    assert library.tags.implications() == before


def test_refuses_an_implication_that_gives_an_item_two_values(library: Library) -> None:
    library.tags.create_namespace("form", single_value=True)
    image = library.add_media("red", ("sketch", "snapshot"))
    add_implication(library, "sketch", "form:artwork")

    problem = raised_problem(lambda: add_implication(library, "snapshot", "form:photo"))

    assert (problem.status, problem.code) == (422, "invalid_implication")
    assert "Some items with general:snapshot would get two values of form" in problem.detail
    assert TagName("general", "snapshot") not in library.tags.implications()
    assert library.tags_of(image) == ["form:artwork", "general:sketch", "general:snapshot"]


def create_tags(library: Library, *tags: str) -> None:
    for tag in tags:
        library.tag_admin.create_tag(tag)


def implications(library: Library) -> dict[str, list[str]]:
    return {str(tag): [str(implied) for implied in found] for tag, found in library.tags.implications().items()}


def test_implications_follow_a_renamed_tag(library: Library) -> None:
    create_tags(library, "house", "cottage")
    add_implication(library, "house", "building")
    add_implication(library, "cottage", "house")

    library.rename("general:house", "home")

    assert implications(library) == {"general:home": ["general:building"], "general:cottage": ["general:home"]}
    later = library.add_media("red", ("cottage",))
    assert library.tags_of(later) == ["general:building", "general:cottage", "general:home"]


def test_a_merge_unites_the_implications_and_applies_them_to_both_tags_items(library: Library) -> None:
    sea = library.add_media("red", ("sea",))
    ocean = library.add_media("blue", ("ocean",))
    add_implication(library, "sea", "water")
    add_implication(library, "ocean", "salt")

    library.rename("general:sea", "ocean")

    assert implications(library) == {"general:ocean": ["general:water", "general:salt"]}  # in the order added
    assert library.tags_of(sea) == library.tags_of(ocean) == ["general:ocean", "general:salt", "general:water"]


def test_a_merge_drops_an_implication_that_would_close_a_cycle(library: Library) -> None:
    create_tags(library, "ocean", "sea")
    add_implication(library, "ocean", "coast")
    add_implication(library, "coast", "sea")

    library.rename("general:sea", "ocean")

    assert implications(library) == {"general:ocean": ["general:coast"]}


def test_a_merge_that_would_imply_two_values_keeps_the_merged_tags_own(library: Library) -> None:
    library.tags.create_namespace("form", single_value=True)
    library.storage.set_path_template("{form}/{author}/{year}")
    image = library.add_media("red", ("sketch",))
    create_tags(library, "snapshot")
    add_implication(library, "sketch", "form:artwork")
    add_implication(library, "sketch", "pencil")
    add_implication(library, "snapshot", "form:photo")

    _new_tag, job = library.rename("general:sketch", "snapshot")

    assert implications(library) == {"general:snapshot": ["form:photo"]}
    assert library.tags_of(image) == ["form:photo", "general:pencil", "general:snapshot"]  # pencil: kept as tag
    library.wait_for(job)
    assert library.folder_of(image) == "photo/_unknown/2024"


def test_a_merge_drops_another_tags_implication_that_would_clash_on_an_item(library: Library) -> None:
    library.tags.create_namespace("form", single_value=True)
    image = library.add_media("red", ("sketch", "drawing"))
    create_tags(library, "snapshot")
    add_implication(library, "snapshot", "form:photo")
    add_implication(library, "drawing", "form:artwork")

    library.rename("general:sketch", "snapshot")

    assert implications(library) == {"general:snapshot": ["form:photo"]}
    assert library.tags_of(image) == ["form:photo", "general:drawing", "general:snapshot"]


def test_implications_follow_the_tags_of_a_renamed_owner(library: Library) -> None:
    library.add_media("red", ("character:hero@studio_a",))
    add_implication(library, "character:hero@studio_a", "cape")

    library.rename("copyright:studio_a", "copyright:studio_b")

    assert implications(library) == {"character:hero@studio_b": ["general:cape"]}


def test_deleting_a_tag_deletes_its_implications_both_ways(library: Library) -> None:
    image = library.add_media("red", ("cottage",))
    create_tags(library, "house")
    add_implication(library, "house", "building")
    add_implication(library, "cottage", "house")

    library.delete("general:house")

    assert implications(library) == {}
    assert library.tags_of(image) == ["general:building", "general:cottage"]


def test_removing_a_namespace_takes_the_implications_of_its_tags(library: Library) -> None:
    library.tags.create_namespace("place", single_value=False)
    image = library.add_media("red", ("cottage",))
    add_implication(library, "cottage", "place:countryside")

    library.tag_admin.delete_namespace("place")

    assert implications(library) == {}
    assert library.tags_of(image) == ["general:cottage"]


def test_a_merge_preview_changes_nothing(library: Library) -> None:
    library.tags.create_namespace("form", single_value=True)
    image = library.add_media("red", ("sketch", "drawing"))
    create_tags(library, "snapshot")
    add_implication(library, "snapshot", "form:photo")
    add_implication(library, "drawing", "form:artwork")
    sketch = TagName("general", "sketch")

    preview = library.tag_admin.merge_preview(sketch, "general:snapshot")

    assert preview is not None
    assert (preview.old_media_count, preview.new_media_count, preview.implied) == (1, 0, [TagName("form", "photo")])
    assert preview.dropped_of_others == [(TagName("general", "drawing"), TagName("form", "artwork"))]
    assert implications(library) == {"general:snapshot": ["form:photo"], "general:drawing": ["form:artwork"]}
    assert library.tags_of(image) == ["form:artwork", "general:drawing", "general:sketch"]
    assert library.tag_admin.merge_preview(sketch, "general:new_name") is None  # a rename merges nothing
    assert library.tag_admin.merge_preview(sketch, "general:sketch") is None
