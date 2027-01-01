# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import logging
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Literal

from sqlalchemy import Select, delete, func, literal, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from photobook_db.db import Database, lock_for_writing
from photobook_db.db.models import (
    MEDIA_KINDS, NOT_DELETED, Album, AutoTagBlock, Category, Deletion, Media, MediaItem, Namespace, Tag, TagImplication,
    User, album_author, album_media, item_tag, media_author,
)
from photobook_db.services.access import Restrictions
from photobook_db.services.albums import delete_emptied_albums, merge_albums, rename_album
from photobook_db.services.auth import UserInfo
from photobook_db.services.media._album_order import (
    albums_of,
    joined_places,
    move_in_album,
    set_places,
    take_album_places,
)
from photobook_db.services.media._automatic_tags import (
    AutomaticChange,
    AutomaticChanges,
    CategoryRules,
    TaggingItem,
    may_add,
    may_take_back,
)
from photobook_db.services.media._merging import brought_tags, differing_values
from photobook_db.services.media._records import MediaRecord, NewMedia, record_of, record_with_tags
from photobook_db.services.media._stored_tags import (
    add_tag_links,
    added_times_of,
    blocks_of,
    delete_implications,
    is_shared,
    keep_level,
    move_blocks,
    save_tag_changes,
    set_added_times,
    set_authors_and_category,
    shared_tags_of,
    tag_ids_of,
    tags_of,
    tags_with_origins_of,
)
from photobook_db.services.media._tag_rules import (
    Changer,
    ChangeRules,
    TagChange,
    TagChangeCheck,
    change_unless_conflicting,
    completed_tags_of,
    follows_from_owners,
    no_check,
    tag_change,
)
from photobook_db.services.media._variant_order import Member, order_after_merge, save_order
from photobook_db.services.storage import StorageService
from photobook_db.services.tags import (
    ALBUM_NAMESPACE,
    CATEGORY_NAMESPACE,
    META_NAMESPACE,
    Owner,
    TagName,
    TagsService,
    MergedImplications,
    SHARED_NAME_TABLES,
    YEAR_TAG_PATTERN,
    is_tag,
    items_with_shared_tag,
    merged_implications,
    shared_name_id,
    stored_implications,
    tag_id_query,
    with_owner,
    year_tag,
)
from photobook_db.utils.problems import Problem, validation_error
from photobook_db.utils.time import utc_now


_TAGGER_BATCH = 50  # items per transaction: the tagger's changes never hold up the users' for long
# Ids in one IN (...): SQLite takes 32,766 values in one statement unless built with more
_IDS_AT_ONCE = 10_000


@dataclass(frozen=True)
class KindSize:
    count: int
    file_size: int  # bytes, of all their files


_logger = logging.getLogger(__name__)


MediaEvent = Literal["new", "file", "tags"]  # an item came (or came back), its file changed, a human changed its tags


