# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from itertools import groupby

from sqlalchemy import Row, select

from photobook_db.db import Database
from photobook_db.db.models import NOT_DELETED, Album, Author, MediaItem, album_media, media_author
from photobook_db.services.access import Restrictions
from photobook_db.services.album_library._filter import album_matches, parse_album_query
from photobook_db.services.album_library._labels import AlbumLabel, needed_label
from photobook_db.services.albums import (
    AUTOMATIC_RATING,
    AlbumDetails,
    AlbumsService,
    AuthorChoice,
    album_exists,
    checked_authors,
)
from photobook_db.services.search import Order
from photobook_db.services.tag_admin import TagAdmin
from photobook_db.services.tags import (
    ALBUM_NAMESPACE,
    AUTHOR_NAMESPACE,
    CATEGORY_NAMESPACE,
    RATING_NAMESPACE,
    TagName,
    TagsService,
    normalized_name_prefix,
    year_tag,
)
from photobook_db.utils.problems import Problem, validation_error


class AlbumSort(StrEnum):
    LAST_CHANGED = "last_changed"
    TAKEN_AT = "taken_at"
    MEDIA_COUNT = "media_count"
    NAME = "name"


@dataclass(frozen=True)
class AlbumMedia:
    """Those the user sees, at least one; of variants only the first, as they show as one"""

    count: int
    cover_id: int  # the first one in the album's order
    cover_revision: int
    taken_from: datetime  # the oldest one's
    taken_to: datetime
    last_added_at: datetime
    authors: tuple[str, ...]  # sorted


@dataclass(frozen=True)
class UserAlbum:
    details: AlbumDetails  # with the year of its oldest media among its tags; without authors hidden from the user
    media: AlbumMedia | None  # None: it is empty
    label: AlbumLabel = AlbumLabel()  # only what it needs beside its name, among the albums the user sees
    looks_like: tuple[int, ...] = ()  # the ids of those with the same name that the label does not tell it from

    @property
    def authors(self) -> tuple[str, ...]:
        """The chosen ones, else those of the media the user sees: another would tell of media they do not."""
        if self.details.chosen_authors is not None:
            return self.details.chosen_authors

        return () if self.media is None else self.media.authors

    @property
    def searched_tags(self) -> frozenset[TagName]:
        """Its own, with its authors and its rating"""
        authors = [TagName(AUTHOR_NAMESPACE, name) for name in self.authors]
        rating = [] if self.details.rating is None else [TagName(RATING_NAMESPACE, self.details.rating)]
        return frozenset([*self.details.tags, *authors, *rating])

    @property
    def full_label(self) -> AlbumLabel:
        """Without regard to other albums"""
        category = next((tag.name for tag in self.details.tags if tag.namespace == CATEGORY_NAMESPACE), None)
        return AlbumLabel(self.authors, None if self.media is None else self.media.taken_from.year, category)


@dataclass(frozen=True)
class NamedAlbum:
    """What to show of an album where it is only named"""

    id: int
    name: str
    label: AlbumLabel  # as UserAlbum.label


@dataclass(frozen=True)
class AlbumTagCount:
    tag: TagName
    album_count: int


