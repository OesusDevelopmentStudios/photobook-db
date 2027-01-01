# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Database tables. Schema changes are made only through migrations (db/migrations/versions/).
Times are UTC without a time zone, except MediaItem.taken_at; paths are relative to the library folder."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from photobook_db.utils.time import utc_now

# Fixed constraint names, so that later migrations can refer to them.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

NAMESPACE_NAME_MAX_LENGTH = 32
USERNAME_MAX_LENGTH = 32
ROLES = ("admin", "user")
JOB_STATUSES = ("queued", "running", "done", "failed")
TAG_NAME_MAX_LENGTH = 100
ALBUM_NAME_MAX_LENGTH = 200
# container: a video's own recording time
TAKEN_AT_SOURCES = ("exif", "file_mtime", "import_time", "container")
_TAKEN_AT_SOURCES_SQL = ", ".join(f"'{source}'" for source in TAKEN_AT_SOURCES)
MEDIA_KINDS = ("image", "video")
_MEDIA_KINDS_SQL = ", ".join(f"'{kind}'" for kind in MEDIA_KINDS)
_ROLES_SQL = ", ".join(f"'{role}'" for role in ROLES)
_JOB_STATUSES_SQL = ", ".join(f"'{status}'" for status in JOB_STATUSES)
# Who gave an item a tag: a human, the tagger, or the tagger and then a human confirmed it. owner: a copyright tag that
# is there only for the item's tags of that owner, and goes with the last of them
TAG_ORIGINS = ("user", "auto", "kept", "owner")
_TAG_ORIGINS_SQL = ", ".join(f"'{origin}'" for origin in TAG_ORIGINS)
# Off: nothing is read; learning: the tagger shows what it would add; tagging: it adds
AUTO_TAG_MODES = ("off", "learning", "tagging")
_AUTO_TAG_MODES_SQL = ", ".join(f"'{mode}'" for mode in AUTO_TAG_MODES)
PICTURE_MODELS = ("drawings", "photos")
_PICTURE_MODELS_SQL = ", ".join(f"'{model}'" for model in PICTURE_MODELS)
# skip: items with a matching tag are not tagged; never: matching tags are never added
AUTO_TAG_TERM_KINDS = ("skip", "never")
_AUTO_TAG_TERM_KINDS_SQL = ", ".join(f"'{kind}'" for kind in AUTO_TAG_TERM_KINDS)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Namespace(Base):
    __tablename__ = "namespace"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(NAMESPACE_NAME_MAX_LENGTH), unique=True)
    single_value: Mapped[bool]  # a second tag in this namespace replaces the first one
    is_builtin: Mapped[bool]
    user_editable: Mapped[bool] = mapped_column(default=True, server_default=true())  # false: only the server tags
    # true: its tags are the only values media may have (ratings); only admins add one
    fixed_values: Mapped[bool] = mapped_column(default=False, server_default=false())
    created_at: Mapped[datetime]


class Tag(Base):
    __tablename__ = "tag"
    __table_args__ = (
        # One tag per name and owner. Without ifnull(), SQLite would let two tags without owner share a name.
        Index("ix_tag_namespace_id_name_owner_id", "namespace_id", "name", text("ifnull(owner_id, 0)"), unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    namespace_id: Mapped[int] = mapped_column(ForeignKey("namespace.id"))
    name: Mapped[str] = mapped_column(String(TAG_NAME_MAX_LENGTH))
    # A tag of the copyright namespace: hero@sample_studio is another tag than hero, or hero@another_studio
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("tag.id"))
    # Only for ratings: their order, the most open first
    level: Mapped[int | None]


class TagImplication(Base):
    """An item with the tag also gets the implied tag (house → building). Set by the admin."""

    __tablename__ = "tag_implication"

    tag_id: Mapped[int] = mapped_column(ForeignKey("tag.id", ondelete="CASCADE"), primary_key=True)
    implied_tag_id: Mapped[int] = mapped_column(ForeignKey("tag.id", ondelete="CASCADE"), primary_key=True, index=True)
    created_at: Mapped[datetime]


class Album(Base):
    __tablename__ = "album"

    id: Mapped[int] = mapped_column(primary_key=True)
    tag: Mapped[str] = mapped_column(String(TAG_NAME_MAX_LENGTH), unique=True)  # what album: names it by
    name: Mapped[str] = mapped_column(String(ALBUM_NAME_MAX_LENGTH))  # as people call it; need not be unique
    rating_id: Mapped[int | None] = mapped_column(ForeignKey("tag.id"))  # None: that of its strictest media
    # False: its authors are those of its media, and it has none in album_author
    authors_chosen: Mapped[bool] = mapped_column(default=False, server_default=false())
    created_at: Mapped[datetime]


class AlbumNamespace(Base):
    """The albums' own tags, apart from the media's: a namespace of the same name is another one."""

    __tablename__ = "album_namespace"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(NAMESPACE_NAME_MAX_LENGTH), unique=True)
    single_value: Mapped[bool]
    is_builtin: Mapped[bool]
    user_editable: Mapped[bool]  # false: only the server tags
    fixed_values: Mapped[bool]  # true: its tags are the only values an album may have; only admins add one
    created_at: Mapped[datetime]