class MediaService:
    def __init__(self, database: Database, tags: TagsService, storage: StorageService) -> None:
        self._database = database
        self._listeners: list[Callable[[MediaEvent, list[int]], None]] = []
        self._tags = tags
        self._storage = storage

    def add_listener(self, listener: Callable[[MediaEvent, list[int]], None]) -> None:
        """Called with the ids of the media concerned, from the thread that changed them, maybe just before the commit;
        not for the tagger's own changes. It must return at once."""
        self._listeners.append(listener)

    def tell(self, event: MediaEvent, item_ids: list[int]) -> None:
        if item_ids:
            for listener in self._listeners:
                listener(event, item_ids)

    def get_media(self, item_id: int) -> MediaRecord:
        with self._database.session() as session:
            media = session.get(MediaItem, item_id)
            if media is None:
                raise Problem(404, "not_found", "Not found")

            return record_of(session, media)

    def get_visible_media(self, item_id: int, restrictions: Restrictions) -> MediaRecord:
        """404 not_found also for a media item the user is restricted from: it behaves as if it did not exist."""
        if not self.is_visible(item_id, restrictions):
            raise Problem(404, "not_found", "Not found")

        return self.get_media(item_id)

    def is_visible(self, item_id: int, restrictions: Restrictions) -> bool:
        with self._database.session() as session:
            statement = select(MediaItem.id).where(MediaItem.id == item_id, restrictions.visible_media_filter())
            return session.scalar(statement) is not None

    def get_media_list(self, item_ids: list[int]) -> list[MediaRecord]:
        """In the order of `item_ids`; ids that do not exist are left out."""
        with self._database.session() as session:
            wanted = select(MediaItem).where(MediaItem.id.in_(item_ids))
            item_rows = {media.id: media for media in session.scalars(wanted)}
            tags = tags_with_origins_of(session, list(item_rows))
            return [
                record_with_tags(item_rows[item_id], tags.get(item_id, []))
                for item_id in item_ids
                if item_id in item_rows
            ]

    def change_tags(
        self, item_id: int, add_tags: list[str], remove_tags: list[str], restrictions: Restrictions
    ) -> MediaRecord:
        """Removes, then adds tags (unknown tags are created). In a single-value namespace an added tag replaces
        the media item's current one. If its folder changes, the file is moved before this returns.
        Raises 404 not_found or 422 invalid_tag."""
        self.change_tags_of_many([item_id], add_tags, remove_tags, restrictions)
        return self.get_media(item_id)

    def change_tags_of_many(
        self,
        item_ids: list[int],
        add_tags: list[str],
        remove_tags: list[str],
        restrictions: Restrictions,
        include_variants: bool = False,
    ) -> list[int]:
        """One transaction: if anything fails, nothing changes; files are moved after the commit. include_variants: the
        other variants the user sees change too; nothing tells of those they do not. Gives the ids of all these, those
        of item_ids first, each once. Media the user is restricted from count as unknown. Raises 404 not_found without
        saying which id, 422 invalid_tag (also if a media item would become restricted), or 422 tag_read_only for a tag
        only the server sets."""
        additions, removals = self._tags_a_user_changes(add_tags, remove_tags, restrictions)
        unique_ids = list(dict.fromkeys(item_ids))
        with self._database.session() as session:
            visible = select(MediaItem).where(restrictions.visible_media_filter())
            item_rows = session.scalars(visible.where(MediaItem.id.in_(unique_ids))).all()
            if len(item_rows) != len(unique_ids):
                raise Problem(404, "not_found", "Not found", "One of the photos or videos does not exist.")

            if include_variants:
                of_media = MediaItem.media_id.in_({media.media_id for media in item_rows})
                item_rows = session.scalars(visible.where(of_media).order_by(MediaItem.media_id, MediaItem.rank)).all()
                unique_ids = list(dict.fromkeys([*unique_ids, *(media.id for media in item_rows)]))

            changed_ids = self.change_tags_in(
                session, item_rows, unique_ids, additions, removals, restrictions.check_tags_allowed, by="user"
            )
            session.commit()

        self.move_files_to_layout(changed_ids)
        return unique_ids

    def change_media(
        self, media_ids: list[int], add_tags: list[str], remove_tags: list[str], restrictions: Restrictions
    ) -> None:
        """change_tags_of_many() for whole media, with tags all their variants have together: authors, a category,
        albums. Raises 404 not_found also for a media the user sees nothing of."""
        additions, removals = self._tags_a_user_changes(add_tags, remove_tags, restrictions)
        with self._database.session() as session:
            seen = MediaItem.media_id.in_(media_ids), restrictions.visible_media_filter()
            item_rows = session.scalars(select(MediaItem).where(*seen).order_by(MediaItem.id)).all()
            if {media.media_id for media in item_rows} != set(media_ids):
                raise Problem(404, "not_found", "Not found", "One of the photos or videos does not exist.")

            item_ids = [media.id for media in item_rows]
            changed_ids = self.change_tags_in(
                session, item_rows, item_ids, additions, removals, restrictions.check_tags_allowed, by="user"
            )
            session.commit()

        self.move_files_to_layout(changed_ids)

    def _tags_a_user_changes(
        self, add_tags: list[str], remove_tags: list[str], restrictions: Restrictions
    ) -> tuple[list[TagName], set[TagName]]:
        """Those to add and to remove. Raises 422 invalid_tag or 422 tag_read_only."""
        additions = self._tags.resolve_tags(add_tags)
        removals = set(self._tags.with_stored_owners(self._tags.parse_tags(remove_tags)))
        self._tags.check_user_editable(removals)
        restrictions.check_tags_given(additions)
        return additions, set(restrictions.visible_tags(removals))  # a hidden album keeps its media, and nothing tells

    def set_meta_tags(self, item_id: int, meta_tags: list[TagName]) -> None:
        """The file's; its year stays. No restrictions apply: they describe the file, and no user asked for them. Raises
        404 not_found."""
        with self._database.session() as session:
            media = session.get(MediaItem, item_id)
            if media is None:
                raise Problem(404, "not_found", "Not found")

            meta_tags = [*meta_tags, year_tag(media.taken_at)]
            current = tags_of(session, [item_id]).get(item_id, [])
            outdated = {tag for tag in current if tag.namespace == META_NAMESPACE and tag not in meta_tags}
            self.change_tags_in(session, [media], [item_id], meta_tags, outdated, no_check)
            session.commit()

    def ids_without_meta_tags(self) -> list[int]:
        """Whose files were not read for them; the year does not come from there."""
        has_meta_tag = (
            select(item_tag.c.item_id)
            .join(Tag, Tag.id == item_tag.c.tag_id)
            .join(Namespace, Namespace.id == Tag.namespace_id)
            .where(
                Namespace.name == META_NAMESPACE,
                Tag.name.op("NOT GLOB")(YEAR_TAG_PATTERN),
                item_tag.c.item_id == MediaItem.id,
            )
            .exists()
        )
        with self._database.session() as session:
            return list(session.scalars(select(MediaItem.id).where(~has_meta_tag).order_by(MediaItem.id)))

    def replace_tag(self, old_tag: TagName, new_tag: TagName | None) -> list[int]:
        """Every media item with old_tag gets new_tag instead (a rename, or a merge if new_tag exists), or loses it if
        new_tag is None; then old_tag is deleted, in one transaction. Implications follow as merged_implications()
        says, and the media of both tags get what the new tag implies then; a deleted tag's implications go first.
        Files are not moved: returns the changed media ids, for a relayout. The new tag keeps the time the old one was
        added; a media item that had both keeps the new one's. Raises 404 not_found."""
        if is_shared(old_tag):
            return self._replace_shared_tag(old_tag, new_tag)

        with self._database.session() as session:
            old_tag_id = session.scalar(tag_id_query(is_tag(old_tag)))
            if old_tag_id is None:
                raise Problem(404, "not_found", "Tag not found")

            additions = [] if new_tag is None else [new_tag]
            # The new tag exists afterwards, even if no media item had the old one.
            new_tag_ids = list(tag_ids_of(session, additions).values())
            keep_level(session, old_tag_id, new_tag_ids)
            # The media of the new tag too: it may imply more now.
            tagged_ids = select(item_tag.c.item_id).where(item_tag.c.tag_id.in_([old_tag_id, *new_tag_ids]))
            item_rows = session.scalars(select(MediaItem).where(MediaItem.id.in_(tagged_ids))).all()
            added_times = added_times_of(session, old_tag_id)
            had_new_tag = set(added_times_of(session, new_tag_ids[0])) if new_tag_ids else set()
            if new_tag is None:
                delete_implications(session, [old_tag_id])
            else:
                self._move_implications(session, old_tag, new_tag, old_tag_id, new_tag_ids[0], tagged_ids)
                move_blocks(session, old_tag_id, new_tag_ids[0])
            merged = None if new_tag is None else (old_tag, new_tag)
            changed_ids = self.change_tags_in(
                session, item_rows, tagged_ids, additions, {old_tag}, no_check, merged=merged
            )
            if new_tag is not None:
                changed_ids += self._settle_blocks(session, new_tag, new_tag_ids[0])
            if new_tag_ids:
                kept = [
                    {"link_item_id": item_id, "link_tag_id": new_tag_ids[0], "kept_added_at": added_at}
                    for item_id, added_at in added_times.items()
                    if item_id not in had_new_tag
                ]
                set_added_times(session, kept)

                # A renamed rating stays a user's highest, and the albums'
                limited = update(User).where(User.max_rating_id == old_tag_id)
                session.execute(limited.values(max_rating_id=new_tag_ids[0]))
                rated = update(Album).where(Album.rating_id == old_tag_id)
                session.execute(rated.values(rating_id=new_tag_ids[0]))

            session.execute(delete(Tag).where(Tag.id == old_tag_id))
            session.commit()

        return changed_ids

    def _replace_shared_tag(self, old: TagName, new: TagName | None) -> list[int]:
        """As replace_tag(), for an author, a category or an album. A renamed category keeps its place among them. The
        tagger's tags stay, as the items do not go to another category; they go with a deleted one. A renamed album
        keeps its order and all said about it; a merged one's media follow the other album's, in their order, as do
        its tags."""
        table = SHARED_NAME_TABLES[old.namespace]
        with self._database.session() as session:
            lock_for_writing(session)
            old_id = shared_name_id(session, old)
            if old_id is None:
                raise Problem(404, "not_found", "Tag not found")

            items = items_with_shared_tag(old)
            if new is None:
                item_rows = session.scalars(select(MediaItem).where(MediaItem.id.in_(items))).all()
                changed_ids = self.change_tags_in(session, item_rows, items, [], {old}, no_check)
            else:
                changed_ids = list(session.scalars(items))
                session.execute(
                    update(MediaItem.__table__)
                    .where(MediaItem.__table__.c.id.in_(items))
                    .values(updated_at=utc_now())
                )
                self.tell("tags", changed_ids)

            new_id = None if new is None else shared_name_id(session, new)
            if old.namespace == ALBUM_NAMESPACE and new is not None and new_id is None:
                rename_album(session, old_id, new.name)
            elif new is not None and new_id is None:
                session.execute(update(table).where(table.id == old_id).values(name=new.name))
            else:
                if new_id is not None:
                    _move_media(session, old.namespace, old_id, new_id)
                session.execute(delete(table).where(table.id == old_id))

            session.commit()

        return changed_ids

    def _settle_blocks(self, session: Session, tag: TagName, tag_id: int) -> list[int]:
        """After a merge brought blocks and tags of the tag together: a block goes where a human gave the tag, and the
        tagger's tag goes where it is blocked. Returns the ids of the media whose tags changed."""
        table = AutoTagBlock.__table__
        links = item_tag.c
        given = select(links.item_id).where(links.tag_id == tag_id, links.origin != "auto")
        session.execute(delete(table).where(table.c.tag_id == tag_id, table.c.item_id.in_(given)))
        blocked = select(table.c.item_id).where(table.c.tag_id == tag_id)
        # Where it is still blocked, only the tagger gave the tag: those blocks where a human did went just above
        automatic = select(links.item_id).where(links.tag_id == tag_id, links.item_id.in_(blocked))
        item_rows = session.scalars(select(MediaItem).where(MediaItem.id.in_(automatic))).all()
        return self.change_tags_in(session, item_rows, automatic, [], {tag}, no_check)

    def delete_namespace_tags(self, namespace: str) -> list[int]:
        """In one transaction. Returns the ids of the changed media."""
        with self._database.session() as session:
            namespace_tags = with_owner(
                select(Tag.id, Tag.name, Owner.name)
                .join(Namespace, Tag.namespace_id == Namespace.id)
                .where(Namespace.name == namespace)
            )
            rows = session.execute(namespace_tags).all()
            tag_ids = [tag_id for tag_id, _name, _owner in rows]
            tagged_ids = select(item_tag.c.item_id).where(item_tag.c.tag_id.in_(tag_ids)).distinct()
            item_rows = session.scalars(select(MediaItem).where(MediaItem.id.in_(tagged_ids))).all()
            removals = {TagName(namespace, name, owner) for _tag_id, name, owner in rows}
            delete_implications(session, tag_ids)
            changed_ids = self.change_tags_in(session, item_rows, tagged_ids, [], removals, no_check)
            session.execute(delete(Tag).where(Tag.id.in_(tag_ids)))
            session.commit()

        return changed_ids

    def differing_values(self, item_id: int, other_ids: list[int]) -> dict[str, list[TagName]]:
        """What merge_duplicates() needs a choice for: by namespace with one value per item, the values these have, if
        there are several, the suggested one first."""
        with self._database.session() as session:
            return self._differing_values(tags_with_origins_of(session, [item_id, *other_ids]), item_id, other_ids)

    def merge_duplicates(
        self, item_id: int, other_ids: list[int], chosen: dict[str, TagName], user: UserInfo
    ) -> None:
        """For the admin: the item gets the others' tags, as brought_tags() says, their places in the albums it is not
        in, and their places among their variants, which get its authors and category; the others are deleted as one
        deletion. All or nothing: raises 404 not_found for one that does not exist or is deleted, 409 value_not_chosen
        without one of differing_values() for each namespace there, 409 value_implied if another of the tags implies
        another value, and what a change of tags raises."""
        everything = Restrictions([])
        with self._database.session() as session:
            delete_together(session, other_ids, user, everything)  # first, for the write lock
            media = session.scalar(select(MediaItem).where(MediaItem.id == item_id, NOT_DELETED))
            if media is None:
                raise Problem(404, "not_found", "Not found", "One of the photos or videos does not exist.")

            tags = tags_with_origins_of(session, [item_id, *other_ids])
            differing = self._differing_values(tags, item_id, other_ids)
            if any(chosen.get(namespace) not in values for namespace, values in differing.items()):
                raise Problem(409, "value_not_chosen", "Their tags differ", "Choose the value to keep.")

            kept = dict(tags.get(item_id, []))
            brought = brought_tags(
                kept,
                [dict(tags.get(other, [])) for other in other_ids],
                {namespace: chosen[namespace] for namespace in differing},
                blocks_of(session, [item_id]).get(item_id, set()),
            )
            changed_ids = self.change_tags_in(
                session, [media], [item_id], list(brought), set(), no_check, brought=brought
            )
            _check_kept(tags_of(session, [item_id])[item_id], [chosen[namespace] for namespace in differing])
            take_album_places(session, item_id, other_ids, [tag for tag in brought if tag not in kept])
            variants = order_after_merge(session, item_id, other_ids)
            if variants:
                changed_ids += self.join_variants(session, variants, shared_tags_of(session, media.media_id))
            session.commit()

        self.move_files_to_layout(changed_ids)

    def _differing_values(
        self, tags: dict[int, list[tuple[TagName, str]]], item_id: int, other_ids: list[int]
    ) -> dict[str, list[TagName]]:
        kept, *others = (dict(tags.get(one, [])) for one in (item_id, *other_ids))
        return differing_values(kept, others, self._tags.single_value_namespace_names(), self._tags.ratings())

    def move_in_album(
        self, album_id: int, media_ids: list[int], before_media_id: int | None, restrictions: Restrictions
    ) -> None:
        """Puts media_ids, in this order, just before before_media_id, or at the album's end for None. Media the user
        cannot see keep their places, between the same neighbours. Raises 404 not_found, without saying which, for an
        id that is not in the album or that the user cannot see; 422 validation_error for an id given twice, or
        before_media_id among the moved ones."""
        if len(set(media_ids)) != len(media_ids):
            raise validation_error("body.media_ids", "Each photo or video once")

        if before_media_id in media_ids:
            raise validation_error("body.before_media_id", "Not one of the photos and videos that move")

        with self._database.session() as session:
            move_in_album(session, album_id, media_ids, before_media_id, restrictions)
            session.commit()

    def remove_media_record(self, item_id: int) -> None:
        """For good, with its tag links and file moves, its media if it was the last one in it, and the
        albums that are empty then; its file and previews are the caller's."""
        with self._database.session() as session:
            removed = delete(MediaItem).where(MediaItem.id == item_id).returning(MediaItem.media_id)
            media_id = session.scalar(removed)
            has_others = select(MediaItem.id).where(MediaItem.media_id == media_id).exists()
            album_ids = session.scalars(select(album_media.c.album_id).where(album_media.c.media_id == media_id)).all()
            session.execute(delete(Media).where(Media.id == media_id, ~has_others))
            delete_emptied_albums(session, album_ids)
            session.commit()

    def library_size(self) -> dict[str, KindSize]:
        """By media kind, "image" and "video"; without deleted media"""
        query = select(MediaItem.media_kind, func.count(), func.sum(MediaItem.file_size)).where(NOT_DELETED)
        with self._database.session() as session:
            rows = session.execute(query.group_by(MediaItem.media_kind)).all()

        return dict.fromkeys(MEDIA_KINDS, KindSize(0, 0)) | {kind: KindSize(count, size) for kind, count, size in rows}

    def all_item_ids(self) -> list[int]:
        with self._database.session() as session:
            return list(session.scalars(select(MediaItem.id).order_by(MediaItem.id)))

    def all_image_ids(self) -> list[int]:
        """Deleted ones too: they may come back."""
        with self._database.session() as session:
            images = select(MediaItem.id).where(MediaItem.media_kind == "image").order_by(MediaItem.id)
            return list(session.scalars(images))

    def set_camera_info(
        self, item_id: int, camera_make: str | None, camera_model: str | None, software: str | None
    ) -> None:
        """What was in the file all along: the item does not count as changed."""
        values = {"camera_make": camera_make, "camera_model": camera_model, "software": software}
        with self._database.session() as session:
            session.execute(update(MediaItem).where(MediaItem.id == item_id).values(values))
            session.commit()

    def all_sha256(self) -> list[str]:
        """Of every stored file, deleted ones too: they may come back."""
        with self._database.session() as session:
            return list(session.scalars(select(MediaItem.sha256)))

    def move_file_to_layout(self, item_id: int) -> bool:
        """False if the file was there already. Raises 404 not_found, or OSError if moving fails; the file then stays
        where the database says."""
        with self._storage.changing_files():  # read where the file is under the lock: another move may be running
            record = self.get_media(item_id)
            current_path = PurePosixPath(record.storage_path)
            return self._storage.move_to_layout(record.id, current_path, record.tags, record.taken_at) != current_path

    def record_file_change(self, item_id: int, width: int, height: int, file_size: int) -> MediaRecord:
        """The sha256 stays the uploaded file's."""
        with self._database.session() as session:
            session.execute(
                update(MediaItem)
                .where(MediaItem.id == item_id)
                .values(
                    width=width,
                    height=height,
                    file_size=file_size,
                    revision=MediaItem.revision + 1,
                    updated_at=utc_now(),
                )
            )
            session.commit()

        self.tell("file", [item_id])
        return self.get_media(item_id)

    def find_id_by_sha256(self, sha256: str) -> int | None:
        with self._database.session() as session:
            return session.scalar(select(MediaItem.id).where(MediaItem.sha256 == sha256))

    def create_media(self, new_media: NewMedia, tags: list[TagName]) -> MediaRecord:
        """tags: those given; it gets completed_tags(tags). Raises 409 duplicate_media if the SHA-256 exists, also when
        another upload was a moment faster."""
        now = utc_now()
        media = MediaItem(**vars(new_media), media=Media(created_at=now), imported_at=now, updated_at=now)
        with self._database.session() as session:
            session.add(media)
            try:
                session.flush()
            except IntegrityError:
                session.rollback()
                existing_item_id = self.find_id_by_sha256(new_media.sha256)
                if existing_item_id is None:
                    raise  # not a duplicate media item: the storage path is taken, a mistake of the caller

                raise duplicate_media(new_media.sha256, existing_item_id) from None

            completed = self.completed_tags(tags)
            links = [
                (media.id, tag, "owner" if follows_from_owners(tag, tags) else "user") for tag in completed
            ]
            add_tag_links(session, links, tag_ids_of(session, completed))
            session.commit()
            record = record_of(session, media)

        self.tell("new", [record.id])
        return record

    def change_tags_in(
        self,
        session: Session,
        item_rows: Sequence[MediaItem],
        item_ids: list[int] | Select[tuple[int]],
        additions: list[TagName],
        removals: set[TagName],
        check: TagChangeCheck,
        by: Changer = "admin",
        merged: tuple[TagName, TagName] | None = None,
        brought: dict[TagName, str] | None = None,
    ) -> list[int]:
        """Does not commit. Returns the ids of the items whose tags changed: also of their other variants, seen by the
        user or not, if authors, albums or the category change, as they share them. merged: (old tag, new tag), the
        new one replacing the old one, with the stronger origin of the two. brought: additions that keep these
        origins."""
        rules = replace(self._rules(session, check, by, merged), brought=brought or {})
        current_tags = tags_with_origins_of(session, item_ids)
        changes = [
            change
            for media in item_rows
            if (change := tag_change(media.id, dict(current_tags.get(media.id, [])), additions, removals, rules))
        ]
        shared_additions = [tag for tag in additions if is_shared(tag)]
        shared_removals = {tag for tag in removals if is_shared(tag)}
        if shared_additions or shared_removals:
            media_ids = select(MediaItem.media_id).where(MediaItem.id.in_(item_ids))
            others = select(MediaItem).where(MediaItem.media_id.in_(media_ids), MediaItem.id.not_in(item_ids))
            changes += _changes_following(
                session, session.scalars(others).all(), shared_additions, shared_removals, rules
            )
        return self._save_changes(session, changes)

    def join_variants(self, session: Session, variants: list[Member], shared: list[TagName]) -> list[int]:
        """All variants of one or more media become those of one, in this order, with these authors and this category,
        in all albums of these media. Does not commit. Returns the ids of the items whose tags changed."""
        item_ids = [member.item_id for member in variants]
        item_rows = session.scalars(select(MediaItem).where(MediaItem.id.in_(item_ids))).all()
        before = {
            media_id: shared_tags_of(session, media_id) for media_id in {member.media_id for member in variants}
        }
        places = joined_places(session, before)
        shared = [*(tag for tag in shared if tag.namespace != ALBUM_NAMESPACE), *albums_of(session, before)]
        rules = self._rules(session, no_check, "admin")
        changes: list[TagChange] = []
        for media_id, tags in before.items():
            if set(tags) != set(shared):
                following = [media for media in item_rows if media.media_id == media_id]
                changes += _changes_following(session, following, shared, [], rules)

        changed_ids = self._save_changes(session, changes)
        media_id = variants[0].media_id
        save_order(session, media_id, variants)
        set_places(session, media_id, places)
        set_authors_and_category(session, media_id, shared)  # whatever the media had, or an item's own tags refused
        return changed_ids

    def _save_changes(self, session: Session, changes: list[TagChange]) -> list[int]:
        save_tag_changes(session, changes)
        changed_ids = [change.item_id for change in changes]
        self.tell("tags", changed_ids)  # a user's or an admin's: the tagger's own go another way
        return changed_ids

    def tagging_items(self, category: TagName, item_ids: Collection[int] | None = None) -> list[TaggingItem]:
        """The category's items that are not deleted, all or those of `item_ids`, in the order they were imported."""
        of_category = select(MediaItem.id).where(MediaItem.id.in_(items_with_shared_tag(category)), NOT_DELETED)
        if item_ids is None:
            queries = [of_category]
        else:
            queries = [of_category.where(MediaItem.id.in_(chunk)) for chunk in _chunks(item_ids)]

        rows: list[MediaItem] = []
        tags: dict[int, list[tuple[TagName, str]]] = {}
        blocks: dict[int, set[TagName]] = {}
        with self._database.session() as session:
            for ids in queries:
                rows += session.scalars(select(MediaItem).where(MediaItem.id.in_(ids))).all()
                tags |= tags_with_origins_of(session, ids)
                blocks |= blocks_of(session, ids)

        rows.sort(key=lambda media: (media.imported_at, media.id))
        return [
            TaggingItem(
                media.id,
                media.sha256,
                media.revision,
                media.storage_path,
                media.duration_ms if media.media_kind == "video" else None,
                dict(tags.get(media.id, [])),
                blocks.get(media.id, set()),
            )
            for media in rows
        ]

    def categories_of(self, item_ids: Collection[int]) -> dict[int, TagName]:
        """Of those of the media that have a category and are not deleted."""
        query = (
            select(MediaItem.id, Category.name)
            .join(Media, Media.id == MediaItem.media_id)
            .join(Category, Category.id == Media.category_id)
            .where(NOT_DELETED)
        )
        with self._database.session() as session:
            return {
                item_id: TagName(CATEGORY_NAMESPACE, name)
                for chunk in _chunks(item_ids)
                for item_id, name in session.execute(query.where(MediaItem.id.in_(chunk)))
            }

    def _rules(
        self, session: Session, check: TagChangeCheck, by: Changer, merged: tuple[TagName, TagName] | None = None
    ) -> ChangeRules:
        single_value = self._tags.single_value_namespace_names()
        ratings = self._tags.ratings()
        default_rating = ratings[0] if ratings else None
        return ChangeRules(
            single_value,
            stored_implications(session),
            check,
            by,
            default_rating,
            self._tags.copyright_owners(),
            merged,
        )

    def apply_automatic_tags(
        self, changes: Sequence[AutomaticChange], restrictions: Restrictions, category: CategoryRules
    ) -> AutomaticChanges:
        """The tagger's changes of one category's items, one per item, in short transactions. No user's restrictions
        are checked, as for an admin, but it adds and takes back only what may_add() and may_take_back() allow; an item
        it would give two values of a single-value namespace through implications gets none of the additions. Items
        that are deleted, no longer of the category, or match its "skip" terms now are left alone. restrictions: every
        user's. Files are not moved: returns what changed, for a relayout."""
        saved: list[TagChange] = []
        for start in range(0, len(changes), _TAGGER_BATCH):
            batch = changes[start:start + _TAGGER_BATCH]
            with self._database.session() as session:
                saved += self._apply_automatic_batch(session, batch, restrictions, category)
                session.commit()

        return _automatic_changes(saved)

    def _apply_automatic_batch(
        self, session: Session, batch: Sequence[AutomaticChange], restrictions: Restrictions, category: CategoryRules
    ) -> list[TagChange]:
        rules = self._rules(session, no_check, "tagger")
        item_ids = [wanted.item_id for wanted in batch]
        present = set(session.scalars(
            select(MediaItem.id).where(
                MediaItem.id.in_(item_ids), MediaItem.id.in_(items_with_shared_tag(category.category)), NOT_DELETED
            )
        ))
        current_tags = tags_with_origins_of(session, item_ids)
        blocks = blocks_of(session, item_ids)
        changes: list[TagChange] = []
        for wanted in batch:
            old_tags = dict(current_tags.get(wanted.item_id, []))
            if wanted.item_id not in present or not category.skip.is_visible(old_tags):
                continue

            blocked = blocks.get(wanted.item_id, set())
            added = [
                tag for tag in wanted.added
                if may_add(
                    tag,
                    old_tags,
                    blocked,
                    rules.implications,
                    rules.single_value,
                    restrictions,
                    category.never,
                    rules.copyright_owners,
                )
            ]
            taken_back = {tag for tag in wanted.taken_back if may_take_back(tag, old_tags, restrictions)}
            change = change_unless_conflicting(wanted.item_id, old_tags, added, taken_back, rules)
            if change is not None:
                changes.append(change)

        save_tag_changes(session, changes)
        return changes

    def remove_automatic_tags(self, category: TagName | None = None) -> AutomaticChanges:
        """Every tag the tagger gave to the items of a category, or to all items, also those that restrictions name:
        auto tagging was turned off. Tags a human kept stay, and so do the blocks. In short transactions; files are not
        moved: returns what changed, for a relayout."""
        with self._database.session() as session:
            item_ids = list(session.scalars(_with_automatic_tags(category).order_by(MediaItem.id)))

        saved: list[TagChange] = []
        for start in range(0, len(item_ids), _TAGGER_BATCH):
            batch = item_ids[start:start + _TAGGER_BATCH]
            with self._database.session() as session:
                rules = self._rules(session, no_check, "admin")
                current_tags = tags_with_origins_of(session, batch)
                changes: list[TagChange] = []
                for item_id in batch:
                    old_tags = dict(current_tags.get(item_id, []))
                    automatic = {tag for tag, origin in old_tags.items() if origin == "auto"}
                    change = change_unless_conflicting(item_id, old_tags, [], automatic, rules)
                    if change is not None:
                        changes.append(change)

                save_tag_changes(session, changes)
                session.commit()
                saved += changes

        return _automatic_changes(saved)

    def count_items_with_automatic_tags(self, category: TagName | None = None) -> int:
        """Of a category, or of all items; deleted ones too, as removing their automatic tags takes them too."""
        with self._database.session() as session:
            return session.scalar(select(func.count()).select_from(_with_automatic_tags(category).subquery())) or 0

    def automatic_tag_counts(self, category: TagName) -> dict[TagName, int]:
        """By tag: the category's items that have it from the tagger, without deleted ones."""
        shown = select(MediaItem.id).where(MediaItem.id.in_(items_with_shared_tag(category)), NOT_DELETED)
        query = with_owner(
            select(Namespace.name, Tag.name, Owner.name, func.count())
            .join(Tag, Tag.namespace_id == Namespace.id)
            .join(item_tag, item_tag.c.tag_id == Tag.id)
        )
        query = query.where(item_tag.c.origin == "auto", item_tag.c.item_id.in_(shown)).group_by(Tag.id)
        with self._database.session() as session:
            return {TagName(namespace, name, owner): count for namespace, name, owner, count in session.execute(query)}

    def completed_tags(self, tags: list[TagName], check: TagChangeCheck | None = None) -> list[TagName]:
        """The tags an item given these ends up with: also what they imply, their owners and a rating, the most open
        one if they bring none. Raises what `check` raises (a user's restrictions), then 422 implication_conflict for
        two implied values of a single-value namespace: in this order, so that a user never learns of a tag the
        restrictions hide."""
        with self._database.session() as session:
            rules = self._rules(session, check or no_check, "admin")

        return completed_tags_of(tags, rules, rules.default_rating)

    def complete_again(self, tag: TagName) -> list[int]:
        """Every item with the tag gets what its tags imply and bring now (an implication added, an owner's owner
        changed), in one transaction; files are not moved: returns the changed media ids, for a relayout. Raises 422
        implication_conflict, and then nothing changes."""
        with self._database.session() as session:
            tag_id = tag_id_query(is_tag(tag)).scalar_subquery()
            tagged_ids = select(item_tag.c.item_id).where(item_tag.c.tag_id == tag_id)
            item_rows = session.scalars(select(MediaItem).where(MediaItem.id.in_(tagged_ids))).all()
            changed_ids = self.change_tags_in(session, item_rows, tagged_ids, [], set(), no_check)
            session.commit()

        return changed_ids

    def _move_implications(
        self,
        session: Session,
        old_tag: TagName,
        new_tag: TagName,
        old_tag_id: int,
        new_tag_id: int,
        item_ids: Select[tuple[int]],
    ) -> None:
        """The old tag's implications become the new tag's, as merged_implications() says. Does not commit."""
        merged = self._merge_plan(session, old_tag, new_tag, item_ids)
        table = TagImplication.__table__
        for tag, implied in merged.dropped:
            tag_id, implied_id = tag_ids_of(session, [tag, implied]).values()
            session.execute(delete(table).where(table.c.tag_id == tag_id, table.c.implied_tag_id == implied_id))
        # Moved, not added again: they keep the time they were added, so their order.
        session.execute(update(table).where(table.c.tag_id == old_tag_id).values(tag_id=new_tag_id))
        session.execute(update(table).where(table.c.implied_tag_id == old_tag_id).values(implied_tag_id=new_tag_id))

    def merge_plan(self, old_tag: TagName, new_tag: TagName) -> MergedImplications:
        """The implications replace_tag(old_tag, new_tag) would leave, and those it would drop; changes nothing."""
        with self._database.session() as session:
            tag_ids = tag_id_query(or_(is_tag(old_tag), is_tag(new_tag)))
            item_ids = select(item_tag.c.item_id).where(item_tag.c.tag_id.in_(tag_ids))
            return self._merge_plan(session, old_tag, new_tag, item_ids)

    def _merge_plan(
        self, session: Session, old_tag: TagName, new_tag: TagName, item_ids: Select[tuple[int]]
    ) -> MergedImplications:
        items = list(tags_of(session, item_ids).values())
        return merged_implications(
            stored_implications(session), old_tag, new_tag, self._tags.single_value_namespace_names(), items
        )

    def move_files_to_layout(self, item_ids: list[int]) -> None:
        """A failed move is logged; the file stays where the database says, and the tag change stays."""
        for item_id in item_ids:
            try:
                self.move_file_to_layout(item_id)
            except OSError as error:
                _logger.error("Could not move the file of media %s after a tag change: %s", item_id, error)


