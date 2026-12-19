# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The media and tag services with helpers that give and read the origins of tags and the blocks, through the database,
as the tagger would leave them."""

from pathlib import Path

from sqlalchemy import text

from photobook_db.db import Database
from photobook_db.services.access import AccessService, Restrictions
from photobook_db.services.auth import AuthService
from photobook_db.services.auto_tagging import AutoTaggingSettings
from photobook_db.services.jobs import Relayout
from photobook_db.services.media import AutomaticChange, MediaRecord
from photobook_db.services.preferences import PreferencesService
from photobook_db.services.tag_admin import TagAdmin
from photobook_db.services.tags import TagName

from ..library_services import LibraryServices

TAGGED = TagName("category", "artwork")  # the category the tagger tags, unless a test names another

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
    def __init__(self, database: Database, tmp_path: Path) -> None:
        super().__init__(database, tmp_path)
        self.access = AccessService(database, self.tags.namespace_names)
        self.auth = AuthService(database)
        preferences = PreferencesService(database, self.tags.namespace_names)
        relayout = Relayout(self.jobs, self.media)
        self.auto_tagging = AutoTaggingSettings(database, self.settings, self.tags, self.access)
        self.tag_admin = TagAdmin(
            self.tags, self.media, self.access, preferences, self.storage, relayout, self.auto_tagging
        )

    def rename(self, old_tag: str, new_tag: str) -> None:
        """As the admin does: no file moves here, the worker does not run."""
        self.tag_admin.rename_tag(self.tags.parse_tag(old_tag), new_tag, None)

    def auto_tags(self, media_id: int) -> list[str]:
        return [str(tag) for tag in self.media.get_media(media_id).auto_tags]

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

    def add_media(self, colour: str, tags: tuple[str, ...] = ()) -> MediaRecord:
        """Of the tagger's category, unless the tags name another."""
        if not any(tag.startswith("category:") for tag in tags):
            tags = (*tags, str(TAGGED))

        return super().add_media(colour, tags)

    def origins(self, media_id: int) -> dict[str, str]:
        """Without the meta tags the import gives, and the category."""
        with self.database.engine.connect() as connection:
            rows = connection.execute(
                text(f"SELECT media_tag.origin, {TAG_TEXT} JOIN media_tag ON media_tag.tag_id = tag.id "
                     "WHERE media_tag.media_id = :media_id AND namespace.name NOT IN ('meta', 'category')"),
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

    def tagger(
        self, media_id: int, add: tuple[str, ...] = (), take_back: tuple[str, ...] = (), category: TagName = TAGGED
    ) -> list[int]:
        """The tagger's change of one item of the category, as the server makes it."""
        return self.tagger_many([AutomaticChange(media_id, self.parsed(add), self.parsed(take_back))], category)

    def tagger_many(self, changes: list[AutomaticChange], category: TagName = TAGGED) -> list[int]:
        rules = self.auto_tagging.tagger_rules(category)
        return self.media.apply_automatic_tags(changes, self.access.restrictions_of_everyone(), rules).media_ids

    def parsed(self, tags: tuple[str, ...]) -> list[TagName]:
        return [self.tags.parse_tag(tag) for tag in tags]


def parts(tag: str) -> dict[str, str | None]:
    namespace, rest = tag.split(":")
    name, _, owner = rest.partition("@")
    return {"namespace": namespace, "name": name, "owner": owner or None}