class AlbumLibrary:
    """An album the user may not see, or sees nothing in, is not found, and its tag is refused as if malformed: nothing
    says that it exists. An empty one is found, but not listed. Whoever finds an album may change it.
    Albums are named by their id here; inside, by the album: tag their media have."""

    def __init__(self, database: Database, albums: AlbumsService, tags: TagsService, tag_admin: TagAdmin) -> None:
        self._database = database
        self._albums = albums
        self._tags = tags
        self._tag_admin = tag_admin

    def list_albums(
        self,
        restrictions: Restrictions,
        query: str = "",
        sort: AlbumSort = AlbumSort.LAST_CHANGED,
        order: Order | None = None,
    ) -> list[UserAlbum]:
        """order: None for A to Z, or the newest or largest first. Raises 400 invalid_query."""
        condition = parse_album_query(query, [namespace.name for namespace in self._albums.namespaces()])
        details = self._albums.all_details()
        albums = [
            _as_seen(details[tag], media, restrictions)
            for tag, media in sorted(self._seen_media(restrictions).items())
            if tag in details  # else it was made since they were read
        ]
        found = [
            album
            for album in albums
            if album_matches(
                condition,
                album.details.name,
                album.searched_tags,
                album.media.taken_from.date(),
                album.media.taken_to.date(),
            )
        ]
        descending = sort != AlbumSort.NAME if order is None else order == Order.DESC
        return self._labelled(sorted(found, key=_SORT_KEYS[sort], reverse=descending), albums)

    def album(self, album_id: int, restrictions: Restrictions) -> UserAlbum:
        """Raises 404 not_found."""
        tag = self._albums.tags_by_id([album_id]).get(album_id)
        album = None if tag is None else self._find(tag, restrictions)
        if album is None:
            raise Problem(404, "not_found", "Album not found")

        [labelled] = self._labelled([album], self._namesakes([album.details.name], restrictions))
        return labelled

    def albums_of(self, media_ids: Collection[int], restrictions: Restrictions) -> dict[int, list[NamedAlbum]]:
        """Those the user sees, by name, for media the user sees; without media that are in none."""
        links = (
            select(album_media.c.media_id, Album.id, Album.name, Album.tag)
            .join(Album, Album.id == album_media.c.album_id)
            .where(album_media.c.media_id.in_(media_ids))
        )
        with self._database.session() as session:
            # Not in the query: for media in no album, the hidden ones are not looked up
            rows = [row for row in session.execute(links) if row.tag not in restrictions.hidden_albums]

        namesakes = self._namesakes({row.name for row in rows}, restrictions)
        labels = {one.details.id: one.label for one in self._labelled(namesakes, namesakes)}
        albums: dict[int, list[NamedAlbum]] = {}
        for media_id, album_id, name, _tag in sorted(rows, key=lambda row: (row.name.casefold(), row.id)):
            named = NamedAlbum(album_id, name, labels.get(album_id, AlbumLabel()))
            albums.setdefault(media_id, []).append(named)

        return albums

    def tags_of(self, album_ids: Collection[int], restrictions: Restrictions) -> list[str]:
        """What to give media, or take off them, for them to be in these albums. Raises 404 not_found without saying
        which album."""
        tags = self._albums.tags_by_id(album_ids)
        found = [tags[one] for one in album_ids if one in tags and self._find(tags[one], restrictions) is not None]
        if len(found) != len(album_ids):
            raise Problem(404, "not_found", "Not found", "One of the albums does not exist.")

        return [str(TagName(ALBUM_NAMESPACE, tag)) for tag in found]

    def create(
        self,
        tag: str,
        name: str | None,
        rating: str | None,
        tags: Collection[str],
        restrictions: Restrictions,
        authors: AuthorChoice | None = None,
    ) -> UserAlbum:
        """Empty. Raises 409 album_exists, 422 validation_error or 422 invalid_tag, also for the album's tag or an
        author."""
        new_tag = self._checked_tag(tag, restrictions)
        if rating is not None:
            self._check_rating(rating, restrictions)

        if authors is not None:
            _check_authors(authors, restrictions)

        self._albums.create(new_tag.name, name, rating, tags, authors)
        return self.album(self._albums.details(new_tag.name).id, restrictions)

    def change(
        self,
        album_id: int,
        restrictions: Restrictions,
        user_id: int,
        new_tag: str | None = None,
        name: str | None = None,
        rating: str | None = None,
        add_tags: Collection[str] = (),
        remove_tags: Collection[str] = (),
        authors: AuthorChoice | None = None,
    ) -> UserAlbum:
        """As AlbumsService.change(). A new tag replaces the old one on all its media, also those the user cannot see;
        never a merge: raises 409 album_exists. Chosen authors hidden from the user stay beside the ones they choose.
        All is checked before anything changes."""
        old_tag = TagName(ALBUM_NAMESPACE, self.album(album_id, restrictions).details.tag)
        wanted_tag = old_tag if new_tag is None else self._checked_tag(new_tag, restrictions, old_tag)
        if authors is not None:
            _check_authors(authors, restrictions)
            authors = self._with_hidden_authors(authors, old_tag.name, restrictions)

        self._albums.check_change(name, add_tags, remove_tags)
        self._check_new_rating(rating, [old_tag.name], restrictions)

        # The tag first: a name nobody chose follows it, but not one given now
        self._tag_admin.rename_tag(old_tag, str(wanted_tag), user_id)
        self._albums.change(wanted_tag.name, name, rating, add_tags, remove_tags, authors)
        return self.album(album_id, restrictions)

    def change_many(
        self,
        album_ids: Collection[int],
        restrictions: Restrictions,
        rating: str | None = None,
        add_tags: Collection[str] = (),
        remove_tags: Collection[str] = (),
    ) -> list[UserAlbum]:
        """As change(), of each album once, all or nothing. Raises 404 not_found without saying which album."""
        ids = list(dict.fromkeys(album_ids))
        names = [album.details.tag for album in self._find_all(ids, restrictions)]
        self._check_new_rating(rating, names, restrictions)
        self._albums.change_many(names, rating, add_tags, remove_tags)
        return self._find_all(ids, restrictions)

    def merge(self, album_id: int, other_id: int, restrictions: Restrictions, user_id: int) -> UserAlbum:
        """The other album's media go to the end of this one, also those the user cannot see, and the other album goes.
        What is said about this one stays, with the other's tags added; of the chosen ratings the stricter one counts.
        Raises 404 not_found, 422 validation_error for one album given twice, or 409 album_too_strict if the user would
        not see it any more."""
        kept, other = self._two_albums(album_id, other_id, restrictions)
        rating = self._albums.rating_after_merge(other.name, kept.name)
        if rating is not None and restrictions.is_tag_hidden(TagName(RATING_NAMESPACE, rating)):
            detail = "Together they would be an album you may not see."
            raise Problem(409, "album_too_strict", "These albums cannot be merged", detail)

        self._tag_admin.rename_tag(other, str(kept), user_id)
        return self.album(album_id, restrictions)

    def keep_both(self, album_id: int, other_id: int, restrictions: Restrictions) -> None:
        """Neither looks_like the other any more, for everyone. Raises 404 not_found, or 422 validation_error for one
        album given twice."""
        one, other = self._two_albums(album_id, other_id, restrictions)
        self._albums.keep_both(one.name, other.name)

    def _two_albums(self, album_id: int, other_id: int, restrictions: Restrictions) -> tuple[TagName, TagName]:
        one, other = (
            TagName(ALBUM_NAMESPACE, self.album(one_id, restrictions).details.tag) for one_id in (album_id, other_id)
        )
        if one == other:
            raise validation_error("body.other_id", "Another album")

        return one, other

    def tag_counts(
        self, restrictions: Restrictions, prefix: str = "", for_search: bool = False
    ) -> list[AlbumTagCount]:
        """The tags of the albums the user sees that start with the prefix, which may include a namespace; the most
        used first. for_search: also their authors and ratings."""
        namespace, separator, name = prefix.partition(":")
        namespace = namespace.strip().lower()
        namespaces = {one.name for one in self._albums.namespaces()}
        if for_search:
            namespaces |= {AUTHOR_NAMESPACE, RATING_NAMESPACE}

        if not separator or namespace not in namespaces:
            namespace, name = "", prefix

        name = normalized_name_prefix(name)
        albums = self.list_albums(restrictions)
        counts = Counter(tag for album in albums for tag in (album.searched_tags if for_search else album.details.tags))
        found = [
            AlbumTagCount(tag, count)
            for tag, count in counts.items()
            if tag.name.startswith(name) and namespace in ("", tag.namespace)
        ]
        return sorted(found, key=lambda one: (-one.album_count, str(one.tag)))

    def _find(self, tag: str, restrictions: Restrictions) -> UserAlbum | None:
        if restrictions.is_tag_hidden(TagName(ALBUM_NAMESPACE, tag)) or not self._exists(tag):
            return None

        media = self._seen_media(restrictions, tag).get(tag)
        if media is None and self._has_media(tag):
            return None

        return _as_seen(self._albums.details(tag), media, restrictions)

    def _namesakes(self, names: Collection[str], restrictions: Restrictions) -> list[UserAlbum]:
        """The albums the user sees something in whose name is one of these and another album's too"""
        shared = [tag for tags in self._albums.tags_by_name(names).values() if len(tags) > 1 for tag in tags]
        found = [self._find(tag, restrictions) for tag in shared]
        return [one for one in found if one is not None and one.media is not None]

    def _find_all(self, album_ids: list[int], restrictions: Restrictions) -> list[UserAlbum]:
        """As album() for each, but reads them together. Raises 404 not_found."""
        tags = self._albums.tags_by_id(album_ids)
        details = self._albums.all_details()
        seen_media = self._seen_media(restrictions)
        albums = []
        for tag in (tags.get(album_id) for album_id in album_ids):
            media = seen_media.get(tag)
            is_known = tag in details and not restrictions.is_tag_hidden(TagName(ALBUM_NAMESPACE, tag))
            if not is_known or (media is None and self._has_media(tag)):
                raise Problem(404, "not_found", "Not found", "One of the albums does not exist.")

            albums.append(_as_seen(details[tag], media, restrictions))

        listed = [_as_seen(details[tag], media, restrictions) for tag, media in seen_media.items() if tag in details]
        return self._labelled(albums, listed)

    def _labelled(self, albums: list[UserAlbum], listed: Iterable[UserAlbum]) -> list[UserAlbum]:
        """listed: those the user sees in the list of albums. No other counts: a label would tell of it."""
        same_name: dict[str, list[UserAlbum]] = {}
        for one in listed:
            same_name.setdefault(one.details.name.casefold(), []).append(one)

        kept_pairs = self._albums.kept_pairs()
        labelled = []
        for album in albums:
            album_id, own = album.details.id, album.full_label
            others = {
                one.details.id: one.full_label
                for one in same_name.get(album.details.name.casefold(), ()) if one.details.id != album_id
            }
            looks_like = sorted(
                other for other, label in others.items() if label == own and {album_id, other} not in kept_pairs
            )
            label = needed_label(own, others.values())
            labelled.append(replace(album, label=label, looks_like=tuple(looks_like)))

        return labelled

    def _exists(self, tag: str) -> bool:
        return self._tags.tag_exists(TagName(ALBUM_NAMESPACE, tag))

    def _checked_tag(self, text: str, restrictions: Restrictions, own_tag: TagName | None = None) -> TagName:
        """For an album that is to have it; own_tag: what it has now"""
        [tag] = self._tags.resolve_tags([f"{ALBUM_NAMESPACE}:{text}"])  # always an album: the first ":" counts
        if tag == own_tag:
            return tag

        if restrictions.is_tag_hidden(tag) or (self._exists(tag.name) and self._find(tag.name, restrictions) is None):
            raise Problem(422, "invalid_tag", "Invalid tag", "This tag cannot be used.", tag=text)

        if self._exists(tag.name):
            raise album_exists(tag.name)

        return tag

    def _with_hidden_authors(self, choice: AuthorChoice, tag: str, restrictions: Restrictions) -> AuthorChoice:
        """The user is told of none of them, so does not mean to take them off."""
        chosen = self._albums.details(tag).chosen_authors
        if choice.names is None or chosen is None:
            return choice

        return AuthorChoice((*choice.names, *(name for name in chosen if _is_author_hidden(name, restrictions))))

    def _check_new_rating(self, rating: str | None, tags: list[str], restrictions: Restrictions) -> None:
        """For albums that are to have it. None: they keep theirs"""
        if rating == AUTOMATIC_RATING:
            # Each would be as strict as its media, also those the user cannot see
            for tag in tags:
                self._check_rating(self._albums.media_rating(tag), restrictions)
        elif rating is not None:
            self._check_rating(rating, restrictions)

    def _check_rating(self, rating: str | None, restrictions: Restrictions) -> None:
        """One the user may give, so that the album stays theirs to see. None: that of an empty album"""
        allowed = [one.name for one in self._tags.ratings() if not restrictions.is_tag_hidden(one)]
        if rating is not None and rating not in allowed:
            raise validation_error("body.rating", f"One of: {', '.join(allowed)}")

    def _seen_media(self, restrictions: Restrictions, tag: str | None = None) -> dict[str, AlbumMedia]:
        """Of one album, or of all; by the name of the album: tag"""
        links = (
            select(
                Album.tag, MediaItem.id, MediaItem.revision, MediaItem.taken_at, album_media.c.added_at,
                MediaItem.media_id, MediaItem.rank,
            )
            # Not the plain column: SQLite would look for the albums of all items
            .join(album_media, album_media.c.media_id + 0 == MediaItem.media_id)
            .join(Album, Album.id == album_media.c.album_id)
            .where(restrictions.visible_media_filter())
            .order_by(Album.tag, album_media.c.position, MediaItem.id)
        )
        in_albums = select(album_media.c.media_id)
        if tag is None:
            links = links.where(Album.tag.not_in(restrictions.hidden_albums))
        else:
            links = links.where(Album.tag == tag)
            in_albums = in_albums.join(Album, Album.id == album_media.c.album_id).where(Album.tag == tag)

        author_links = (
            select(media_author.c.media_id, Author.name)
            .join(Author, Author.id == media_author.c.author_id)
            .where(media_author.c.media_id.in_(in_albums))
        )
        authors: dict[int, list[str]] = {}
        with self._database.session() as session:
            rows = session.execute(links).all()
            for media_id, author in session.execute(author_links):
                authors.setdefault(media_id, []).append(author)

        albums = {}
        for name, album_rows in groupby(rows, key=lambda row: row[0]):
            shown = _first_variants(list(album_rows))
            taken = [row.taken_at for row in shown]
            last_added_at = max(row.added_at for row in shown)
            of_album = {author for row in shown for author in authors.get(row.media_id, ())}
            albums[name] = AlbumMedia(
                len(shown), shown[0].id, shown[0].revision, min(taken), max(taken), last_added_at,
                tuple(sorted(of_album)),
            )

        return albums

    def _has_media(self, tag: str) -> bool:
        """Also ones the user cannot see, but no deleted ones"""
        media = (
            select(MediaItem.id)
            .join(album_media, album_media.c.media_id == MediaItem.media_id)
            .join(Album, Album.id == album_media.c.album_id)
            .where(Album.tag == tag, NOT_DELETED)
            .limit(1)
        )
        with self._database.session() as session:
            return session.scalar(media) is not None