def delete_together(session: Session, item_ids: list[int], user: UserInfo, restrictions: Restrictions) -> None:
    """As one deletion; does not commit. Raises 404 not_found for one the user cannot see."""
    deletion = Deletion(user_id=user.id, created_at=utc_now())
    session.add(deletion)
    session.flush()  # for its id, and the write lock: no one else deletes them between the check and the change
    deleted = session.execute(
        update(MediaItem)
        .where(MediaItem.id.in_(item_ids), restrictions.visible_media_filter())
        .values(deletion_id=deletion.id)
    ).rowcount
    if deleted != len(item_ids):
        raise Problem(404, "not_found", "Not found", "One of the photos or videos does not exist.")


def duplicate_media(sha256: str, existing_item_id: int | None) -> Problem:
    extra: dict[str, object] = {"sha256": sha256}
    if existing_item_id is not None:
        extra["existing_item_id"] = existing_item_id

    return Problem(
        409, "duplicate_media", "Already in the library", "A file with this SHA-256 is already in the library.",
        **extra,
    )


def _with_automatic_tags(category: TagName | None) -> Select[tuple[int]]:
    """The ids of the items with a tag the tagger gave, of a category or all."""
    # Not DISTINCT ids of links: SQLite would look up each link in the order of the index
    query = select(MediaItem.id).where(MediaItem.id.in_(select(item_tag.c.item_id).where(item_tag.c.origin == "auto")))
    if category is None:
        return query

    return query.where(MediaItem.id.in_(items_with_shared_tag(category)))


