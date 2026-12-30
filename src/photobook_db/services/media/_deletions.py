# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, delete, func, or_, select, update

from photobook_db.db import Database, SettingsStore, lock_for_writing
from photobook_db.db.models import Deletion, MediaItem, User
from photobook_db.services.access import Restrictions
from photobook_db.services.auth import UserInfo
from photobook_db.services.media._records import MediaRecord, record_of
from photobook_db.services.media._service import MediaService, delete_together
from photobook_db.services.media._tag_rules import TagChangeCheck, no_check
from photobook_db.services.tags import TagName
from photobook_db.utils.problems import Problem, validation_error
from photobook_db.utils.time import utc_now

# How long a deletion can be undone, unless the admin changes it; then its media are deleted for good.
DELETIONS_KEPT_DAYS_SETTING = "deletions_kept_days"
DEFAULT_DELETIONS_KEPT_DAYS = 7
DELETIONS_KEPT_DAYS_RANGE = (1, 365)
DELETION_PREVIEWS = 6  # media shown per deletion in the admin's history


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


class DeletionsService:
    """What users deleted: it can be brought back for some days, then the cleanup deletes it for good."""

    def __init__(self, database: Database, settings: SettingsStore, media: MediaService) -> None:
        self._database = database
        self._settings = settings
        self._media = media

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
            select(func.count(MediaItem.id))
            .join(Deletion, MediaItem.deletion_id == Deletion.id)
            .where(Deletion.created_at <= now - timedelta(days=days), ~_is_over(self._kept_for(), now))
        )
        with self._database.session() as session:
            return session.scalar(query) or 0

    def _kept_for(self) -> timedelta:
        return timedelta(days=self.deletions_kept_days())

    def delete_media(self, item_ids: list[int], user: UserInfo, restrictions: Restrictions) -> int:
        """Hides them from everyone as one deletion, which the admin can undo until it is deleted for good; their
        files, tags and album places stay meanwhile. Raises 403 delete_not_allowed without the user's delete
        permission. All or nothing: raises 404 not_found, without saying which id, for one the user cannot see, also
        one deleted already. Gives how many were deleted."""
        _check_may_delete(user)
        unique_ids = list(dict.fromkeys(item_ids))
        with self._database.session() as session:
            delete_together(session, unique_ids, user, restrictions)
            session.commit()

        return len(unique_ids)

    def delete_whole_media(self, media_ids: list[int], user: UserInfo, restrictions: Restrictions) -> int:
        """delete_media() for all variants the user sees of each of these media. Those they cannot see stay, without
        telling: the media then stays for whoever sees them. Raises 404 not_found for a media the user sees nothing
        of. Gives how many photos and videos were deleted."""
        _check_may_delete(user)
        with self._database.session() as session:
            lock_for_writing(session)
            found = session.execute(
                select(MediaItem.id, MediaItem.media_id)
                .where(MediaItem.media_id.in_(media_ids), restrictions.visible_media_filter())
            ).all()
            if {media_id for _item_id, media_id in found} != set(media_ids):
                raise Problem(404, "not_found", "Not found", "One of the photos or videos does not exist.")

            delete_together(session, [item_id for item_id, _media_id in found], user, restrictions)
            session.commit()

        return len(found)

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
            for item_id, filename, deletion_id in session.execute(
                select(MediaItem.id, MediaItem.original_filename, MediaItem.deletion_id)
                .where(MediaItem.deletion_id.is_not(None))
                .order_by(MediaItem.media_id, MediaItem.rank)  # variants side by side
            ):
                items.setdefault(deletion_id, []).append(DeletedItem(item_id, filename))

            return [
                DeletionInfo(
                    deletion.id, username, deletion.created_at, _expiry(deletion, kept_for),
                    items.get(deletion.id, []),
                )
                for deletion, username in rows
            ]

    def get_deleted_media(self, item_id: int) -> MediaRecord:
        """Only the admin's history shows deleted media. Raises 404 not_found for one that is not deleted, or whose
        deletion has expired."""
        is_listed = ~_is_over(self._kept_for(), utc_now())
        with self._database.session() as session:
            media = session.scalar(
                select(MediaItem)
                .join(Deletion, MediaItem.deletion_id == Deletion.id)
                .where(MediaItem.id == item_id, is_listed)
            )
            if media is None:
                raise Problem(404, "not_found", "Not found")

            return record_of(session, media)

    def undo_deletion(self, deletion_id: int) -> int:
        """Its media come back as they were, with their tags and album places; tags an admin deleted meanwhile
        stay gone. Raises 404 not_found, also once it has expired. Gives how many came back."""
        kept_for = self._kept_for()
        with self._database.session() as session:
            deletion = session.get(Deletion, deletion_id)
            if deletion is None or _expiry(deletion, kept_for) <= utc_now():
                raise Problem(404, "not_found", "Not found", "This deletion was undone or is deleted for good.")

            restored_ids = list(session.scalars(select(MediaItem.id).where(MediaItem.deletion_id == deletion_id)))
            session.execute(update(MediaItem).where(MediaItem.deletion_id == deletion_id).values(deletion_id=None))
            session.delete(deletion)
            session.commit()

        self._media.tell("new", restored_ids)
        return len(restored_ids)

    def undo_media_deletion(
        self, item_id: int, add_tags: Sequence[TagName] = (), check: TagChangeCheck | None = None
    ) -> None:
        """Brings back one media item of a deletion; the rest stay deleted, and the deletion goes with its last one.
        add_tags are added in the same transaction: if `check` or an implication refuses them, nothing comes back.
        Raises 404 not_found for one that is not deleted, then what change_tags() raises."""
        kept_for = self._kept_for()
        with self._database.session() as session:
            media = session.get(MediaItem, item_id)
            if media is None or media.deletion_id is None:
                raise Problem(404, "not_found", "Not found", "This photo or video is not deleted.")

            deletion = session.get_one(Deletion, media.deletion_id)
            if _expiry(deletion, kept_for) <= utc_now():
                raise Problem(404, "not_found", "Not found", "This photo or video is deleted for good.")

            media.deletion_id = None
            session.flush()  # holds the write lock, so the count below cannot change before the commit
            if not session.scalar(select(func.count()).where(MediaItem.deletion_id == deletion.id)):
                session.delete(deletion)

            changed_ids = self._media.change_tags_in(
                session, [media], [item_id], list(add_tags), set(), check or no_check, by="user"
            )
            session.commit()

        self._media.tell("new", [item_id])
        self._media.move_files_to_layout(changed_ids)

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

    def end_media_deletion(self, item_id: int, created_at: datetime) -> None:
        """end_deletion() for one media item; the rest of its deletion can still be brought back. Raises 404 not_found
        for one that is not deleted, or whose deletion has expired."""
        kept_for = self._kept_for()
        with self._database.session() as session:
            media = session.get(MediaItem, item_id)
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
            if not session.scalar(select(func.count()).where(MediaItem.deletion_id == deletion.id)):
                session.delete(deletion)

            session.commit()

    def deletion_expiry(self, item_id: int) -> datetime | None:
        """When the media item's deletion can no longer be undone; None if it is not deleted (or unknown)."""
        kept_for = self._kept_for()
        with self._database.session() as session:
            deletion = session.scalar(
                select(Deletion).join(MediaItem, MediaItem.deletion_id == Deletion.id).where(MediaItem.id == item_id)
            )
            return None if deletion is None else _expiry(deletion, kept_for)

    def is_deletion_over(self, item_id: int) -> bool:
        """Deleted, and too long ago to be undone"""
        expiry = self.deletion_expiry(item_id)
        return expiry is not None and expiry <= utc_now()

    def expired_deletion_ids(self) -> list[int]:
        """Oldest first"""
        expired = _is_over(self._kept_for(), utc_now())
        with self._database.session() as session:
            return list(session.scalars(select(Deletion.id).where(expired).order_by(Deletion.created_at, Deletion.id)))

    def item_ids_of_deletion(self, deletion_id: int) -> list[int]:
        with self._database.session() as session:
            ids = select(MediaItem.id).where(MediaItem.deletion_id == deletion_id).order_by(MediaItem.id)
            return list(session.scalars(ids))

    def remove_deletion(self, deletion_id: int) -> None:
        """Once its media are gone; the database refuses while any still point to it."""
        with self._database.session() as session:
            session.execute(delete(Deletion).where(Deletion.id == deletion_id))
            session.commit()


def _check_may_delete(user: UserInfo) -> None:
    if not user.may_delete_media:
        raise Problem(
            403,
            "delete_not_allowed",
            "Not allowed to delete",
            "An admin can allow your account to delete photos and videos.",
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