def _first_variants(rows: list[Row]) -> list[Row]:
    """In the same order, with only the first of the variants among them; as the search shows an album"""
    first_ranks: dict[int, int] = {}
    for row in rows:
        first_ranks[row.media_id] = min(first_ranks.get(row.media_id, row.rank), row.rank)

    return [row for row in rows if first_ranks[row.media_id] == row.rank]


def _as_seen(details: AlbumDetails, media: AlbumMedia | None, restrictions: Restrictions) -> UserAlbum:
    """The year is not stored: it depends on what the user sees, and changes as media come and go."""
    if details.chosen_authors is not None:
        authors = tuple(name for name in details.chosen_authors if not _is_author_hidden(name, restrictions))
        details = replace(details, chosen_authors=authors)

    if media is not None:
        tags = sorted([*details.tags, year_tag(media.taken_from)], key=lambda tag: (tag.namespace, tag.name))
        details = replace(details, tags=tuple(tags))

    return UserAlbum(details, media)


def _is_author_hidden(name: str, restrictions: Restrictions) -> bool:
    return restrictions.is_tag_hidden(TagName(AUTHOR_NAMESPACE, name))


def _check_authors(choice: AuthorChoice, restrictions: Restrictions) -> None:
    """Raises 422 invalid_tag, for one hidden from the user too."""
    names = checked_authors(choice).names or ()
    restrictions.check_tags_allowed([TagName(AUTHOR_NAMESPACE, name) for name in names])


_SORT_KEYS = {
    AlbumSort.LAST_CHANGED: lambda album: album.media.last_added_at,
    AlbumSort.TAKEN_AT: lambda album: album.media.taken_from,
    AlbumSort.MEDIA_COUNT: lambda album: album.media.count,
    AlbumSort.NAME: lambda album: album.details.name.casefold(),
}
