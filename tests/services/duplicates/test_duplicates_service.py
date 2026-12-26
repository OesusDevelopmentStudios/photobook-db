# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The pairs the tagger found, as sets of what is in the library."""

from pathlib import Path

import pytest
from sqlalchemy import update

from photobook_db.db import Database
from photobook_db.db.models import Media
from photobook_db.services.access import Restrictions
from photobook_db.services.auth import AuthService
from photobook_db.services.auto_tagging import FINGERPRINTS_FILE_NAME, Fingerprints
from photobook_db.services.auto_tagging._fingerprints import DuplicatePair
from photobook_db.services.duplicates import DuplicatesService
from photobook_db.services.variants import VariantsService

from ...helpers import PASSWORD
from ..library_services import LibraryServices

EVERYTHING = Restrictions([])


class Library:
    """Photos named by their colour"""

    def __init__(self, database: Database, tmp_path: Path) -> None:
        self.database = database
        self.media = LibraryServices(database, tmp_path)
        self.fingerprints = Fingerprints(tmp_path / FINGERPRINTS_FILE_NAME)
        self.duplicates = DuplicatesService(database, self.fingerprints)
        self.records = {colour: self.media.add_media(colour) for colour in ("red", "green", "blue", "teal", "navy")}

    def find(self, *pairs: tuple[str, str, float]) -> None:
        """As the tagger saves them"""
        self.fingerprints.prepare()
        self.fingerprints.save_duplicates(
            DuplicatePair(*sorted(self.records[colour].sha256 for colour in (first, second)), likeness)
            for first, second, likeness in pairs
        )

    def sets(self) -> list[tuple[list[str], float]]:
        names = {record.id: colour for colour, record in self.records.items()}
        return [([names[media_id] for media_id in one.media_ids], one.likeness) for one in self.duplicates.list_sets()]

    def change(self, colour: str, **values: int) -> None:
        with self.database.session() as session:
            session.execute(update(Media).where(Media.id == self.records[colour].id).values(**values))
            session.commit()


@pytest.fixture
def library(database: Database, tmp_path: Path) -> Library:
    return Library(database, tmp_path)


def test_lists_the_most_alike_first(library: Library) -> None:
    library.find(("red", "green", 0.98), ("blue", "teal", 0.99))

    assert [(set(colours), likeness) for colours, likeness in library.sets()] == [
        ({"blue", "teal"}, 0.99), ({"red", "green"}, 0.98)
    ]


def test_pairs_that_share_a_picture_are_one_set(library: Library) -> None:
    """Also when the last pair brings two sets together"""
    library.find(("red", "green", 1.0), ("blue", "teal", 0.99), ("green", "blue", 0.985), ("red", "blue", 0.98))

    [(colours, likeness)] = library.sets()

    assert (sorted(colours), likeness) == (["blue", "green", "red", "teal"], 1.0)


def test_the_largest_picture_comes_first(library: Library) -> None:
    library.change("red", width=10, height=10, file_size=1)
    library.change("green", width=5, height=100, file_size=1)
    library.change("blue", width=100, height=5, file_size=2)
    library.find(("red", "green", 0.99), ("green", "blue", 0.99))

    assert library.sets() == [(["blue", "green", "red"], 0.99)]


def test_leaves_out_what_is_deleted(library: Library) -> None:
    library.find(("red", "green", 0.99), ("green", "blue", 0.98), ("teal", "navy", 0.99))
    user = AuthService(library.database).create_user("some_user", PASSWORD, may_delete_media=True)
    library.media.deletions.delete_media([library.records[colour].id for colour in ("red", "teal")], user, EVERYTHING)

    [(colours, likeness)] = library.sets()

    assert (set(colours), likeness) == ({"green", "blue"}, 0.98)


def test_leaves_out_pairs_that_are_variants(library: Library) -> None:
    library.find(("red", "green", 0.99), ("green", "blue", 0.985), ("teal", "navy", 0.98))
    variants = VariantsService(library.database)
    for pair in (("red", "green"), ("teal", "blue")):  # the second one links none of the pairs
        variants.link([library.records[colour].id for colour in pair], EVERYTHING)

    assert [(set(colours), likeness) for colours, likeness in library.sets()] == [
        ({"green", "blue"}, 0.985), ({"teal", "navy"}, 0.98)
    ]


def test_leaves_out_pairs_that_are_different(library: Library) -> None:
    library.find(("red", "green", 0.99), ("green", "blue", 0.985), ("red", "blue", 0.98), ("teal", "navy", 0.98))
    red, green, blue, navy, teal = (library.records[one].id for one in ("red", "green", "blue", "navy", "teal"))

    library.duplicates.mark_different(blue, [red, green])
    library.duplicates.mark_different(green, [blue])  # said before
    assert [set(colours) for colours, _likeness in library.sets()] == [{"red", "green"}, {"teal", "navy"}]

    library.duplicates.mark_different(teal, [navy])
    assert [set(colours) for colours, _likeness in library.sets()] == [{"red", "green"}]


def test_undoes_only_what_was_said_last(library: Library) -> None:
    library.find(("red", "green", 0.99), ("green", "blue", 0.98), ("teal", "navy", 0.98))
    red, green, blue, navy, teal = (library.records[one].id for one in ("red", "green", "blue", "navy", "teal"))
    library.duplicates.mark_different(green, [red])
    library.duplicates.mark_different(blue, [green])
    library.duplicates.mark_different(teal, [navy])

    assert library.duplicates.undo_different(green)
    assert [set(colours) for colours, _likeness in library.sets()] == [{"green", "blue"}]
    assert library.duplicates.undo_different(green)
    assert [set(colours) for colours, _likeness in library.sets()] == [{"red", "green", "blue"}]
    assert not library.duplicates.undo_different(green)


def test_forgets_what_was_said_of_a_file_deleted_for_good(library: Library) -> None:
    """SQLite may give its id to a new one"""
    red, green = (library.records[one].id for one in ("red", "green"))
    library.duplicates.mark_different(red, [green])

    library.media.media.remove_media_record(red)

    assert not library.duplicates.undo_different(green)


def test_has_none_before_the_tagger_made_its_file(library: Library, tmp_path: Path) -> None:
    file = tmp_path / FINGERPRINTS_FILE_NAME

    assert library.sets() == []
    assert not file.exists()

    file.touch()
    assert library.sets() == []