class AlbumTag(Base):
    __tablename__ = "album_tag"
    __table_args__ = (UniqueConstraint("namespace_id", "name", name="uq_album_tag_namespace_id_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    namespace_id: Mapped[int] = mapped_column(ForeignKey("album_namespace.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(TAG_NAME_MAX_LENGTH))


album_tag_link = Table(
    "album_tag_link",
    Base.metadata,
    Column("album_id", ForeignKey("album.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", ForeignKey("album_tag.id", ondelete="CASCADE"), primary_key=True, index=True),
)


class Author(Base):
    """Who made a media; it may have several."""

    __tablename__ = "author"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(TAG_NAME_MAX_LENGTH), unique=True)


class Category(Base):
    """What kind of work a media is, e.g. photo. Only admins add one."""

    __tablename__ = "category"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(TAG_NAME_MAX_LENGTH), unique=True)


class Media(Base):
    """One work: its items are variants of each other. It exists as long as it has one, deleted ones included."""

    __tablename__ = "media"
    __table_args__ = (Index(None, "category_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("category.id"))
    created_at: Mapped[datetime] = mapped_column(default=utc_now)


class MediaItem(Base):
    """One photo or video: its file and what is known of it."""

    __tablename__ = "media_item"
    __table_args__ = (
        CheckConstraint(f"taken_at_source IN ({_TAKEN_AT_SOURCES_SQL})", name="taken_at_source"),
        CheckConstraint(f"media_kind IN ({_MEDIA_KINDS_SQL})", name="media_kind"),
        # Keyset pagination sorts by these columns, with the id as tie-breaker.
        Index(None, "taken_at", "id"),
        Index(None, "imported_at", "id"),
        # Only the deleted ones: SQLite would else look for the others with it, which are nearly all
        Index(None, "deletion_id", sqlite_where=text("deletion_id IS NOT NULL")),
        Index(None, "media_id", "rank"),
        Index(None, "rank", "media_id"),  # finds the few that are not the first of their media
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    storage_path: Mapped[str] = mapped_column(unique=True)
    original_filename: Mapped[str]
    mime_type: Mapped[str]
    width: Mapped[int]
    height: Mapped[int]
    file_size: Mapped[int]
    taken_at: Mapped[datetime]  # local wall-clock time, as EXIF records it; no time zone
    taken_at_source: Mapped[str]
    taken_at_utc_offset_minutes: Mapped[int | None]
    imported_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    imported_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"))
    # Counts changes to the file, e.g. a saved rotation; the sha256 stays the uploaded file's.
    revision: Mapped[int] = mapped_column(default=0, server_default="0")
    media_kind: Mapped[str] = mapped_column(default="image", server_default="image")
    # As the image's file names them; NULL where it does not, and for videos
    camera_make: Mapped[str | None]
    camera_model: Mapped[str | None]
    software: Mapped[str | None]
    # Only for videos; NULL for images.
    duration_ms: Mapped[int | None]
    video_codec: Mapped[str | None]
    audio_codec: Mapped[str | None]  # NULL: no sound
    bitrate: Mapped[int | None]  # bits per second, of the whole file
    frame_rate: Mapped[float | None] = mapped_column(Float)
    # Set while the media item is deleted: hidden from everyone, until undone or deleted for good
    deletion_id: Mapped[int | None] = mapped_column(ForeignKey("deletion.id"))
    media_id: Mapped[int] = mapped_column(ForeignKey("media.id"))
    # The order of a media's items, with gaps where one was taken out; none comes before one of rank 0
    rank: Mapped[int] = mapped_column(default=0, server_default="0")

    media: Mapped[Media] = relationship()


# Every query that shows or counts media leaves out deleted ones (Restrictions.visible_media_filter() includes it).
NOT_DELETED = MediaItem.deletion_id.is_(None)


item_tag = Table(
    "item_tag",
    Base.metadata,
    Column("item_id", ForeignKey("media_item.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", ForeignKey("tag.id"), primary_key=True),
    Column("added_at", DateTime, nullable=False, default=utc_now),
    Column("origin", String, nullable=False, server_default="user"),
    CheckConstraint(f"origin IN ({_TAG_ORIGINS_SQL})", name="origin"),
    Index(None, "tag_id", "item_id"),  # finds the items with a tag
    Index(None, "tag_id", "added_at", "item_id"),
)

media_author = Table(
    "media_author",
    Base.metadata,
    Column("media_id", ForeignKey("media.id", ondelete="CASCADE"), primary_key=True),
    Column("author_id", ForeignKey("author.id"), primary_key=True),
    Index(None, "author_id", "media_id"),
)

album_media = Table(
    "album_media",
    Base.metadata,
    Column("album_id", ForeignKey("album.id", ondelete="CASCADE"), primary_key=True),
    Column("media_id", ForeignKey("media.id", ondelete="CASCADE"), primary_key=True, index=True),
    # The media's order in the album, with gaps so that a move mostly changes one row
    Column("position", Integer, nullable=False),
    Column("added_at", DateTime, nullable=False, default=utc_now),  # the album changed last when one was added
    Index(None, "album_id", "position"),
)


class NotDuplicate(Base):
    """The admin said these two are different, though the tagger finds them nearly the same."""

    __tablename__ = "not_duplicate"
    __table_args__ = (CheckConstraint("first_id < second_id", name="order"),)

    first_id: Mapped[int] = mapped_column(ForeignKey("media_item.id", ondelete="CASCADE"), primary_key=True)
    second_id: Mapped[int] = mapped_column(
        ForeignKey("media_item.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    created_at: Mapped[datetime]


class AutoTagBlock(Base):
    """The tagger never adds this tag to this item again: a human took it off after the tagger had added it."""

    __tablename__ = "auto_tag_block"

    item_id: Mapped[int] = mapped_column(ForeignKey("media_item.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(ForeignKey("tag.id", ondelete="CASCADE"), primary_key=True, index=True)
    created_at: Mapped[datetime] = mapped_column(default=utc_now)


class AutoTagCategory(Base):
    """How the tagger treats the items of a category; a category without a row is off, with the default terms."""

    __tablename__ = "auto_tag_category"
    __table_args__ = (
        CheckConstraint(f"mode IN ({_AUTO_TAG_MODES_SQL})", name="mode"),
        CheckConstraint(f"model IN ({_PICTURE_MODELS_SQL})", name="model"),
    )

    category_id: Mapped[int] = mapped_column(ForeignKey("category.id", ondelete="CASCADE"), primary_key=True)
    mode: Mapped[str]
    model: Mapped[str | None]  # None: the server compares both


class AutoTagTerm(Base):
    """A tag or pattern, as a restricted tag is written."""

    __tablename__ = "auto_tag_term"
    __table_args__ = (CheckConstraint(f"kind IN ({_AUTO_TAG_TERM_KINDS_SQL})", name="kind"),)

    category_id: Mapped[int] = mapped_column(
        ForeignKey("auto_tag_category.category_id", ondelete="CASCADE", onupdate="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(primary_key=True)
    term: Mapped[str] = mapped_column(primary_key=True)


class User(Base):
    __tablename__ = "user"
    __table_args__ = (
        CheckConstraint(f"role IN ({_ROLES_SQL})", name="role"),
        Index(None, "role", unique=True, sqlite_where=text("role = 'admin'")),  # one admin account only
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(USERNAME_MAX_LENGTH), unique=True)  # always lowercase
    password_hash: Mapped[str]  # argon2id, in the PHC string format
    role: Mapped[str]
    created_at: Mapped[datetime]
    # Any photo or video the user can see; set by the admin, off by default
    may_delete_media: Mapped[bool] = mapped_column(default=False, server_default=false())
    # The user sees this rating and the more open ones; None: every rating, also one added later
    max_rating_id: Mapped[int | None] = mapped_column(ForeignKey("tag.id"))


class Deletion(Base):
    """What a user deleted at once, as the admin sees it in the history and can undo."""

    __tablename__ = "deletion"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"))  # None: user removed
    created_at: Mapped[datetime]
    delete_now: Mapped[bool] = mapped_column(default=False, server_default=false())  # the admin did not want to wait


class ImportFailure(Base):
    """An upload the server refused for the file itself, kept a while as a warning for the admins."""

    __tablename__ = "import_failure"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"))  # None: user removed
    file_name: Mapped[str]  # "" if the upload never said
    code: Mapped[str]
    title: Mapped[str]
    detail: Mapped[str | None]
    created_at: Mapped[datetime]


class ApiToken(Base):
    """Only the token's SHA-256 is stored, so the database leaks no usable token."""

    __tablename__ = "api_token"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    token_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    device_name: Mapped[str]
    created_at: Mapped[datetime]
    last_used_at: Mapped[datetime]
    expires_at: Mapped[datetime | None]  # None for device tokens, which last until revoked


class Setting(Base):
    """Missing means the default."""

    __tablename__ = "setting"

    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)


class FileMove(Base):
    """Written before a file moves and deleted with the path update, so after a crash the server knows where it is."""

    __tablename__ = "file_move"

    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("media_item.id", ondelete="CASCADE"))
    from_path: Mapped[str]
    to_path: Mapped[str]
    created_at: Mapped[datetime]


class UserRestriction(Base):
    """A tag the user is restricted from, or a pattern for many; albums are in album_restriction."""

    __tablename__ = "user_restriction"

    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), primary_key=True)
    term: Mapped[str] = mapped_column(primary_key=True)


# Only those chosen by hand
album_author = Table(
    "album_author",
    Base.metadata,
    Column("album_id", ForeignKey("album.id", ondelete="CASCADE"), primary_key=True),
    Column("author_id", ForeignKey("author.id", ondelete="CASCADE"), primary_key=True, index=True),
)


# A user said these two are different, though they look the same
album_distinct = Table(
    "album_distinct",
    Base.metadata,
    Column("first_id", ForeignKey("album.id", ondelete="CASCADE"), primary_key=True),
    Column("second_id", ForeignKey("album.id", ondelete="CASCADE"), primary_key=True, index=True),
    CheckConstraint("first_id < second_id", name="order"),
)


# The album itself, whatever it is renamed to
album_restriction = Table(
    "album_restriction",
    Base.metadata,
    Column("user_id", ForeignKey("user.id", ondelete="CASCADE"), primary_key=True),
    Column("album_id", ForeignKey("album.id", ondelete="CASCADE"), primary_key=True, index=True),
)


class Job(Base):
    __tablename__ = "job"
    __table_args__ = (
        CheckConstraint(f"status IN ({_JOB_STATUSES_SQL})", name="status"),
        Index(None, "status", "id"),  # the worker takes the oldest queued job
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str]
    status: Mapped[str]
    params: Mapped[dict[str, Any]] = mapped_column(JSON)
    progress_done: Mapped[int]
    progress_total: Mapped[int | None]  # None while unknown
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # kind-specific counts; None until done
    error: Mapped[str | None]
    created_by: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"))
    created_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
