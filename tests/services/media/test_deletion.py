# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Deleting media hides them from everyone; nothing else about them changes yet."""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from photobook_db.db import Database, SettingsStore
from photobook_db.db.models import Deletion, Media, User, media_tag
from photobook_db.services.access import Restrictions
from photobook_db.services.auth import AuthService, UserInfo
from photobook_db.services.media import DeletionsService, KindSize, MediaService, NewMedia
from photobook_db.services.search import parse_query
from photobook_db.services.storage import StorageService
from photobook_db.services.tags import TagName, TagsService
from photobook_db.utils.time import utc_now

from ...helpers import PASSWORD, raised_problem

NO_RESTRICTIONS = Restrictions([])
SUMMER = TagName("general", "summer")
PRIVATE = TagName("rating", "private")

BEACH = NewMedia(
    sha256="3fa2b1c9".ljust(64, "0"),
    storage_path="photo/beach.jpg",
    original_filename="beach.jpg",
    mime_type="image/jpeg",
    width=40,
    height=30,
    file_size=1234,
    taken_at=datetime(2024, 7, 14, 16, 2, 11),
    taken_at_source="exif",
    taken_at_utc_offset_minutes=None,
    imported_by_user_id=None,
)


@pytest.fixture
def tags(database: Database, tmp_path: Path) -> TagsService:
    return TagsService(database, lambda: [])


@pytest.fixture
def media(database: Database, tags: TagsService, tmp_path: Path) -> MediaService:
    settings = SettingsStore(database)
    storage = StorageService(database, settings, tmp_path / "library", tags.folder_namespace_names)
    return MediaService(database, tags, storage)


@pytest.fixture
def deletions(database: Database, media: MediaService) -> DeletionsService:
    return DeletionsService(database, SettingsStore(database), media)


@pytest.fixture
def user(database: Database) -> UserInfo:
    return AuthService(database).create_user("restricted_user", PASSWORD, may_delete_media=True)


def add(media: MediaService, number: int, tags: list[TagName]) -> int:
    new_media = replace(BEACH, sha256=f"{number:064x}", storage_path=f"photo/{number}.jpg")
    return media.create_media(new_media, tags).id


def stored_deletions(database: Database) -> list[tuple[int | None, int]]:
    """Each deletion's user and how many of its media are still deleted"""
    query = (
        select(Deletion.user_id, func.count(Media.id))
        .outerjoin(Media, Media.deletion_id == Deletion.id)
        .group_by(Deletion.id)
        .order_by(Deletion.id)
    )
    with database.session() as session:
        return [(user, count) for user, count in session.execute(query)]


def another_request_first(database: Database, monkeypatch: pytest.MonkeyPatch, request: Callable[[], object]) -> None:
    """The next session runs `request` in a session of its own just before it writes, as a request at the same
    moment could."""
    opened_session = database.session

    def session_in_which_another_request_comes_first() -> Session:
        session = opened_session()

        @event.listens_for(session, "before_flush", once=True)
        def run_the_other_request(*_arguments: object) -> None:
            monkeypatch.setattr(database, "session", opened_session)
            request()

        return session

    monkeypatch.setattr(database, "session", session_in_which_another_request_comes_first)


