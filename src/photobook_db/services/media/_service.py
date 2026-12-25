# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import logging
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import PurePosixPath
from typing import Literal

from sqlalchemy import ColumnElement, Select, and_, bindparam, delete, func, insert, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from photobook_db.db import Database, SettingsStore
from photobook_db.db.models import (
    MEDIA_KINDS, NOT_DELETED, Album, AutoTagBlock, Deletion, Media, Namespace, Tag, TagImplication, User, media_tag
)
from photobook_db.services.access import Restrictions
from photobook_db.services.albums import follow_renamed_tag, merge_into
from photobook_db.services.auth import UserInfo
from photobook_db.services.media._automatic_tags import (
    AutomaticChange,
    AutomaticChanges,
    CategoryRules,
    TaggingItem,
    may_add,
    may_take_back,
)
from photobook_db.services.media._merging import brought_tags, differing_values, stronger_origin
from photobook_db.services.storage import StorageService
from photobook_db.services.tags import (
    ALBUM_NAMESPACE,
    CATEGORY_NAMESPACE,
    COPYRIGHT_NAMESPACE,
    META_NAMESPACE,
    RATING_NAMESPACE,
    Owner,
    TagName,
    TagsService,
    MergedImplications,
    YEAR_TAG_PATTERN,
    is_tag,
    conflicting_values,
    implied_tags,
    merged_implications,
    normalized_tag_name,
    owner_copyright_tags,
    stored_implications,
    stored_tag_id,
    tag_id_query,
    with_owner,
    year_tag,
)
from photobook_db.utils.problems import Problem, validation_error
from photobook_db.utils.time import utc_now


@dataclass(frozen=True)
class NewMedia:
    sha256: str
    storage_path: str
    original_filename: str
    mime_type: str
    width: int
    height: int
    file_size: int
    taken_at: datetime  # local wall-clock time
    taken_at_source: str
    taken_at_utc_offset_minutes: int | None
    imported_by_user_id: int | None
    camera_make: str | None = None
    camera_model: str | None = None
    software: str | None = None
    media_kind: str = "image"  # or "video"; the rest only for videos
    duration_ms: int | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    bitrate: int | None = None
    frame_rate: float | None = None


@dataclass(frozen=True)
class MediaRecord:
    id: int
    sha256: str
    storage_path: str
    original_filename: str
    mime_type: str
    width: int
    height: int
    file_size: int
    taken_at: datetime
    taken_at_source: str
    taken_at_utc_offset_minutes: int | None
    imported_at: datetime
    updated_at: datetime
    imported_by_user_id: int | None
    tags: list[TagName]  # sorted by namespace, then name
    auto_tags: list[TagName]  # those of `tags` the tagger gave, in the same order
    revision: int = 0
    camera_make: str | None = None
    camera_model: str | None = None
    software: str | None = None
    media_kind: str = "image"
    duration_ms: int | None = None
    video_codec: str | None = None
    audio_codec: str | None = None  # None: no sound
    bitrate: int | None = None
    frame_rate: float | None = None
    variant_group: int | None = None  # not for users: VariantsService says which variants they see


_TAGGER_BATCH = 50  # items per transaction: the tagger's changes never hold up the users' for long
# Ids in one IN (...): SQLite takes 32,766 values in one statement unless built with more
_IDS_AT_ONCE = 10_000

# The gap between neighbours in an album: most moves change one row, and the album is renumbered when a gap runs out.
POSITION_STEP = 1024

# How long a deletion can be undone, unless the admin changes it; then its media are deleted for good.
DELETIONS_KEPT_DAYS_SETTING = "deletions_kept_days"
DEFAULT_DELETIONS_KEPT_DAYS = 7
DELETIONS_KEPT_DAYS_RANGE = (1, 365)
DELETION_PREVIEWS = 6  # media shown per deletion in the admin's history


@dataclass(frozen=True)
class KindSize:
    count: int
    file_size: int  # bytes, of all their files


@dataclass(frozen=True)
class DeletedItem:
    id: int
    original_filename: str


@dataclass(frozen=True)
class DeletionInfo:
    id: int
    username: str | None  # None: the user was removed since
    created_at: datetime
    expires_at: datetime
    items: list[DeletedItem]  # those still deleted

    @property
    def media_count(self) -> int:
        return len(self.items)

    @property
    def previews(self) -> list[DeletedItem]:
        """A few of its media, for thumbnails"""
        return self.items[:DELETION_PREVIEWS]


# Given the tags an item would have after a change; raises a Problem to cancel the whole change.
TagChangeCheck = Callable[[list[TagName]], None]

_logger = logging.getLogger(__name__)


MediaEvent = Literal["new", "file", "tags"]  # an item came (or came back), its file changed, a human changed its tags
Changer = Literal["user", "admin", "tagger"]  # who changes an item's tags


@dataclass(frozen=True)
class _TagChange:
    media_id: int
    removed: list[TagName]
    added: dict[TagName, str]  # with their origins
    marked: dict[TagName, str]  # tags the item keeps, with a new origin
    blocked: list[TagName]  # the tagger never adds them to the item again
    unblocked: list[TagName]


