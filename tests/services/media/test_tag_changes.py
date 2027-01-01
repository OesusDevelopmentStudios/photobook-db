# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Changing the tags of images, with real files: a change to a folder-forming tag moves the file."""

import logging
import threading
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import and_, select, update

from photobook_db.db.models import Album, MediaItem, Namespace, Tag, album_media, item_tag
from photobook_db.services.access import Restrictions
from photobook_db.services.search import TagMatch
from photobook_db.services.media import MediaRecord
from photobook_db.services.tags import TagName
from photobook_db.utils.time import utc_now

from ...helpers import album_link, raised_problem, recorded_queries, user_tags
from ..library_services import LibraryServices

NO_RESTRICTIONS = Restrictions([])


class Library(LibraryServices):

    def change_tags(self, item_id: int, add_tags: list[str], remove_tags: list[str]) -> MediaRecord:
        return self.media.change_tags(item_id, add_tags, remove_tags, NO_RESTRICTIONS)

    def change_tags_of_many(self, item_ids: list[int], add_tags: list[str], remove_tags: list[str]) -> list[int]:
        return self.media.change_tags_of_many(item_ids, add_tags, remove_tags, NO_RESTRICTIONS)

    def folder_of(self, record: MediaRecord) -> str:
        return str(Path(record.storage_path).parent)

    def file_exists(self, record: MediaRecord) -> bool:
        return (self.library_dir / record.storage_path).is_file()

    def added_at(self, item_id: int, tag: str) -> datetime | None:
        return self.added_times(tag).get(item_id)

    def added_times(self, tag: str) -> dict[int, datetime]:
        namespace, name = tag.split(":")
        in_album = (
            select(MediaItem.id, album_media.c.added_at)
            .join(album_media, album_media.c.media_id == MediaItem.media_id)
            .join(Album, Album.id == album_media.c.album_id)
            .where(Album.tag == name)
        )
        tagged = (
            select(item_tag.c.item_id, item_tag.c.added_at)
            .join(Tag, Tag.id == item_tag.c.tag_id)
            .join(Namespace, Namespace.id == Tag.namespace_id)
            .where(Namespace.name == namespace, Tag.name == name)
        )
        with self.database.session() as session:
            return dict(session.execute(in_album if namespace == "album" else tagged).all())

    def backdate(self, item_id: int, tag: str, when: datetime) -> None:
        """As if the image had got the tag at `when`."""
        namespace, name = tag.split(":")
        tag_id = select(Tag.id).join(Namespace).where(Namespace.name == namespace, Tag.name == name)
        is_link = and_(item_tag.c.item_id == item_id, item_tag.c.tag_id == tag_id.scalar_subquery())
        with self.database.session() as session:
            if namespace == "album":
                session.execute(update(album_media).where(album_link(name, item_id)).values(added_at=when))
            else:
                session.execute(update(item_tag).where(is_link).values(added_at=when))
            session.commit()


def tag_texts(record: MediaRecord) -> list[str]:
    return user_tags(record.tags)


def test_adds_and_removes_tags(library: Library) -> None:
    image = library.add_media("red", ("category:photo", "summer", "beach"))

    changed = library.change_tags(
        image.id, add_tags=["Sunset Sky", "author:sample_artist"], remove_tags=["beach"]
    )

    assert tag_texts(changed) == ["author:sample_artist", "category:photo", "general:summer", "general:sunset_sky"]
    assert changed.updated_at >= image.updated_at


def test_removing_many_tags_reads_the_namespaces_once(library: Library) -> None:
    image = library.add_media("red", ("summer",))

    with recorded_queries() as for_one:
        library.change_tags(image.id, add_tags=[], remove_tags=["character:hero@sample_studio"])
    with recorded_queries() as for_many:
        library.change_tags(
            image.id, add_tags=[], remove_tags=[f"character:hero_{number}@sample_studio" for number in range(50)]
        )

    assert for_one and len(for_many) == len(for_one)


@pytest.mark.parametrize("change", [{"add_tags": ["meta:video"]}, {"remove_tags": ["meta:jpeg"]}])
def test_meta_tags_are_neither_added_nor_removed(library: Library, change: dict[str, list[str]]) -> None:
    image = library.add_media("red", ("summer",))
    before = [str(tag) for tag in library.media.get_media(image.id).tags]

    problem = raised_problem(lambda: library.change_tags(image.id, **({"add_tags": [], "remove_tags": []} | change)))

    assert (problem.status, problem.code) == (422, "tag_read_only")
    assert [str(tag) for tag in library.media.get_media(image.id).tags] == before


def test_removing_a_tag_the_item_lacks_changes_nothing(library: Library) -> None:
    image = library.add_media("red", ("summer",))

    unchanged = library.change_tags(image.id, add_tags=[], remove_tags=["winter"])

    assert unchanged == image  # not even updated_at