def test_deleted_media_are_hidden_from_everyone(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    kept, deleted = add(media, 1, [SUMMER]), add(media, 2, [SUMMER])

    assert deletions.delete_media([deleted, deleted], user, NO_RESTRICTIONS) == 1

    assert not media.is_visible(deleted, NO_RESTRICTIONS)  # also for an admin, who has no restrictions
    assert media.is_visible(kept, NO_RESTRICTIONS)
    assert raised_problem(lambda: media.get_visible_media(deleted, NO_RESTRICTIONS)).status == 404
    assert media.library_size() == {"image": KindSize(1, 1234), "video": KindSize(0, 0)}
    assert stored_deletions(database) == [(user.id, 1)]


def test_needs_the_delete_permission(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    kept = add(media, 1, [SUMMER])

    not_allowed = replace(user, may_delete_media=False)
    problem = raised_problem(lambda: deletions.delete_media([kept], not_allowed, NO_RESTRICTIONS))

    assert (problem.status, problem.code) == (403, "delete_not_allowed")
    assert media.is_visible(kept, NO_RESTRICTIONS)
    assert stored_deletions(database) == []


def test_tags_and_file_stay_so_that_it_can_come_back(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    deleted = add(media, 1, [SUMMER])

    deletions.delete_media([deleted], user, NO_RESTRICTIONS)

    assert media.get_media(deleted).storage_path == "photo/1.jpg"
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(media_tag)) == 2  # with its rating


def test_one_unknown_id_deletes_nothing(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    first, second = add(media, 1, []), add(media, 2, [])

    problem = raised_problem(lambda: deletions.delete_media([first, second, 999], user, NO_RESTRICTIONS))

    assert (problem.status, problem.code) == (404, "not_found")
    assert media.is_visible(first, NO_RESTRICTIONS) and media.is_visible(second, NO_RESTRICTIONS)
    assert stored_deletions(database) == []


def test_what_a_user_cannot_see_cannot_be_deleted(
    media: MediaService, deletions: DeletionsService, tags: TagsService, user: UserInfo, database: Database
) -> None:
    private = add(media, 1, [PRIVATE])
    restricted = Restrictions([parse_query("rating:private", tags.namespace_names())])

    assert raised_problem(lambda: deletions.delete_media([private], user, restricted)).status == 404
    assert media.is_visible(private, NO_RESTRICTIONS)


def test_deleting_again_is_not_found(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    deleted = add(media, 1, [])
    deletions.delete_media([deleted], user, NO_RESTRICTIONS)

    assert raised_problem(lambda: deletions.delete_media([deleted], user, NO_RESTRICTIONS)).status == 404
    assert stored_deletions(database) == [(user.id, 1)]


def test_tag_counts_leave_deleted_media_out(
    media: MediaService, deletions: DeletionsService, tags: TagsService, user: UserInfo
) -> None:
    add(media, 1, [SUMMER])
    deleted = add(media, 2, [SUMMER, TagName("general", "winter")])

    deletions.delete_media([deleted], user, NO_RESTRICTIONS)

    assert [count.media_count for count in tags.media_counts([SUMMER, TagName("general", "winter")])] == [1, 0]
    assert tags.media_count(SUMMER) == 1
    page = {str(count.tag): count.media_count for count in tags.tag_page(prefix="general:").items}
    assert page == {"general:summer": 1, "general:winter": 0}
    assert tags.namespace_usage("general") == (2, 1)


def test_a_removed_user_leaves_the_deletion(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    deletions.delete_media([add(media, 1, [])], user, NO_RESTRICTIONS)

    with database.session() as session:
        session.delete(session.get(User, user.id))
        session.commit()

    assert stored_deletions(database) == [(None, 1)]


def test_the_history_shows_the_first_to_go_first(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    first = add(media, 1, [])
    deletions.delete_media([first], user, NO_RESTRICTIONS)
    later = [add(media, number, []) for number in range(2, 10)]
    deletions.delete_media(later, user, NO_RESTRICTIONS)

    oldest, newest = deletions.list_deletions()

    assert (oldest.media_count, [item.id for item in oldest.previews]) == (1, [first])
    assert oldest.expires_at == oldest.created_at + timedelta(days=7)
    assert (newest.username, newest.media_count) == ("restricted_user", 8)
    assert [item.id for item in newest.previews] == later[:6]
    assert [(item.id, item.original_filename) for item in newest.items] == [(id_, "beach.jpg") for id_ in later]


def delete_days_ago(
    deletions: DeletionsService, database: Database, user: UserInfo, media_ids: list[int], days: float
) -> int:
    """Gives the deletion's id."""
    deletions.delete_media(media_ids, user, NO_RESTRICTIONS)
    with database.session() as session:
        deletion = session.scalars(select(Deletion).order_by(Deletion.id.desc())).first()
        assert deletion is not None
        deletion.created_at = utc_now() - timedelta(days=days)
        session.commit()
        return deletion.id


def test_the_days_count_for_what_is_deleted_already(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    deleted = add(media, 1, [])
    deletion_id = delete_days_ago(deletions, database, user, [deleted], days=10)
    assert deletions.deletions_kept_days() == 7
    assert deletions.expired_deletion_ids() == [deletion_id]

    deletions.set_deletions_kept_days(30)

    assert deletions.deletions_kept_days() == 30
    assert deletions.expired_deletion_ids() == []
    (deletion,) = deletions.list_deletions()
    assert deletion.expires_at == deletion.created_at + timedelta(days=30)
    assert deletions.deletion_expiry(deleted) == deletion.expires_at
    assert deletions.undo_deletion(deletion_id) == 1


def test_fewer_days_end_what_is_older(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    first, second = add(media, 1, []), add(media, 2, [])
    deletion_id = delete_days_ago(deletions, database, user, [first, second], days=3)

    deletions.set_deletions_kept_days(2)

    assert deletions.expired_deletion_ids() == [deletion_id]
    assert deletions.list_deletions() == []
    assert raised_problem(lambda: deletions.get_deleted_media(first)).status == 404
    assert raised_problem(lambda: deletions.undo_deletion(deletion_id)).status == 404
    assert raised_problem(lambda: deletions.undo_media_deletion(first)).status == 404


def test_tells_how_many_a_shorter_time_would_end(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    delete_days_ago(deletions, database, user, [add(media, 1, [])], days=8)  # over already: no change ends it
    delete_days_ago(deletions, database, user, [add(media, 2, []), add(media, 3, [])], days=5)
    delete_days_ago(deletions, database, user, [add(media, 4, [])], days=2)
    add(media, 5, [])

    assert [deletions.media_ended_by(days) for days in (1, 2, 3, 5, 6, 7, 30)] == [3, 3, 2, 2, 0, 0, 0]


def test_ends_a_deletion_without_the_wait(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    first, second, other = (add(media, number, []) for number in (1, 2, 3))
    deletion_id = delete_days_ago(deletions, database, user, [first, second], days=1)
    delete_days_ago(deletions, database, user, [other], days=0)
    created_at = deletions.list_deletions()[0].created_at

    deletions.end_deletion(deletion_id, created_at)

    assert deletions.expired_deletion_ids() == [deletion_id]
    assert [[item.id for item in deletion.items] for deletion in deletions.list_deletions()] == [[other]]
    assert raised_problem(lambda: deletions.get_deleted_media(first)).status == 404
    assert deletions.get_deleted_media(other).id == other
    assert deletions.is_deletion_over(first) and not deletions.is_deletion_over(other)
    assert raised_problem(lambda: deletions.undo_deletion(deletion_id)).status == 404
    assert raised_problem(lambda: deletions.undo_media_deletion(first)).status == 404
    assert raised_problem(lambda: deletions.end_deletion(deletion_id, created_at)).status == 404
    assert raised_problem(lambda: deletions.end_media_deletion(first, created_at)).status == 404
    deletions.set_deletions_kept_days(365)
    assert deletions.expired_deletion_ids() == [deletion_id]  # more days do not bring it back
    assert deletions.media_ended_by(1) == 0


def test_ends_one_of_a_deletion_and_leaves_the_rest(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    first, second = add(media, 1, []), add(media, 2, [])
    deletion_id = delete_days_ago(deletions, database, user, [first, second], days=1)
    created_at = deletions.list_deletions()[0].created_at

    deletions.end_media_deletion(first, created_at)

    assert deletions.is_deletion_over(first) and not deletions.is_deletion_over(second)
    (rest,) = deletions.list_deletions()
    assert (rest.id, [item.id for item in rest.items]) == (deletion_id, [second])
    deletions.end_media_deletion(second, created_at)
    assert deletions.list_deletions() == []
    assert stored_deletions(database) == [(user.id, 1), (user.id, 1)]  # the one they were in is empty and gone
    ended = deletions.expired_deletion_ids()
    assert [deletions.media_ids_of_deletion(ended_id) for ended_id in ended] == [[first], [second]]


def test_ends_only_the_deletion_the_admin_saw(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    """SQLite may give the id of a deletion that is gone to the next one."""
    photo = add(media, 1, [])
    deletion_id = delete_days_ago(deletions, database, user, [photo], days=1)
    seen = deletions.list_deletions()[0].created_at
    deletions.undo_deletion(deletion_id)
    assert delete_days_ago(deletions, database, user, [photo], days=0) == deletion_id

    assert raised_problem(lambda: deletions.end_deletion(deletion_id, seen)).status == 404
    assert raised_problem(lambda: deletions.end_media_deletion(photo, seen)).status == 404

    assert deletions.expired_deletion_ids() == []
    assert raised_problem(lambda: deletions.end_media_deletion(add(media, 2, []), seen)).status == 404


@pytest.mark.parametrize("days", [-1, 0, 366, 10**12])
def test_refuses_days_out_of_range(deletions: DeletionsService, days: int) -> None:
    assert raised_problem(lambda: deletions.set_deletions_kept_days(days)).status == 422
    assert raised_problem(lambda: deletions.media_ended_by(days)).status == 422
    assert deletions.deletions_kept_days() == 7


@pytest.mark.parametrize("days", [1, 365])
def test_takes_the_fewest_and_the_most_days(deletions: DeletionsService, days: int) -> None:
    deletions.set_deletions_kept_days(days)

    assert deletions.deletions_kept_days() == days


def test_the_history_keeps_a_removed_users_deletions(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    deletions.delete_media([add(media, 1, [])], user, NO_RESTRICTIONS)
    with database.session() as session:
        session.delete(session.get(User, user.id))
        session.commit()

    assert [deletion.username for deletion in deletions.list_deletions()] == [None]


def test_undo_brings_the_media_back_as_they_were(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    deleted = add(media, 1, [SUMMER, TagName("album", "trip")])
    deletions.delete_media([deleted], user, NO_RESTRICTIONS)
    (deletion,) = deletions.list_deletions()

    assert deletions.undo_deletion(deletion.id) == 1

    assert media.is_visible(deleted, NO_RESTRICTIONS)
    assert [str(tag) for tag in media.get_media(deleted).tags] == ["album:trip", "general:summer", "rating:public"]
    assert deletions.list_deletions() == []
    assert raised_problem(lambda: deletions.undo_deletion(deletion.id)).status == 404


def test_only_deleted_media_are_read_for_the_history(
    media: MediaService, deletions: DeletionsService, user: UserInfo
) -> None:
    kept, deleted = add(media, 1, []), add(media, 2, [])
    deletions.delete_media([deleted], user, NO_RESTRICTIONS)

    assert deletions.get_deleted_media(deleted).id == deleted
    assert raised_problem(lambda: deletions.get_deleted_media(kept)).status == 404
    assert raised_problem(lambda: deletions.get_deleted_media(999)).status == 404


def test_one_file_comes_back_and_the_rest_stay_deleted(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    first, second = add(media, 1, [SUMMER]), add(media, 2, [])
    deletions.delete_media([first, second], user, NO_RESTRICTIONS)

    deletions.undo_media_deletion(first)

    assert media.is_visible(first, NO_RESTRICTIONS) and not media.is_visible(second, NO_RESTRICTIONS)
    assert [item.id for item in deletions.list_deletions()[0].items] == [second]
    assert stored_deletions(database) == [(user.id, 1)]
    assert raised_problem(lambda: deletions.undo_media_deletion(first)).status == 404


def test_two_deletions_at_once_do_not_take_each_others_media(
    media: MediaService,
    deletions: DeletionsService,
    user: UserInfo,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    beach = add(media, 1, [])
    another_request_first(database, monkeypatch, lambda: deletions.delete_media([beach], user, NO_RESTRICTIONS))

    assert raised_problem(lambda: deletions.delete_media([beach], user, NO_RESTRICTIONS)).status == 404
    assert stored_deletions(database) == [(user.id, 1)]


def test_two_files_back_at_once_end_their_deletion(
    media: MediaService,
    deletions: DeletionsService,
    user: UserInfo,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = add(media, 1, []), add(media, 2, [])
    deletions.delete_media([first, second], user, NO_RESTRICTIONS)
    another_request_first(database, monkeypatch, lambda: deletions.undo_media_deletion(second))

    deletions.undo_media_deletion(first)

    assert stored_deletions(database) == []


def test_the_last_file_back_ends_its_deletion(
    media: MediaService, deletions: DeletionsService, user: UserInfo, database: Database
) -> None:
    only = add(media, 1, [])
    deletions.delete_media([only], user, NO_RESTRICTIONS)

    deletions.undo_media_deletion(only)

    assert media.is_visible(only, NO_RESTRICTIONS)
    assert stored_deletions(database) == []