class MediaService:
    def __init__(
        self, database: Database, tags: TagsService, storage: StorageService, settings: SettingsStore
    ) -> None:
        self._database = database
        self._settings = settings
        self._listeners: list[Callable[[MediaEvent, list[int]], None]] = []
        self._tags = tags
        self._storage = storage

    def add_listener(self, listener: Callable[[MediaEvent, list[int]], None]) -> None:
        """Called with the ids of the media concerned, from the thread that changed them, maybe just before the commit;
        not for the tagger's own changes. It must return at once."""
        self._listeners.append(listener)

    def _tell(self, event: MediaEvent, media_ids: list[int]) -> None:
        if media_ids:
            for listener in self._listeners:
                listener(event, media_ids)

    def get_media(self, media_id: int) -> MediaRecord:
        with self._database.session() as session:
            media = session.get(Media, media_id)
            if media is None:
                raise Problem(404, "not_found", "Not found")

            return _record(session, media)

    def get_visible_media(self, media_id: int, restrictions: Restrictions) -> MediaRecord:
        """404 not_found also for a media item the user is restricted from: it behaves as if it did not exist."""
        if not self.is_visible(media_id, restrictions):
            raise Problem(404, "not_found", "Not found")

        return self.get_media(media_id)

    def is_visible(self, media_id: int, restrictions: Restrictions) -> bool:
        with self._database.session() as session:
            statement = select(Media.id).where(Media.id == media_id, restrictions.visible_media_filter())
            return session.scalar(statement) is not None

    def get_media_list(self, media_ids: list[int]) -> list[MediaRecord]:
        """In the order of `media_ids`; ids that do not exist are left out."""
        with self._database.session() as session:
            media_rows = {media.id: media for media in session.scalars(select(Media).where(Media.id.in_(media_ids)))}
            tags = _tags_with_origins_of(session, list(media_rows))
            return [
                _record_with_tags(media_rows[media_id], tags.get(media_id, []))
                for media_id in media_ids
                if media_id in media_rows
            ]

    def change_tags(
        self, media_id: int, add_tags: list[str], remove_tags: list[str], restrictions: Restrictions
    ) -> MediaRecord:
        """Removes, then adds tags (unknown tags are created). In a single-value namespace an added tag replaces
        the media item's current one. If its folder changes, the file is moved before this returns.
        Raises 404 not_found or 422 invalid_tag."""
        self.change_tags_of_many([media_id], add_tags, remove_tags, restrictions)
        return self.get_media(media_id)

    def change_tags_of_many(
        self, media_ids: list[int], add_tags: list[str], remove_tags: list[str], restrictions: Restrictions
    ) -> int:
        """One transaction: if anything fails, nothing changes; files are moved after the commit. Media the user is
        restricted from count as unknown. Raises 404 not_found without saying which id, 422 invalid_tag (also if a media
        item would become restricted), or 422 tag_read_only for a tag only the server sets."""
        additions = self._tags.resolve_tags(add_tags)
        removals = set(self._tags.with_stored_owners(self._tags.parse_tags(remove_tags)))
        self._tags.check_user_editable(removals)
        restrictions.check_tags_given(additions)
        removals = set(restrictions.visible_tags(removals))  # a hidden album keeps its media, and nothing tells
        unique_ids = list(dict.fromkeys(media_ids))
        with self._database.session() as session:
            media_rows = session.scalars(
                select(Media).where(Media.id.in_(unique_ids), restrictions.visible_media_filter())
            ).all()
            if len(media_rows) != len(unique_ids):
                raise Problem(404, "not_found", "Not found", "One of the photos or videos does not exist.")

            changed_ids = self._change_tags(
                session, media_rows, unique_ids, additions, removals, restrictions.check_tags_allowed, by="user"
            )
            session.commit()

        self._move_files_to_layout(changed_ids)
        return len(unique_ids)

    def set_meta_tags(self, media_id: int, meta_tags: list[TagName]) -> None:
        """The file's; its year stays. No restrictions apply: they describe the file, and no user asked for them. Raises
        404 not_found."""
        with self._database.session() as session:
            media = session.get(Media, media_id)
            if media is None:
                raise Problem(404, "not_found", "Not found")

            meta_tags = [*meta_tags, year_tag(media.taken_at)]
            current = _tags_of(session, [media_id]).get(media_id, [])
            outdated = {tag for tag in current if tag.namespace == META_NAMESPACE and tag not in meta_tags}
            self._change_tags(session, [media], [media_id], meta_tags, outdated, _no_check)
            session.commit()

    def ids_without_meta_tags(self) -> list[int]:
        """Whose files were not read for them; the year does not come from there."""
        has_meta_tag = (
            select(media_tag.c.media_id)
            .join(Tag, Tag.id == media_tag.c.tag_id)
            .join(Namespace, Namespace.id == Tag.namespace_id)
            .where(
                Namespace.name == META_NAMESPACE,
                Tag.name.op("NOT GLOB")(YEAR_TAG_PATTERN),
                media_tag.c.media_id == Media.id,
            )
            .exists()
        )
        with self._database.session() as session:
            return list(session.scalars(select(Media.id).where(~has_meta_tag).order_by(Media.id)))

    def replace_tag(self, old_tag: TagName, new_tag: TagName | None) -> list[int]:
        """Every media item with old_tag gets new_tag instead (a rename, or a merge if new_tag exists), or loses it if
        new_tag is None; then old_tag is deleted, in one transaction. Implications follow as merged_implications()
        says, and the media of both tags get what the new tag implies then; a deleted tag's implications go first.
        Files are not moved: returns the changed media ids, for a relayout. The new tag keeps the time the old one was
        added; a media item that had both keeps the new one's. A renamed album keeps its order and all said about it; a
        merged one's media follow the other album's, in their order, as do its tags. Raises 404 not_found."""
        with self._database.session() as session:
            old_tag_id = session.scalar(tag_id_query(is_tag(old_tag)))
            if old_tag_id is None:
                raise Problem(404, "not_found", "Tag not found")

            additions = [] if new_tag is None else [new_tag]
            is_merge = new_tag is not None and session.scalar(tag_id_query(is_tag(new_tag))) is not None
            # The new tag exists afterwards, even if no media item had the old one.
            new_tag_ids = _tag_ids(session, additions)
            _keep_level(session, old_tag_id, new_tag_ids)
            tagged_ids = select(media_tag.c.media_id).where(media_tag.c.tag_id == old_tag_id)
            media_rows = session.scalars(select(Media).where(Media.id.in_(tagged_ids))).all()
            added_times = _added_times(session, old_tag_id)
            had_new_tag = set(_added_times(session, new_tag_ids[0])) if new_tag_ids else set()
            old_order = _album_order(session, old_tag_id)
            if new_tag is None:
                _delete_implications(session, [old_tag_id])
            else:
                # The media of the new tag too: it may imply more now.
                tagged_ids = select(media_tag.c.media_id).where(media_tag.c.tag_id.in_([old_tag_id, *new_tag_ids]))
                media_rows = session.scalars(select(Media).where(Media.id.in_(tagged_ids))).all()
                self._move_implications(session, old_tag, new_tag, old_tag_id, new_tag_ids[0], tagged_ids)
                _move_blocks(session, old_tag_id, new_tag_ids[0])
            merged = None if new_tag is None else (old_tag, new_tag)
            changed_ids = self._change_tags(
                session, media_rows, tagged_ids, additions, {old_tag}, _no_check, merged=merged
            )
            if new_tag is not None:
                changed_ids += self._settle_blocks(session, new_tag, new_tag_ids[0])
            if new_tag_ids:
                kept = [
                    {"link_media_id": media_id, "link_tag_id": new_tag_ids[0], "kept_added_at": added_at}
                    for media_id, added_at in added_times.items()
                    if media_id not in had_new_tag
                ]
                _set_added_times(session, kept)
                moved = [media_id for media_id in old_order if media_id not in had_new_tag]
                # A rename keeps the positions; a merge puts the media after the other album's.
                _place(session, new_tag_ids[0], moved, kept=None if had_new_tag else old_order)

            if new_tag_ids and old_tag.namespace == ALBUM_NAMESPACE:
                (merge_into if is_merge else follow_renamed_tag)(session, old_tag_id, new_tag_ids[0])

            if new_tag_ids:  # a renamed rating stays a user's highest, and the albums'
                limited = update(User).where(User.max_rating_id == old_tag_id)
                session.execute(limited.values(max_rating_id=new_tag_ids[0]))
                rated = update(Album).where(Album.rating_id == old_tag_id)
                session.execute(rated.values(rating_id=new_tag_ids[0]))

            session.execute(delete(Tag).where(Tag.id == old_tag_id))
            session.commit()

        return changed_ids

    def _settle_blocks(self, session: Session, tag: TagName, tag_id: int) -> list[int]:
        """After a merge brought blocks and tags of the tag together: a block goes where a human gave the tag, and the
        tagger's tag goes where it is blocked. Returns the ids of the media whose tags changed."""
        table = AutoTagBlock.__table__
        links = media_tag.c
        given = select(links.media_id).where(links.tag_id == tag_id, links.origin != "auto")
        session.execute(delete(table).where(table.c.tag_id == tag_id, table.c.media_id.in_(given)))
        blocked = select(table.c.media_id).where(table.c.tag_id == tag_id)
        # Where it is still blocked, only the tagger gave the tag: those blocks where a human did went just above
        automatic = select(links.media_id).where(links.tag_id == tag_id, links.media_id.in_(blocked))
        media_rows = session.scalars(select(Media).where(Media.id.in_(automatic))).all()
        return self._change_tags(session, media_rows, automatic, [], {tag}, _no_check)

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
            tagged_ids = select(media_tag.c.media_id).where(media_tag.c.tag_id.in_(tag_ids)).distinct()
            media_rows = session.scalars(select(Media).where(Media.id.in_(tagged_ids))).all()
            removals = {TagName(namespace, name, owner) for _tag_id, name, owner in rows}
            _delete_implications(session, tag_ids)
            changed_ids = self._change_tags(session, media_rows, tagged_ids, [], removals, _no_check)
            session.execute(delete(Tag).where(Tag.id.in_(tag_ids)))
            session.commit()

        return changed_ids

    def delete_media(self, media_ids: list[int], user: UserInfo, restrictions: Restrictions) -> int:
        """Hides them from everyone as one deletion, which the admin can undo until it is deleted for good; their
        files, tags and album places stay meanwhile. Raises 403 delete_not_allowed without the user's delete
        permission. All or nothing: raises 404 not_found, without saying which id, for one the user cannot see, also
        one deleted already. Gives how many were deleted."""
        if not user.may_delete_media:
            raise Problem(
                403,
                "delete_not_allowed",
                "Not allowed to delete",
                "An admin can allow your account to delete photos and videos.",
            )

        unique_ids = list(dict.fromkeys(media_ids))
        with self._database.session() as session:
            _delete(session, unique_ids, user, restrictions)
            session.commit()

        return len(unique_ids)

    def differing_values(self, media_id: int, other_ids: list[int]) -> dict[str, list[TagName]]:
        """What merge_duplicates() needs a choice for: by namespace with one value per item, the values these have, if
        there are several, the suggested one first."""
        with self._database.session() as session:
            return self._differing_values(_tags_with_origins_of(session, [media_id, *other_ids]), media_id, other_ids)

    def merge_duplicates(
        self, media_id: int, other_ids: list[int], chosen: dict[str, TagName], user: UserInfo
    ) -> None:
        """For the admin: the item gets the others' tags, as brought_tags() says, and their places in the albums it is
        not in; the others are deleted as one deletion. All or nothing: raises 404 not_found for one that does not
        exist or is deleted, 409 value_not_chosen without one of differing_values() for each namespace there, 409
        value_implied if another of the tags implies another value, and what a change of tags raises."""
        everything = Restrictions([])
        with self._database.session() as session:
            _delete(session, other_ids, user, everything)  # first, for the write lock
            media = session.scalar(select(Media).where(Media.id == media_id, NOT_DELETED))
            if media is None:
                raise Problem(404, "not_found", "Not found", "One of the photos or videos does not exist.")

            tags = _tags_with_origins_of(session, [media_id, *other_ids])
            differing = self._differing_values(tags, media_id, other_ids)
            if any(chosen.get(namespace) not in values for namespace, values in differing.items()):
                raise Problem(409, "value_not_chosen", "Their tags differ", "Choose the value to keep.")

            kept = dict(tags.get(media_id, []))
            brought = brought_tags(
                kept,
                [dict(tags.get(other, [])) for other in other_ids],
                {namespace: chosen[namespace] for namespace in differing},
                _blocks_of(session, [media_id]).get(media_id, set()),
            )
            changed_ids = self._change_tags(
                session, [media], [media_id], list(brought), set(), _no_check, brought=brought
            )
            _check_kept(_tags_of(session, [media_id])[media_id], [chosen[namespace] for namespace in differing])
            _take_album_places(session, media_id, other_ids, [tag for tag in brought if tag not in kept])
            session.commit()

        self._move_files_to_layout(changed_ids)

    def _differing_values(
        self, tags: dict[int, list[tuple[TagName, str]]], media_id: int, other_ids: list[int]
    ) -> dict[str, list[TagName]]:
        kept, *others = (dict(tags.get(one, [])) for one in (media_id, *other_ids))
        return differing_values(kept, others, self._tags.single_value_namespace_names(), self._tags.ratings())

    def deletions_kept_days(self) -> int:
        """How long a deletion can be undone"""
        stored_days = self._settings.get(DELETIONS_KEPT_DAYS_SETTING)
        return DEFAULT_DELETIONS_KEPT_DAYS if stored_days is None else stored_days

    def set_deletions_kept_days(self, days: int) -> None:
        """Counts for what is deleted already too. Raises 422 validation_error."""
        _check_deletions_kept_days(days)
        self._settings.set(DELETIONS_KEPT_DAYS_SETTING, days)

    def media_ended_by(self, days: int) -> int:
        """How many deleted media could no longer be brought back if deletions were kept for `days`, but can be now.
        Raises 422 validation_error."""
        _check_deletions_kept_days(days)
        now = utc_now()
        query = (
            select(func.count(Media.id))
            .join(Deletion, Media.deletion_id == Deletion.id)
            .where(Deletion.created_at <= now - timedelta(days=days), ~_is_over(self._kept_for(), now))
        )
        with self._database.session() as session:
            return session.scalar(query) or 0

    def _kept_for(self) -> timedelta:
        return timedelta(days=self.deletions_kept_days())

    def list_deletions(self) -> list[DeletionInfo]:
        """Those that can still be undone; the first to be deleted for good first, i.e. the oldest"""
        kept_for = self._kept_for()
        with self._database.session() as session:
            rows = session.execute(
                select(Deletion, User.username)
                .outerjoin(User, User.id == Deletion.user_id)
                .where(~_is_over(kept_for, utc_now()))
                .order_by(Deletion.created_at, Deletion.id)
            ).all()
            items: dict[int, list[DeletedItem]] = {}
            for media_id, filename, deletion_id in session.execute(
                select(Media.id, Media.original_filename, Media.deletion_id)
                .where(Media.deletion_id.is_not(None))
                .order_by(Media.id)
            ):
                items.setdefault(deletion_id, []).append(DeletedItem(media_id, filename))

            return [
                DeletionInfo(
                    deletion.id, username, deletion.created_at, _expiry(deletion, kept_for),
                    items.get(deletion.id, []),
                )
                for deletion, username in rows
            ]

    def undo_deletion(self, deletion_id: int) -> int:
        """Its media come back as they were, with their tags and album places; tags an admin deleted meanwhile
        stay gone. Raises 404 not_found, also once it has expired. Gives how many came back."""
        kept_for = self._kept_for()
        with self._database.session() as session:
            deletion = session.get(Deletion, deletion_id)
            if deletion is None or _expiry(deletion, kept_for) <= utc_now():
                raise Problem(404, "not_found", "Not found", "This deletion was undone or is deleted for good.")

            restored_ids = list(session.scalars(select(Media.id).where(Media.deletion_id == deletion_id)))
            session.execute(update(Media).where(Media.deletion_id == deletion_id).values(deletion_id=None))
            session.delete(deletion)
            session.commit()

        self._tell("new", restored_ids)
        return len(restored_ids)

    def undo_media_deletion(
        self, media_id: int, add_tags: Sequence[TagName] = (), check: TagChangeCheck | None = None
    ) -> None:
        """Brings back one media item of a deletion; the rest stay deleted, and the deletion goes with its last one.
        add_tags are added in the same transaction: if `check` or an implication refuses them, nothing comes back.
        Raises 404 not_found for one that is not deleted, then what change_tags() raises."""
        kept_for = self._kept_for()
        with self._database.session() as session:
            media = session.get(Media, media_id)
            if media is None or media.deletion_id is None:
                raise Problem(404, "not_found", "Not found", "This photo or video is not deleted.")

            deletion = session.get_one(Deletion, media.deletion_id)
            if _expiry(deletion, kept_for) <= utc_now():
                raise Problem(404, "not_found", "Not found", "This photo or video is deleted for good.")

            media.deletion_id = None
            session.flush()  # holds the write lock, so the count below cannot change before the commit
            if not session.scalar(select(func.count()).where(Media.deletion_id == deletion.id)):
                session.delete(deletion)

            changed_ids = self._change_tags(
                session, [media], [media_id], list(add_tags), set(), check or _no_check, by="user"
            )
            session.commit()

        self._tell("new", [media_id])
        self._move_files_to_layout(changed_ids)

    def end_deletion(self, deletion_id: int, created_at: datetime) -> None:
        """Its media can no longer be brought back and wait for the cleanup, without the days they had left.
        created_at: of the deletion the admin saw, as a later one may get the id of one that is gone. Raises
        404 not_found, also once it has expired."""
        kept_for = self._kept_for()
        with self._database.session() as session:
            deletion = session.get(Deletion, deletion_id)
            if (
                deletion is None
                or deletion.created_at != created_at
                or _expiry(deletion, kept_for) <= utc_now()
            ):
                raise Problem(404, "not_found", "Not found", "This deletion was undone or is deleted for good.")

            deletion.delete_now = True
            session.commit()

    def end_media_deletion(self, media_id: int, created_at: datetime) -> None:
        """end_deletion() for one media item; the rest of its deletion can still be brought back. Raises 404 not_found
        for one that is not deleted, or whose deletion has expired."""
        kept_for = self._kept_for()
        with self._database.session() as session:
            media = session.get(Media, media_id)
            if media is None or media.deletion_id is None:
                raise Problem(404, "not_found", "Not found", "This photo or video is not deleted.")

            deletion = session.get_one(Deletion, media.deletion_id)
            if deletion.created_at != created_at or _expiry(deletion, kept_for) <= utc_now():
                raise Problem(404, "not_found", "Not found", "This photo or video is deleted for good.")

            own_deletion = Deletion(user_id=deletion.user_id, created_at=deletion.created_at, delete_now=True)
            session.add(own_deletion)
            session.flush()
            media.deletion_id = own_deletion.id
            session.flush()
            if not session.scalar(select(func.count()).where(Media.deletion_id == deletion.id)):
                session.delete(deletion)

            session.commit()

    def move_in_album(
        self, album: str, media_ids: list[int], before_media_id: int | None, restrictions: Restrictions
    ) -> None:
        """Puts media_ids, in this order, just before before_media_id, or at the album's end for None. Media the user
        cannot see keep their places, between the same neighbours. Raises 404 not_found, without saying which, for an
        id that is not in the album or that the user cannot see; 422 validation_error for an id given twice, or
        before_media_id among the moved ones."""
        if len(set(media_ids)) != len(media_ids):
            raise validation_error("body.media_ids", "Each photo or video once")

        if before_media_id in media_ids:
            raise validation_error("body.before_media_id", "Not one of the photos and videos that move")

        if normalized_tag_name(album) in restrictions.hidden_albums:
            raise Problem(404, "not_found", "Not found", "A photo or video is not in this album.")

        links = media_tag.c
        with self._database.session() as session:
            album_tag = session.scalar(
                tag_id_query(Namespace.name == ALBUM_NAMESPACE, Tag.name == normalized_tag_name(album))
            )
            order = session.execute(
                select(links.media_id, links.position)
                .where(links.tag_id == album_tag)
                .order_by(links.position, links.media_id)
            ).all()
            named = set(media_ids) | ({before_media_id} if before_media_id is not None else set())
            visible = set(
                session.scalars(select(Media.id).where(Media.id.in_(named), restrictions.visible_media_filter()))
            )
            if album_tag is None or not named <= {media_id for media_id, _position in order} or not named <= visible:
                raise Problem(404, "not_found", "Not found", "A photo or video is not in this album.")

            moving = set(media_ids)
            rest = [(media_id, position) for media_id, position in order if media_id not in moving]
            index = len(rest) if before_media_id is None else [media_id for media_id, _ in rest].index(before_media_id)
            new_positions = _positions_between(rest, index, len(media_ids))
            if new_positions is None:  # no room left in the gap: the whole album, numbered afresh
                before, after = [media_id for media_id, _ in rest[:index]], [media_id for media_id, _ in rest[index:]]
                in_order = before + media_ids + after
                placed = {media_id: POSITION_STEP * number for number, media_id in enumerate(in_order, start=1)}
            else:
                placed = dict(zip(media_ids, new_positions, strict=True))

            is_link = and_(links.media_id == bindparam("link_media_id"), links.tag_id == album_tag)
            session.execute(
                update(media_tag).where(is_link).values(position=bindparam("new_position")),
                [{"link_media_id": media_id, "new_position": position} for media_id, position in placed.items()],
            )
            session.commit()

    def deletion_expiry(self, media_id: int) -> datetime | None:
        """When the media item's deletion can no longer be undone; None if it is not deleted (or unknown)."""
        kept_for = self._kept_for()
        with self._database.session() as session:
            deletion = session.scalar(
                select(Deletion).join(Media, Media.deletion_id == Deletion.id).where(Media.id == media_id)
            )
            return None if deletion is None else _expiry(deletion, kept_for)

    def is_deletion_over(self, media_id: int) -> bool:
        """Deleted, and too long ago to be undone"""
        expiry = self.deletion_expiry(media_id)
        return expiry is not None and expiry <= utc_now()

    def expired_deletion_ids(self) -> list[int]:
        """Oldest first"""
        expired = _is_over(self._kept_for(), utc_now())
        with self._database.session() as session:
            return list(session.scalars(select(Deletion.id).where(expired).order_by(Deletion.created_at, Deletion.id)))

    def media_ids_of_deletion(self, deletion_id: int) -> list[int]:
        with self._database.session() as session:
            return list(session.scalars(select(Media.id).where(Media.deletion_id == deletion_id).order_by(Media.id)))

    def remove_media_record(self, media_id: int) -> None:
        """For good, with its tag links and file moves; its file and previews are the caller's."""
        with self._database.session() as session:
            session.execute(delete(Media).where(Media.id == media_id))
            session.commit()

    def remove_deletion(self, deletion_id: int) -> None:
        """Once its media are gone; the database refuses while any still point to it."""
        with self._database.session() as session:
            session.execute(delete(Deletion).where(Deletion.id == deletion_id))
            session.commit()

    def get_deleted_media(self, media_id: int) -> MediaRecord:
        """Only the admin's history shows deleted media. Raises 404 not_found for one that is not deleted, or whose
        deletion has expired."""
        is_listed = ~_is_over(self._kept_for(), utc_now())
        with self._database.session() as session:
            media = session.scalar(
                select(Media).join(Deletion, Media.deletion_id == Deletion.id).where(Media.id == media_id, is_listed)
            )
            if media is None:
                raise Problem(404, "not_found", "Not found")

            return _record(session, media)

    def library_size(self) -> dict[str, KindSize]:
        """By media kind, "image" and "video"; without deleted media"""
        query = select(Media.media_kind, func.count(), func.sum(Media.file_size)).where(NOT_DELETED)
        with self._database.session() as session:
            rows = session.execute(query.group_by(Media.media_kind)).all()

        return dict.fromkeys(MEDIA_KINDS, KindSize(0, 0)) | {kind: KindSize(count, size) for kind, count, size in rows}

    def all_media_ids(self) -> list[int]:
        with self._database.session() as session:
            return list(session.scalars(select(Media.id).order_by(Media.id)))

    def all_image_ids(self) -> list[int]:
        """Deleted ones too: they may come back."""
        with self._database.session() as session:
            return list(session.scalars(select(Media.id).where(Media.media_kind == "image").order_by(Media.id)))

    def set_camera_info(
        self, media_id: int, camera_make: str | None, camera_model: str | None, software: str | None
    ) -> None:
        """What was in the file all along: the item does not count as changed."""
        values = {"camera_make": camera_make, "camera_model": camera_model, "software": software}
        with self._database.session() as session:
            session.execute(update(Media).where(Media.id == media_id).values(values))
            session.commit()

    def all_sha256(self) -> list[str]:
        """Of every stored file, deleted ones too: they may come back."""
        with self._database.session() as session:
            return list(session.scalars(select(Media.sha256)))

    def move_file_to_layout(self, media_id: int) -> bool:
        """False if the file was there already. Raises 404 not_found, or OSError if moving fails; the file then stays
        where the database says."""
        with self._storage.changing_files():  # read where the file is under the lock: another move may be running
            record = self.get_media(media_id)
            current_path = PurePosixPath(record.storage_path)
            return self._storage.move_to_layout(record.id, current_path, record.tags, record.taken_at) != current_path

    def record_file_change(self, media_id: int, width: int, height: int, file_size: int) -> MediaRecord:
        """The sha256 stays the uploaded file's."""
        with self._database.session() as session:
            session.execute(
                update(Media)
                .where(Media.id == media_id)
                .values(
                    width=width,
                    height=height,
                    file_size=file_size,
                    revision=Media.revision + 1,
                    updated_at=utc_now(),
                )
            )
            session.commit()

        self._tell("file", [media_id])
        return self.get_media(media_id)

    def find_id_by_sha256(self, sha256: str) -> int | None:
        with self._database.session() as session:
            return session.scalar(select(Media.id).where(Media.sha256 == sha256))

    def create_media(self, new_media: NewMedia, tags: list[TagName]) -> MediaRecord:
        """tags: those given; it gets completed_tags(tags). Raises 409 duplicate_media if the SHA-256 exists, also when
        another upload was a moment faster."""
        now = utc_now()
        media = Media(**vars(new_media), imported_at=now, updated_at=now)
        with self._database.session() as session:
            session.add(media)
            try:
                session.flush()
            except IntegrityError:
                session.rollback()
                existing_media_id = self.find_id_by_sha256(new_media.sha256)
                if existing_media_id is None:
                    raise  # not a duplicate media item: the storage path is taken, a mistake of the caller

                raise duplicate_media(new_media.sha256, existing_media_id) from None

            completed = self.completed_tags(tags)
            if completed:
                rows = _new_links(session, [(media.id, tag_id) for tag_id in _tag_ids(session, completed)])
                origins = ["owner" if _follows_from_owners(tag, tags) else "user" for tag in completed]
                session.execute(insert(media_tag), [{**row, "origin": origin} for row, origin in zip(rows, origins)])

            session.commit()
            record = _record(session, media)

        self._tell("new", [record.id])
        return record

    def _change_tags(
        self,
        session: Session,
        media_rows: Sequence[Media],
        media_ids: list[int] | Select[tuple[int]],
        additions: list[TagName],
        removals: set[TagName],
        check: TagChangeCheck,
        by: Changer = "admin",
        merged: tuple[TagName, TagName] | None = None,
        brought: dict[TagName, str] | None = None,
    ) -> list[int]:
        """Does not commit. Returns the ids of the media whose tags changed. merged: (old tag, new tag), the new one
        replacing the old one, with the stronger origin of the two. brought: additions that keep these origins."""
        rules = replace(self._rules(session, check, by, merged), brought=brought or {})
        current_tags = _tags_with_origins_of(session, media_ids)
        changes = [
            change
            for media in media_rows
            if (change := _tag_change(media.id, dict(current_tags.get(media.id, [])), additions, removals, rules))
        ]
        _save_tag_changes(session, changes)
        changed_ids = [change.media_id for change in changes]
        self._tell("tags", changed_ids)  # a user's or an admin's: the tagger's own go another way
        return changed_ids

    def tagging_items(self, category: TagName, media_ids: Collection[int] | None = None) -> list[TaggingItem]:
        """The category's items that are not deleted, all or those of `media_ids`, in the order they were imported."""
        of_category = select(Media.id).where(Media.id.in_(_media_of_category(category)), NOT_DELETED)
        if media_ids is None:
            queries = [of_category]
        else:
            queries = [of_category.where(Media.id.in_(chunk)) for chunk in _chunks(media_ids)]

        rows: list[Media] = []
        tags: dict[int, list[tuple[TagName, str]]] = {}
        blocks: dict[int, set[TagName]] = {}
        with self._database.session() as session:
            for ids in queries:
                rows += session.scalars(select(Media).where(Media.id.in_(ids))).all()
                tags |= _tags_with_origins_of(session, ids)
                blocks |= _blocks_of(session, ids)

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

    def categories_of(self, media_ids: Collection[int]) -> dict[int, TagName]:
        """Of those of the media that have a category and are not deleted."""
        query = (
            select(media_tag.c.media_id, Tag.name)
            .join(Tag, Tag.id == media_tag.c.tag_id)
            .join(Namespace, Namespace.id == Tag.namespace_id)
            .join(Media, Media.id == media_tag.c.media_id)
            .where(Namespace.name == CATEGORY_NAMESPACE, NOT_DELETED)
        )
        with self._database.session() as session:
            return {
                media_id: TagName(CATEGORY_NAMESPACE, name)
                for chunk in _chunks(media_ids)
                for media_id, name in session.execute(query.where(media_tag.c.media_id.in_(chunk)))
            }

    def _rules(
        self, session: Session, check: TagChangeCheck, by: Changer, merged: tuple[TagName, TagName] | None = None
    ) -> "_ChangeRules":
        single_value = self._tags.single_value_namespace_names()
        ratings = self._tags.ratings()
        default_rating = ratings[0] if ratings else None
        return _ChangeRules(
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
        saved: list[_TagChange] = []
        for start in range(0, len(changes), _TAGGER_BATCH):
            batch = changes[start:start + _TAGGER_BATCH]
            with self._database.session() as session:
                saved += self._apply_automatic_batch(session, batch, restrictions, category)
                session.commit()

        return _automatic_changes(saved)

    def _apply_automatic_batch(
        self, session: Session, batch: Sequence[AutomaticChange], restrictions: Restrictions, category: CategoryRules
    ) -> list[_TagChange]:
        rules = self._rules(session, _no_check, "tagger")
        media_ids = [wanted.media_id for wanted in batch]
        present = set(session.scalars(
            select(Media.id).where(
                Media.id.in_(media_ids), Media.id.in_(_media_of_category(category.category)), NOT_DELETED
            )
        ))
        current_tags = _tags_with_origins_of(session, media_ids)
        blocks = _blocks_of(session, media_ids)
        changes: list[_TagChange] = []
        for wanted in batch:
            old_tags = dict(current_tags.get(wanted.media_id, []))
            if wanted.media_id not in present or not category.skip.is_visible(old_tags):
                continue

            blocked = blocks.get(wanted.media_id, set())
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
            change = _change_unless_conflicting(wanted.media_id, old_tags, added, taken_back, rules)
            if change is not None:
                changes.append(change)

        _save_tag_changes(session, changes)
        return changes

    def remove_automatic_tags(self, category: TagName | None = None) -> AutomaticChanges:
        """Every tag the tagger gave to the items of a category, or to all items, also those that restrictions name:
        auto tagging was turned off. Tags a human kept stay, and so do the blocks. In short transactions; files are not
        moved: returns what changed, for a relayout."""
        with self._database.session() as session:
            media_ids = list(session.scalars(_with_automatic_tags(category).order_by(media_tag.c.media_id)))

        saved: list[_TagChange] = []
        for start in range(0, len(media_ids), _TAGGER_BATCH):
            batch = media_ids[start:start + _TAGGER_BATCH]
            with self._database.session() as session:
                rules = self._rules(session, _no_check, "admin")
                current_tags = _tags_with_origins_of(session, batch)
                changes: list[_TagChange] = []
                for media_id in batch:
                    old_tags = dict(current_tags.get(media_id, []))
                    automatic = {tag for tag, origin in old_tags.items() if origin == "auto"}
                    change = _change_unless_conflicting(media_id, old_tags, [], automatic, rules)
                    if change is not None:
                        changes.append(change)

                _save_tag_changes(session, changes)
                session.commit()
                saved += changes

        return _automatic_changes(saved)

    def count_items_with_automatic_tags(self, category: TagName | None = None) -> int:
        """Of a category, or of all items; deleted ones too, as removing their automatic tags takes them too."""
        with self._database.session() as session:
            return session.scalar(select(func.count()).select_from(_with_automatic_tags(category).subquery())) or 0

    def completed_tags(self, tags: list[TagName], check: TagChangeCheck | None = None) -> list[TagName]:
        """The tags an item given these ends up with: also what they imply, their owners and a rating, the most open
        one if they bring none. Raises what `check`
        raises (a user's restrictions), then 422 implication_conflict for two implied values of a single-value
        namespace: in this order, so that a user never learns of a tag the restrictions hide."""
        with self._database.session() as session:
            rules = self._rules(session, check or _no_check, "admin")

        return _completed(tags, rules, rules.default_rating)

    def complete_again(self, tag: TagName) -> list[int]:
        """Every item with the tag gets what its tags imply and bring now (an implication added, an owner's owner
        changed), in one transaction; files are not moved: returns the changed media ids, for a relayout. Raises 422
        implication_conflict, and then nothing changes."""
        with self._database.session() as session:
            tag_id = tag_id_query(is_tag(tag)).scalar_subquery()
            tagged_ids = select(media_tag.c.media_id).where(media_tag.c.tag_id == tag_id)
            media_rows = session.scalars(select(Media).where(Media.id.in_(tagged_ids))).all()
            changed_ids = self._change_tags(session, media_rows, tagged_ids, [], set(), _no_check)
            session.commit()

        return changed_ids

    def _move_implications(
        self,
        session: Session,
        old_tag: TagName,
        new_tag: TagName,
        old_tag_id: int,
        new_tag_id: int,
        media_ids: Select[tuple[int]],
    ) -> None:
        """The old tag's implications become the new tag's, as merged_implications() says. Does not commit."""
        merged = self._merge_plan(session, old_tag, new_tag, media_ids)
        table = TagImplication.__table__
        for tag, implied in merged.dropped:
            tag_id, implied_id = _tag_ids(session, [tag, implied])
            session.execute(delete(table).where(table.c.tag_id == tag_id, table.c.implied_tag_id == implied_id))
        # Moved, not added again: they keep the time they were added, so their order.
        session.execute(update(table).where(table.c.tag_id == old_tag_id).values(tag_id=new_tag_id))
        session.execute(update(table).where(table.c.implied_tag_id == old_tag_id).values(implied_tag_id=new_tag_id))

    def merge_plan(self, old_tag: TagName, new_tag: TagName) -> MergedImplications:
        """The implications replace_tag(old_tag, new_tag) would leave, and those it would drop; changes nothing."""
        with self._database.session() as session:
            tag_ids = tag_id_query(or_(is_tag(old_tag), is_tag(new_tag)))
            media_ids = select(media_tag.c.media_id).where(media_tag.c.tag_id.in_(tag_ids))
            return self._merge_plan(session, old_tag, new_tag, media_ids)

    def _merge_plan(
        self, session: Session, old_tag: TagName, new_tag: TagName, media_ids: Select[tuple[int]]
    ) -> MergedImplications:
        items = list(_tags_of(session, media_ids).values())
        return merged_implications(
            stored_implications(session), old_tag, new_tag, self._tags.single_value_namespace_names(), items
        )

    def _move_files_to_layout(self, media_ids: list[int]) -> None:
        """A failed move is logged; the file stays where the database says, and the tag change stays."""
        for media_id in media_ids:
            try:
                self.move_file_to_layout(media_id)
            except OSError as error:
                _logger.error("Could not move the file of media %s after a tag change: %s", media_id, error)


def _delete(session: Session, media_ids: list[int], user: UserInfo, restrictions: Restrictions) -> None:
    """As one deletion; does not commit. Raises 404 not_found for one the user cannot see."""
    deletion = Deletion(user_id=user.id, created_at=utc_now())
    session.add(deletion)
    session.flush()  # for its id, and the write lock: no one else deletes them between the check and the change
    deleted = session.execute(
        update(Media)
        .where(Media.id.in_(media_ids), restrictions.visible_media_filter())
        .values(deletion_id=deletion.id)
    ).rowcount
    if deleted != len(media_ids):
        raise Problem(404, "not_found", "Not found", "One of the photos or videos does not exist.")


def duplicate_media(sha256: str, existing_media_id: int | None) -> Problem:
    extra: dict[str, object] = {"sha256": sha256}
    if existing_media_id is not None:
        extra["existing_media_id"] = existing_media_id

    return Problem(
        409, "duplicate_media", "Already in the library", "A file with this SHA-256 is already in the library.",
        **extra,
    )


def _tags_after_change(
    current: list[TagName], additions: list[TagName], removals: set[TagName], single_value: set[str]
) -> list[TagName]:
    tags = [tag for tag in current if tag not in removals]
    for added in additions:
        if added.namespace in single_value:
            tags = [tag for tag in tags if tag.namespace != added.namespace]

        if added not in tags:
            tags.append(added)

    return tags


def _completed(tags: list[TagName], rules: "_ChangeRules", rating: TagName | None) -> list[TagName]:
    """The tags an item ends up with: also what they imply (an implied tag replaces the item's value of a
    single-value namespace), their owners, and `rating` if there is none among them. A removed implied tag comes back
    while a tag implying it stays. Checked as completed_tags() says."""
    implied = implied_tags(tags, rules.implications)
    if rating is not None and _rating_of([*tags, *implied]) is None:
        tags = [*tags, rating]
        implied = implied_tags(tags, rules.implications)

    completed = _with_owners(_tags_after_change(tags, implied, set(), rules.single_value), rules.copyright_owners)
    rules.check(completed)
    conflict = conflicting_values(implied, rules.single_value)
    if conflict is not None:
        namespace, values = conflict
        raise Problem(
            422,
            "implication_conflict",
            "Tags imply two values",
            f"These tags imply more than one {namespace}: {', '.join(str(value) for value in values)}.",
            namespace=namespace,
            tags=[str(value) for value in values],
        )

    return completed


def _rating_of(tags: Iterable[TagName]) -> TagName | None:
    return next((tag for tag in tags if tag.namespace == RATING_NAMESPACE), None)


@dataclass(frozen=True)
class _ChangeRules:
    """What each item's change needs, read once for all of them."""

    single_value: set[str]
    implications: dict[TagName, list[TagName]]
    check: TagChangeCheck
    by: Changer
    default_rating: TagName | None  # the most open one; None only in a library without ratings
    copyright_owners: dict[str, str]  # each copyright tag that has an owner, with its owner's name
    merged: tuple[TagName, TagName] | None = None
    brought: dict[TagName, str] = field(default_factory=dict)  # those of the additions that have an origin already


def _tag_change(
    media_id: int, old_tags: dict[TagName, str], additions: list[TagName], removals: set[TagName], rules: _ChangeRules
) -> "_TagChange | None":
    """None if nothing changes. A user adding a tag the tagger gave keeps it, and taking one off blocks it. A rating can
    be replaced, not taken off: without another it stays. Raises what _completed() raises."""
    by_user = rules.by == "user"
    # Those that follow from owners are found anew, in _completed()
    by_someone = [tag for tag, origin in old_tags.items() if origin != "owner"]
    if rules.merged is not None and rules.merged[0] not in by_someone:
        additions = [tag for tag in additions if tag.namespace != COPYRIGHT_NAMESPACE]
    changed = _tags_after_change(by_someone, additions, removals, rules.single_value)
    blocked: list[TagName] = []
    if by_user:
        changed, blocked = _without_automatic_implying(changed, old_tags, removals, rules.implications)

    rating = _rating_of(old_tags)
    if rating is None or (rating in removals and not by_user):
        rating = rules.default_rating
    new_tags = _completed(changed, rules, rating)
    # The category after the implications: one may bring another
    outdated = _of_the_old_category(old_tags, new_tags) - set(rules.brought) if rules.merged is None else set()
    if outdated:
        changed = [tag for tag in changed if tag not in outdated]
        new_tags = _completed(changed, rules, rating)
    origins = _origins(new_tags, _merged_origins(old_tags, rules), additions, rules.implications, rules.by)
    origins |= {tag: "owner" for tag in new_tags if _follows_from_owners(tag, changed)}
    if by_user:
        blocked += [
            tag for tag, origin in old_tags.items()
            if tag not in new_tags and origin in ("auto", "kept") and tag not in outdated
        ]

    change = _TagChange(
        media_id,
        removed=[tag for tag in old_tags if tag not in new_tags],
        added={tag: origins[tag] for tag in new_tags if tag not in old_tags},
        marked={tag: origins[tag] for tag in new_tags if tag in old_tags and origins[tag] != old_tags[tag]},
        blocked=list(dict.fromkeys(blocked)),
        unblocked=[tag for tag in new_tags if origins[tag] != "auto" and old_tags.get(tag, "auto") == "auto"],
    )
    return change if change.removed or change.added or change.marked else None


def _of_the_old_category(old_tags: dict[TagName, str], changed: list[TagName]) -> set[TagName]:
    """The tagger's tags, when the item's category changes: they were learned in the old one. Not when the category
    itself is renamed or merged."""
    old_category = {tag for tag in old_tags if tag.namespace == CATEGORY_NAMESPACE}
    new_category = {tag for tag in changed if tag.namespace == CATEGORY_NAMESPACE}
    if old_category == new_category:
        return set()

    return {tag for tag, origin in old_tags.items() if origin == "auto"}


def _change_unless_conflicting(
    media_id: int, old_tags: dict[TagName, str], additions: list[TagName], removals: set[TagName], rules: _ChangeRules
) -> "_TagChange | None":
    """For changes nobody waits for an answer to: without the additions if their implications give two values of a
    single-value namespace, and no change at all if the item's own tags do (until an admin settles it)."""
    for tried in (additions, []) if additions else ([],):
        try:
            return _tag_change(media_id, old_tags, tried, removals, rules)
        except Problem as problem:
            if problem.code != "implication_conflict":
                raise

    return None


def _without_automatic_implying(
    tags: list[TagName],
    old_tags: dict[TagName, str],
    removals: set[TagName],
    implications: dict[TagName, list[TagName]],
) -> tuple[list[TagName], list[TagName]]:
    """A removed tag that only tags the tagger gave imply would come back with them: they go too. Gives the tags left
    and the removed tags to block whatever their origin, as they would have come back (the tags that implied them are
    blocked as any tagger's tag a user's change takes off)."""
    blocked: list[TagName] = []
    for removed in removals:
        implying = [tag for tag in tags if removed in implied_tags([tag], implications)]
        if implying and all(old_tags.get(tag) == "auto" for tag in implying):
            tags = [tag for tag in tags if tag not in implying]
            blocked.append(removed)

    return tags, blocked


def _origins(
    tags: list[TagName],
    old_tags: dict[TagName, str],
    additions: list[TagName],
    implications: dict[TagName, list[TagName]],
    by: Changer,
) -> dict[TagName, str]:
    """A tag keeps its origin; a new one is the tagger's if it added it, else a human's ("user"); a user adding one the
    tagger gave keeps it. A tag that a human's tag implies is a human's too, another implied one the tagger's. Ratings
    are a human's, as the tagger never gives one; so are copyright tags that do not follow from owners."""
    origins: dict[TagName, str] = {}
    for tag in tags:
        if tag in additions:
            new_origin = "auto" if by == "tagger" else "user"
            origins[tag] = "kept" if by == "user" and old_tags.get(tag) == "auto" else old_tags.get(tag, new_origin)
        elif tag in old_tags:
            origins[tag] = old_tags[tag]

    by_humans = set(implied_tags([tag for tag, origin in origins.items() if origin != "auto"], implications))
    for tag in tags:
        if tag in by_humans and origins.get(tag, "auto") == "auto":
            origins[tag] = "user"
        elif tag not in origins or origins[tag] == "owner":
            origins[tag] = "user" if tag.namespace in (COPYRIGHT_NAMESPACE, RATING_NAMESPACE) else "auto"

    return origins


def _merged_origins(old_tags: dict[TagName, str], rules: _ChangeRules) -> dict[TagName, str]:
    """As if the item had the new tag, or those brought by its duplicates, with the stronger origin of the two."""
    if rules.brought:
        return old_tags | {
            tag: stronger_origin(origin, old_tags.get(tag, origin)) for tag, origin in rules.brought.items()
        }

    merged = rules.merged
    if merged is None or merged[0] not in old_tags:
        return old_tags

    old_tag, new_tag = merged
    origins = [old_tags[old_tag], old_tags.get(new_tag, "auto")]
    return {**old_tags, new_tag: stronger_origin(*origins)}


def _with_owners(tags: list[TagName], copyright_owners: dict[str, str]) -> list[TagName]:
    """With a copyright tag for the owner of each, and for that owner's owner, besides those set by hand. An owner given
    with its own owner among the tags is new: the stored ones do not know it yet."""
    owners = copyright_owners | {
        tag.name: tag.owner for tag in tags if tag.namespace == COPYRIGHT_NAMESPACE and tag.owner is not None
    }
    brought = [owner for tag in tags for owner in owner_copyright_tags(tag, owners)]
    return list(dict.fromkeys([*tags, *brought]))


def _follows_from_owners(tag: TagName, given: list[TagName]) -> bool:
    """For a tag _completed() gave: nobody set it by hand."""
    return tag.namespace == COPYRIGHT_NAMESPACE and tag not in given


def _keep_level(session: Session, old_tag_id: int, new_tag_ids: list[int]) -> None:
    """A renamed rating keeps its place in the order; one merged into another takes that one's."""
    level = session.scalar(select(Tag.level).where(Tag.id == old_tag_id))
    session.execute(update(Tag).where(Tag.id.in_(new_tag_ids), Tag.level.is_(None)).values(level=level))


def _delete_implications(session: Session, tag_ids: list[int]) -> None:
    """Of tags about to go, both ways, before their media lose them: else a tag implying one would put it back."""
    table = TagImplication.__table__
    session.execute(delete(table).where(or_(table.c.tag_id.in_(tag_ids), table.c.implied_tag_id.in_(tag_ids))))


def _no_check(_tags: list[TagName]) -> None:
    """Admins are never restricted."""


def _with_automatic_tags(category: TagName | None) -> Select[tuple[int]]:
    """The ids of the items with a tag the tagger gave, of a category or all."""
    links = media_tag.c
    query = select(links.media_id).where(links.origin == "auto").distinct()
    if category is None:
        return query

    return query.where(links.media_id.in_(_media_of_category(category)))


def _media_of_category(category: TagName) -> Select[tuple[int]]:
    """The ids of the media with that category tag, deleted ones too."""
    category_id = tag_id_query(is_tag(category)).scalar_subquery()
    return select(media_tag.c.media_id).where(media_tag.c.tag_id == category_id)


def _chunks(media_ids: Collection[int]) -> list[list[int]]:
    """So many that each fits into one statement."""
    ordered = sorted(media_ids)
    return [ordered[start:start + _IDS_AT_ONCE] for start in range(0, len(ordered), _IDS_AT_ONCE)]


def _automatic_changes(changes: list[_TagChange]) -> AutomaticChanges:
    namespaces = {tag.namespace for change in changes for tag in (*change.removed, *change.added)}
    return AutomaticChanges([change.media_id for change in changes], frozenset(namespaces))


def _save_tag_changes(session: Session, changes: list[_TagChange]) -> None:
    """In a few statements for all media, so that renaming a tag on thousands of media stays quick."""
    if not changes:
        return

    tags = list(dict.fromkeys(
        tag for change in changes for tag in [*change.removed, *change.added, *change.marked, *change.blocked]
    ))
    tag_ids = dict(zip(tags, _tag_ids(session, tags)))
    links = media_tag.c
    is_link = and_(links.media_id == bindparam("link_media_id"), links.tag_id == bindparam("link_tag_id"))
    removed_links = [
        {"link_media_id": change.media_id, "link_tag_id": tag_ids[tag]} for change in changes for tag in change.removed
    ]
    if removed_links:
        session.execute(delete(media_tag).where(is_link), removed_links)

    added = [(change.media_id, tag_ids[tag]) for change in changes for tag in change.added]
    if added:
        rows = _new_links(session, added)
        origins = [origin for change in changes for origin in change.added.values()]
        session.execute(insert(media_tag), [{**row, "origin": origin} for row, origin in zip(rows, origins)])

    marked = [
        {"link_media_id": change.media_id, "link_tag_id": tag_ids[tag], "new_origin": origin}
        for change in changes for tag, origin in change.marked.items()
    ]
    if marked:
        session.execute(update(media_tag).where(is_link).values(origin=bindparam("new_origin")), marked)

    _save_blocks(session, changes, tag_ids)

    # The media table itself, not the Media class: an ORM update would check every loaded Media object.
    media_columns = Media.__table__.c
    session.execute(
        update(Media.__table__).where(media_columns.id == bindparam("changed_id")).values(updated_at=utc_now()),
        [{"changed_id": change.media_id} for change in changes],
    )


def _save_blocks(session: Session, changes: list[_TagChange], tag_ids: dict[TagName, int]) -> None:
    table = AutoTagBlock.__table__  # the table itself: the ORM has no bulk delete with parameters
    blocks = [
        {"media_id": change.media_id, "tag_id": tag_ids[tag], "created_at": utc_now()}
        for change in changes for tag in change.blocked
    ]
    if blocks:
        session.execute(sqlite_insert(table).on_conflict_do_nothing(), blocks)

    # Each was added or marked, so its id is known
    unblocked = [
        {"block_media_id": change.media_id, "block_tag_id": tag_ids[tag]}
        for change in changes for tag in change.unblocked
    ]
    if unblocked:
        is_block = and_(table.c.media_id == bindparam("block_media_id"), table.c.tag_id == bindparam("block_tag_id"))
        session.execute(delete(table).where(is_block), unblocked)


def _blocks_of(session: Session, media_ids: list[int] | Select[tuple[int]]) -> dict[int, set[TagName]]:
    table = AutoTagBlock.__table__
    rows = session.execute(
        with_owner(
            select(table.c.media_id, Namespace.name, Tag.name, Owner.name)
            .join(Tag, Tag.namespace_id == Namespace.id)
            .join(table, table.c.tag_id == Tag.id)
        ).where(table.c.media_id.in_(media_ids))
    )
    blocks: dict[int, set[TagName]] = {}
    for media_id, namespace, name, owner in rows:
        blocks.setdefault(media_id, set()).add(TagName(namespace, name, owner))

    return blocks


def _move_blocks(session: Session, old_tag_id: int, new_tag_id: int) -> None:
    """Before the old tag goes, and its blocks with it; an item blocked from both keeps one block."""
    table = AutoTagBlock.__table__
    session.execute(
        update(table).where(table.c.tag_id == old_tag_id).values(tag_id=new_tag_id).prefix_with("OR IGNORE")
    )


def _new_links(session: Session, links: list[tuple[int, int]]) -> list[dict[str, object]]:
    """Rows for media_tag from (media id, tag id): in an album, each new one goes to the end, in the given order."""
    tag_ids = {tag_id for _media_id, tag_id in links}
    album_tag_ids = set(session.scalars(tag_id_query(Tag.id.in_(tag_ids), Namespace.name == ALBUM_NAMESPACE)))
    last_positions = dict(
        session.execute(
            select(media_tag.c.tag_id, func.max(media_tag.c.position))
            .where(media_tag.c.tag_id.in_(album_tag_ids))
            .group_by(media_tag.c.tag_id)
        ).all()
    )
    rows: list[dict[str, object]] = []
    for media_id, tag_id in links:
        position = None
        if tag_id in album_tag_ids:
            position = (last_positions.get(tag_id) or 0) + POSITION_STEP
            last_positions[tag_id] = position

        rows.append({"media_id": media_id, "tag_id": tag_id, "position": position})

    return rows


def _album_order(session: Session, tag_id: int) -> dict[int, int]:
    """Media id to position, in the album's order; empty for a tag that is no album."""
    links = media_tag.c
    rows = session.execute(
        select(links.media_id, links.position)
        .where(links.tag_id == tag_id, links.position.is_not(None))
        .order_by(links.position, links.media_id)
    ).all()
    return dict(rows)


def _place(session: Session, tag_id: int, media_ids: list[int], kept: dict[int, int] | None) -> None:
    """The album tag's links of media_ids get positions: the kept ones, else after its other media, in the order
    given. Nothing for a tag that is no album."""
    if not media_ids or not _is_album(session, tag_id):
        return

    links = media_tag.c
    if kept is not None:
        positions = [kept[media_id] for media_id in media_ids]
    else:
        last = session.scalar(
            select(func.max(links.position)).where(links.tag_id == tag_id, links.media_id.not_in(media_ids))
        )
        positions = [(last or 0) + POSITION_STEP * number for number in range(1, len(media_ids) + 1)]

    is_link = and_(links.media_id == bindparam("link_media_id"), links.tag_id == bindparam("link_tag_id"))
    session.execute(
        update(media_tag).where(is_link).values(position=bindparam("new_position")),
        [
            {"link_media_id": media_id, "link_tag_id": tag_id, "new_position": position}
            for media_id, position in zip(media_ids, positions, strict=True)
        ],
    )


def _check_kept(tags: list[TagName], chosen: list[TagName]) -> None:
    lost = next((value for value in chosen if value not in tags), None)
    if lost is not None:
        detail = f"{lost} cannot be kept: another of their tags implies another {lost.namespace}."
        raise Problem(409, "value_implied", "Their tags do not fit together", detail)


def _take_album_places(session: Session, media_id: int, other_ids: list[int], new_tags: list[TagName]) -> None:
    """In each album the item was just added to: the first place one of the others has there. They keep theirs too, for
    when they come back."""
    albums = [tag for tag in new_tags if tag.namespace == ALBUM_NAMESPACE]
    links = media_tag.c
    for tag_id in _tag_ids(session, albums):
        place = select(func.min(links.position)).where(links.tag_id == tag_id, links.media_id.in_(other_ids))
        session.execute(
            update(media_tag)
            .where(links.tag_id == tag_id, links.media_id == media_id)
            .values(position=session.scalar(place))
        )


def _is_album(session: Session, tag_id: int) -> bool:
    return session.scalar(tag_id_query(Tag.id == tag_id, Namespace.name == ALBUM_NAMESPACE)) is not None


def _added_times(session: Session, tag_id: int) -> dict[int, datetime]:
    links = media_tag.c
    return dict(session.execute(select(links.media_id, links.added_at).where(links.tag_id == tag_id)).all())


def _set_added_times(session: Session, times: list[dict[str, object]]) -> None:
    """Rows of link_media_id, link_tag_id and kept_added_at."""
    if times:
        links = media_tag.c
        is_link = and_(links.media_id == bindparam("link_media_id"), links.tag_id == bindparam("link_tag_id"))
        session.execute(update(media_tag).where(is_link).values(added_at=bindparam("kept_added_at")), times)


def _tag_ids(session: Session, tags: list[TagName]) -> list[int]:
    """Creates the tags that do not exist yet."""
    return [stored_tag_id(session, tag) for tag in dict.fromkeys(tags)]


def _record(session: Session, media: Media) -> MediaRecord:
    return _record_with_tags(media, _tags_with_origins_of(session, [media.id]).get(media.id, []))


def _tags_of(session: Session, media_ids: list[int] | Select[tuple[int]]) -> dict[int, list[TagName]]:
    return {
        media_id: [tag for tag, _origin in tags] for media_id, tags in _tags_with_origins_of(session, media_ids).items()
    }


def _tags_with_origins_of(
    session: Session, media_ids: list[int] | Select[tuple[int]]
) -> dict[int, list[tuple[TagName, str]]]:
    """A query for the ids avoids SQLite's limit on the number of values in one statement."""
    tag_rows = session.execute(
        with_owner(
            select(media_tag.c.media_id, Namespace.name, Tag.name, Owner.name, media_tag.c.origin)
            .join(Tag, Tag.namespace_id == Namespace.id)
            .join(media_tag, media_tag.c.tag_id == Tag.id)
        )
        .where(media_tag.c.media_id.in_(media_ids))
        .order_by(Namespace.name, Tag.name, Owner.name)  # SQLite sorts NULL first: a tag without owner first
    )
    tags: dict[int, list[tuple[TagName, str]]] = {}
    for media_id, namespace, name, owner, origin in tag_rows:
        tags.setdefault(media_id, []).append((TagName(namespace, name, owner), origin))

    return tags


def _automatic(tags: list[tuple[TagName, str]]) -> list[TagName]:
    """Those the tagger gave. A copyright tag nobody set by hand counts as given by the tagger unless a human gave one
    of its owner's tags, or of a game it owns (hero@sample_game for the studio); a meta tag describes the file, whoever
    added it."""
    games = {tag.name: tag.owner for tag, _origin in tags if tag.namespace == COPYRIGHT_NAMESPACE and tag.owner}
    owners_by_humans = {tag.owner for tag, origin in tags if tag.owner is not None and origin not in ("auto", "owner")}
    owners_by_humans |= {games[owner] for owner in owners_by_humans if owner in games}
    automatic = []
    for tag, origin in tags:
        if tag.namespace == COPYRIGHT_NAMESPACE:
            by_tagger = origin == "owner" and tag.name not in owners_by_humans
        else:
            by_tagger = origin == "auto" and tag.namespace != META_NAMESPACE

        if by_tagger:
            automatic.append(tag)

    return automatic


def _record_with_tags(media: Media, tags_with_origins: list[tuple[TagName, str]]) -> MediaRecord:
    tags = [tag for tag, _origin in tags_with_origins]
    return MediaRecord(
        id=media.id,
        sha256=media.sha256,
        storage_path=media.storage_path,
        original_filename=media.original_filename,
        mime_type=media.mime_type,
        width=media.width,
        height=media.height,
        file_size=media.file_size,
        taken_at=media.taken_at,
        taken_at_source=media.taken_at_source,
        taken_at_utc_offset_minutes=media.taken_at_utc_offset_minutes,
        imported_at=media.imported_at,
        updated_at=media.updated_at,
        imported_by_user_id=media.imported_by_user_id,
        tags=tags,
        auto_tags=_automatic(tags_with_origins),
        revision=media.revision,
        camera_make=media.camera_make,
        camera_model=media.camera_model,
        software=media.software,
        media_kind=media.media_kind,
        duration_ms=media.duration_ms,
        video_codec=media.video_codec,
        audio_codec=media.audio_codec,
        bitrate=media.bitrate,
        frame_rate=media.frame_rate,
        variant_group=media.variant_group,
    )


def _expiry(deletion: Deletion, kept_for: timedelta) -> datetime:
    return deletion.created_at if deletion.delete_now else deletion.created_at + kept_for


def _is_over(kept_for: timedelta, now: datetime) -> ColumnElement[bool]:
    """In SQL: the deletion can no longer be undone"""
    return or_(Deletion.delete_now, Deletion.created_at <= now - kept_for)


def _check_deletions_kept_days(days: int) -> None:
    fewest, most = DELETIONS_KEPT_DAYS_RANGE
    if not fewest <= days <= most:
        raise validation_error("days_in_recovery", f"From {fewest} to {most} days")


def _positions_between(order: list[tuple[int, int]], index: int, count: int) -> list[int] | None:
    """`count` positions in the gap before order[index] (after the last one if index is its length); None if the gap
    is too small."""
    low = order[index - 1][1] if index > 0 else 0
    if index == len(order):
        return [low + POSITION_STEP * number for number in range(1, count + 1)]

    high = order[index][1]
    step = (high - low) // (count + 1)
    if step < 1:
        return None

    return [low + step * number for number in range(1, count + 1)]