def test_tag_both_added_and_removed_stays(library: Library) -> None:
    image = library.add_media("red", ("summer",))

    changed = library.change_tags(image.id, add_tags=["summer"], remove_tags=["summer"])

    assert tag_texts(changed) == ["general:summer"]


def test_new_tag_in_a_single_value_namespace_replaces_the_old_one(library: Library) -> None:
    image = library.add_media("red", ("category:photo",))

    changed = library.change_tags(image.id, add_tags=["category:artwork"], remove_tags=[])

    assert tag_texts(changed) == ["category:artwork"]


def test_moves_the_file_when_its_folder_changes(library: Library) -> None:
    image = library.add_media("red", ("category:photo",))
    assert library.folder_of(image) == "photo/_unknown/2024"

    changed = library.change_tags(
        image.id, add_tags=["category:artwork", "author:sample_artist"], remove_tags=[]
    )

    assert library.folder_of(changed) == "artwork/sample_artist/2024"
    assert Path(changed.storage_path).name == Path(image.storage_path).name
    assert library.file_exists(changed)
    assert not (library.library_dir / "photo").exists()


# The relayout job and a tag change may both move one file; the second finds it in place, not renamed beside itself
def test_a_file_moved_twice_at_once_moves_once(library: Library, monkeypatch: pytest.MonkeyPatch) -> None:
    image = library.add_media("red", ("category:photo",))
    monkeypatch.setattr(library.media, "move_files_to_layout", lambda item_ids: None)
    library.change_tags(image.id, add_tags=["category:artwork"], remove_tags=[])
    get_media = library.media.get_media
    other_move = threading.Thread(target=library.media.move_file_to_layout, args=(image.id,))

    def read_while_the_other_moves(item_id: int) -> MediaRecord:
        record = get_media(item_id)
        if not other_move.is_alive() and other_move.ident is None:
            other_move.start()
            other_move.join(timeout=0.5)  # waits for this move to end, unless the two overlap
        return record

    monkeypatch.setattr(library.media, "get_media", read_while_the_other_moves)
    library.media.move_file_to_layout(image.id)
    other_move.join()

    moved = get_media(image.id)
    assert library.folder_of(moved) == "artwork/_unknown/2024"
    assert Path(moved.storage_path).name == Path(image.storage_path).name
    assert library.file_exists(moved)


def test_keeps_the_file_when_the_folder_stays(library: Library) -> None:
    image = library.add_media("red", ("category:photo",))

    changed = library.change_tags(image.id, add_tags=["summer"], remove_tags=[])

    assert changed.storage_path == image.storage_path


def test_file_name_taken_in_the_new_folder_gets_a_number(library: Library) -> None:
    image = library.add_media("red", ("category:photo",))
    occupied = library.library_dir / "artwork/_unknown/2024" / Path(image.storage_path).name
    occupied.parent.mkdir(parents=True)
    occupied.write_bytes(b"another file")

    changed = library.change_tags(image.id, add_tags=["category:artwork"], remove_tags=[])

    assert changed.storage_path.endswith("_2.jpg")
    assert occupied.read_bytes() == b"another file"


def test_invalid_tag_changes_nothing(library: Library) -> None:
    image = library.add_media("red", ("summer",))

    problem = raised_problem(lambda: library.change_tags(image.id, add_tags=["ok", "a|b"], remove_tags=[]))

    assert (problem.status, problem.code) == (422, "invalid_tag")
    assert library.media.get_media(image.id) == image


def test_unknown_item_is_not_found(library: Library) -> None:
    assert raised_problem(lambda: library.change_tags(999, add_tags=["summer"], remove_tags=[])).status == 404