def _move_media(session: Session, namespace: str, old_id: int, new_id: int) -> None:
    """From one author, category or album to another, which some of them may have already; the albums an author was
    chosen for too. Does not commit."""
    if namespace == ALBUM_NAMESPACE:
        merge_albums(session, old_id, new_id)
        return

    if namespace == CATEGORY_NAMESPACE:
        session.execute(update(Media).where(Media.category_id == old_id).values(category_id=new_id))
        return

    for table, of in ((media_author, media_author.c.media_id), (album_author, album_author.c.album_id)):
        moved = select(of, literal(new_id)).where(table.c.author_id == old_id)
        session.execute(sqlite_insert(table).from_select([of.name, "author_id"], moved).on_conflict_do_nothing())
        session.execute(delete(table).where(table.c.author_id == old_id))


def _chunks(item_ids: Collection[int]) -> list[list[int]]:
    """So many that each fits into one statement."""
    ordered = sorted(item_ids)
    return [ordered[start:start + _IDS_AT_ONCE] for start in range(0, len(ordered), _IDS_AT_ONCE)]


def _changes_following(
    session: Session,
    item_rows: Sequence[MediaItem],
    additions: Collection[TagName],
    removals: Collection[TagName],
    rules: ChangeRules,
) -> list[TagChange]:
    """What a change of the tags they share means for variants nobody named: a new category takes the tagger's tags
    off each. Nobody is told of them, so nothing they have on their own refuses it."""
    rules = replace(rules, check=no_check, brought={})  # what they share has no origin
    current_tags = tags_with_origins_of(session, [media.id for media in item_rows])
    changes = [
        change_unless_conflicting(
            media.id, dict(current_tags.get(media.id, [])), list(additions), set(removals), rules
        )
        for media in item_rows
    ]
    return [change for change in changes if change is not None]


def _automatic_changes(changes: list[TagChange]) -> AutomaticChanges:
    namespaces = {tag.namespace for change in changes for tag in (*change.removed, *change.added)}
    return AutomaticChanges([change.item_id for change in changes], frozenset(namespaces))


def _check_kept(tags: list[TagName], chosen: list[TagName]) -> None:
    lost = next((value for value in chosen if value not in tags), None)
    if lost is not None:
        detail = f"{lost} cannot be kept: another of their tags implies another {lost.namespace}."
        raise Problem(409, "value_implied", "Their tags do not fit together", detail)