def test_failed_move_keeps_the_tags_and_the_file_where_recorded(
    library: Library, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    image = library.add_media("red", ("category:photo",))

    def disk_unavailable(*_arguments: object) -> None:
        raise OSError("disk unavailable")

    monkeypatch.setattr(library.storage, "move_media_file", disk_unavailable)
    with caplog.at_level(logging.ERROR):
        changed = library.change_tags(image.id, add_tags=["category:artwork"], remove_tags=[])

    assert tag_texts(changed) == ["category:artwork"]
    assert changed.storage_path == image.storage_path
    assert library.file_exists(changed)
    assert "Could not move the file" in caplog.text


def test_changes_many_items_and_moves_their_files(library: Library) -> None:
    images = [library.add_media(colour, ("category:photo",)) for colour in ("red", "green", "blue")]

    changed_ids = library.change_tags_of_many(
        [image.id for image in images], add_tags=["author:sample_artist", "album:trip"], remove_tags=[]
    )

    assert changed_ids == [image.id for image in images]
    for record in library.media.get_media_list([image.id for image in images]):
        assert tag_texts(record) == ["album:trip", "author:sample_artist", "category:photo"]
        assert library.folder_of(record) == "photo/sample_artist/2024"
        assert library.file_exists(record)


def test_unknown_id_changes_none_of_the_items(library: Library) -> None:
    image = library.add_media("red", ("summer",))

    problem = raised_problem(
        lambda: library.change_tags_of_many([image.id, 999], add_tags=["album:trip"], remove_tags=[])
    )

    assert (problem.status, problem.detail) == (404, "One of the photos or videos does not exist.")
    assert library.media.get_media(image.id) == image


def test_repeated_ids_count_once(library: Library) -> None:
    image = library.add_media("red", ())

    assert library.change_tags_of_many([image.id, image.id], add_tags=["summer"], remove_tags=[]) == [image.id]


def test_items_that_already_have_the_tag_are_not_touched(library: Library) -> None:
    tagged = library.add_media("red", ("summer",))
    untagged = library.add_media("green", ())

    library.change_tags_of_many([tagged.id, untagged.id], add_tags=["summer"], remove_tags=[])

    assert library.media.get_media(tagged.id).updated_at == tagged.updated_at
    assert tag_texts(library.media.get_media(untagged.id)) == ["general:summer"]


LONG_AGO = datetime(2025, 1, 1, 12, 0)


def test_a_tag_gets_the_time_it_was_added(library: Library) -> None:
    image = library.add_media("red", ("album:trip",))
    before = utc_now()

    library.change_tags(image.id, add_tags=["album:summer"], remove_tags=[])

    added = library.added_at(image.id, "album:summer")
    assert added is not None and added >= before


def test_other_changes_keep_the_time_a_tag_was_added(library: Library) -> None:
    image = library.add_media("red", ("album:trip",))
    library.backdate(image.id, "album:trip", LONG_AGO)

    library.change_tags(image.id, add_tags=["beach"], remove_tags=[])
    library.change_tags_of_many([image.id], add_tags=["album:trip", "sunset"], remove_tags=[])  # had it already

    assert library.added_at(image.id, "album:trip") == LONG_AGO


@pytest.mark.parametrize("namespace", ["album", "general"])
def test_a_rename_keeps_the_time_and_a_merge_keeps_the_existing_one(library: Library, namespace: str) -> None:
    trip, journey = f"{namespace}:trip", f"{namespace}:journey"
    renamed = library.add_media("red", (trip,))
    merged = library.add_media("green", (trip, journey))
    library.backdate(renamed.id, trip, LONG_AGO)
    library.backdate(merged.id, trip, LONG_AGO)
    library.backdate(merged.id, journey, LONG_AGO.replace(year=2026))

    library.media.replace_tag(TagName(namespace, "trip"), TagName(namespace, "journey"))

    assert library.added_at(renamed.id, journey) == LONG_AGO
    assert library.added_at(merged.id, journey) == LONG_AGO.replace(year=2026)


def test_an_owned_tag_brings_its_owner_and_the_last_one_takes_it(library: Library) -> None:
    image = library.add_media("red", ("hero@sample_studio", "kid@sample_studio", "summer"))
    assert tag_texts(library.media.get_media(image.id)) == [
        "copyright:sample_studio", "general:hero@sample_studio", "general:kid@sample_studio", "general:summer"
    ]

    changed = library.change_tags(image.id, add_tags=["villain@another_studio"], remove_tags=["hero@sample_studio"])

    assert tag_texts(changed) == [
        "copyright:another_studio", "copyright:sample_studio",
        "general:kid@sample_studio", "general:summer", "general:villain@another_studio",
    ]
    changed = library.change_tags(image.id, add_tags=[], remove_tags=["kid@sample_studio", "villain@another_studio"])
    assert tag_texts(changed) == ["general:summer"]


def test_every_item_of_a_bulk_change_gets_the_owner(library: Library) -> None:
    images = [library.add_media(colour, ("summer",)) for colour in ("red", "blue")]

    library.change_tags_of_many([image.id for image in images], add_tags=["hero@sample_studio"], remove_tags=[])

    for image in images:
        assert "copyright:sample_studio" in tag_texts(library.media.get_media(image.id))


def test_new_meta_tags_keep_the_owners(library: Library) -> None:
    image = library.add_media("red", ("hero@sample_studio",))

    library.media.set_meta_tags(image.id, [TagName("meta", "jpeg")])

    assert "copyright:sample_studio" in tag_texts(library.media.get_media(image.id))


def test_a_rename_to_an_owned_tag_gives_every_item_the_owner(library: Library) -> None:
    images = [library.add_media(colour, ("hero",)) for colour in ("red", "blue")]

    library.media.replace_tag(TagName("general", "hero"), TagName("general", "hero", "sample_studio"))

    for image in images:
        assert tag_texts(library.media.get_media(image.id)) == ["copyright:sample_studio", "general:hero@sample_studio"]


def test_deleting_a_namespace_takes_the_owners_its_tags_brought(library: Library) -> None:
    library.tags.create_namespace("weather", single_value=False)
    image = library.add_media("red", ("weather:sunny@sample_studio", "summer"))

    library.media.delete_namespace_tags("weather")

    assert tag_texts(library.media.get_media(image.id)) == ["general:summer"]


def imply(library: Library, *pairs: tuple[str, str]) -> None:
    for tag, implied in pairs:
        library.tags.add_implication(library.tags.parse_tag(tag), library.tags.parse_tag(implied))


def test_a_tag_brings_what_it_implies_to_the_end(library: Library) -> None:
    imply(library, ("house", "building"), ("building", "structure"), ("house", "roof"))

    image = library.add_media("red", ("house",))

    assert tag_texts(library.media.get_media(image.id)) == [
        "general:building", "general:house", "general:roof", "general:structure"
    ]


def test_an_implied_tag_comes_back_while_its_implying_tag_stays(library: Library) -> None:
    imply(library, ("house", "building"))
    image = library.add_media("red", ("summer",))
    library.change_tags(image.id, add_tags=["house"], remove_tags=[])

    kept = library.change_tags(image.id, add_tags=[], remove_tags=["building"])
    assert tag_texts(kept) == ["general:building", "general:house", "general:summer"]

    # An ordinary tag once given: it stays when the implying tag goes
    without_house = library.change_tags(image.id, add_tags=[], remove_tags=["house"])
    assert tag_texts(without_house) == ["general:building", "general:summer"]


def test_every_item_of_a_bulk_change_gets_the_implied_tags(library: Library) -> None:
    imply(library, ("house", "building"))
    images = [library.add_media(colour, ("summer",)) for colour in ("red", "blue")]

    library.change_tags_of_many([image.id for image in images], add_tags=["house"], remove_tags=[])

    for image in images:
        assert "general:building" in tag_texts(library.media.get_media(image.id))


def test_an_implied_owned_tag_brings_its_owner(library: Library) -> None:
    imply(library, ("mascot", "character:hero@sample_studio"))

    image = library.add_media("red", ("mascot",))

    assert tag_texts(library.media.get_media(image.id)) == [
        "character:hero@sample_studio", "copyright:sample_studio", "general:mascot"
    ]


def test_an_implied_value_replaces_the_items_value_of_a_single_value_namespace(library: Library) -> None:
    library.tags.create_namespace("form", single_value=True)
    imply(library, ("sketch", "form:artwork"))
    image = library.add_media("red", ("form:photo",))

    changed = library.change_tags(image.id, add_tags=["sketch"], remove_tags=[])

    assert tag_texts(changed) == ["form:artwork", "general:sketch"]


def test_two_implied_values_of_a_single_value_namespace_are_refused(library: Library) -> None:
    library.tags.create_namespace("form", single_value=True)
    imply(library, ("sketch", "form:artwork"), ("snapshot", "form:photo"))
    image = library.add_media("red", ("sketch",))

    problem = raised_problem(lambda: library.change_tags(image.id, add_tags=["snapshot"], remove_tags=[]))

    assert (problem.status, problem.code, problem.extra["namespace"]) == (422, "implication_conflict", "form")
    assert problem.extra["tags"] == ["form:artwork", "form:photo"]
    assert tag_texts(library.media.get_media(image.id)) == ["form:artwork", "general:sketch"]


def test_an_implied_restricted_tag_is_refused_as_any_restricted_tag(library: Library) -> None:
    imply(library, ("house", "building"))
    image = library.add_media("red", ("summer",))
    restricted = Restrictions([TagMatch("general", "building")])

    problem = raised_problem(lambda: library.media.change_tags(image.id, ["house"], [], restricted))

    assert (problem.status, problem.code, problem.detail) == (422, "invalid_tag", "This tag cannot be given.")


def test_a_restriction_comes_before_a_conflict_that_would_name_the_restricted_tag(library: Library) -> None:
    library.tags.create_namespace("form", single_value=True)
    imply(library, ("sketch", "form:artwork"), ("snapshot", "form:photo"))
    image = library.add_media("red", ("summer",))
    restricted = Restrictions([TagMatch("form", "photo")])

    problem = raised_problem(lambda: library.media.change_tags(image.id, ["sketch", "snapshot"], [], restricted))

    assert problem.code == "invalid_tag"
