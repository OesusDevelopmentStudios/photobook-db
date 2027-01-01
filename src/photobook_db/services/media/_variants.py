# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Collection

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from photobook_db.db import Database, lock_for_writing
from photobook_db.db.models import Media, MediaItem
from photobook_db.services.access import Restrictions
from photobook_db.services.media._album_order import place_behind
from photobook_db.services.media._service import MediaService
from photobook_db.services.media._stored_tags import set_authors_and_category, shared_tags_of
from photobook_db.services.media._variant_order import (
    Member,
    all_variants,
    in_new_order,
    not_found,
    order_when_linked,
    save_order,
    variants_in,
    visible_variants,
)
from photobook_db.services.tags import AUTHOR_NAMESPACE, CATEGORY_NAMESPACE, TagName
from photobook_db.utils.problems import Problem, validation_error


class VariantsService:
    """A media's items are variants of each other, in one order, the same for everyone. The first is shown for the
    media; whoever may not see that one gets the first they may see, and is never told of the others. They share
    their authors, category and albums; each keeps its other tags. Deleted ones keep their place, for when they come
    back."""

    def __init__(self, database: Database, media: MediaService) -> None:
        self._database = database
        self._media = media

    def variants_of(self, media_id: int, restrictions: Restrictions) -> list[int]:
        """Those the user sees, in their order. Raises 404 not_found for a media the user sees nothing of."""
        with self._database.session() as session:
            return _seen(variants_in(session, media_id, restrictions))

    def first_variants(self, media_ids: list[int], restrictions: Restrictions) -> list[int]:
        """Of each of these media, in this order, the first one the user sees; without media they see nothing of."""
        items = (
            select(MediaItem.media_id, MediaItem.id)
            .where(MediaItem.media_id.in_(media_ids), restrictions.visible_media_filter())
            .order_by(MediaItem.rank.desc())
        )
        with self._database.session() as session:
            firsts = dict(session.execute(items).all())  # of each media the last one here stays

        return [firsts[media_id] for media_id in dict.fromkeys(media_ids) if media_id in firsts]

    def visible_counts(self, media_ids: Collection[int], restrictions: Restrictions) -> dict[int, int]:
        """How many variants the user sees of each of these media; without media they see nothing of."""
        counts = (
            select(MediaItem.media_id, func.count())
            .where(MediaItem.media_id.in_(media_ids), restrictions.visible_media_filter())
            .group_by(MediaItem.media_id)
        )
        with self._database.session() as session:
            return dict(session.execute(counts).all())

    def link(self, item_ids: list[int], restrictions: Restrictions) -> list[int]:
        """The media they belong to become one, with all their variants; the first of item_ids then is the first the
        user sees. Those without authors get the others', and so with the category; it is in all their albums. Gives
        those the user sees, in their order. All or nothing: raises 404 not_found, without saying which id, for one the
        user cannot see, 409 variants_differ if they have other authors or categories, and 422 validation_error for
        fewer than two."""
        unique_ids = _two_or_more(item_ids, "body.item_ids")
        with self._database.session() as session:
            lock_for_writing(session)
            linked, changed_ids = self._link_in(session, unique_ids, restrictions)

        self._media.move_files_to_layout(changed_ids)
        return visible_variants(linked)

    def link_media(self, media_ids: list[int], restrictions: Restrictions) -> list[int]:
        """link() for whole media: the variants of each stay in their order, those of the first one ahead."""
        unique_ids = _two_or_more(media_ids, "body.media_ids")
        with self._database.session() as session:
            lock_for_writing(session)
            firsts = [_seen(variants_in(session, media_id, restrictions))[0] for media_id in unique_ids]
            linked, changed_ids = self._link_in(session, firsts, restrictions)

        self._media.move_files_to_layout(changed_ids)
        return visible_variants(linked)

    def _link_in(
        self, session: Session, item_ids: list[int], restrictions: Restrictions
    ) -> tuple[list[Member], list[int]]:
        """Commits. Gives all variants, also those the user cannot see, and the ids of the items whose tags changed."""
        linked = order_when_linked(session, item_ids, restrictions)
        changed_ids = self._media.join_variants(session, linked, _agreed_tags(session, linked))
        session.commit()
        return linked, changed_ids

    def set_order(self, media_id: int, item_ids: list[int], restrictions: Restrictions) -> None:
        """item_ids: all variants the user sees, in their new order. The others keep their places; nothing changes if
        they have this order already. Raises 404 not_found for a media the user sees nothing of, and 409
        variants_changed if these are not the ones they see."""
        with self._database.session() as session:
            lock_for_writing(session)
            variants = variants_in(session, media_id, restrictions)
            seen_ids = _seen(variants)
            if sorted(item_ids) != sorted(seen_ids):
                detail = "Look at them again, then order them."
                raise Problem(409, "variants_changed", "The variants have changed", detail)

            if item_ids != seen_ids:
                save_order(session, media_id, in_new_order(variants, item_ids))
                session.commit()

    def unlink(self, item_id: int, restrictions: Restrictions) -> None:
        """It becomes a media of its own, with the same authors and category, and right behind the others in their
        albums; the others stay linked. Nothing changes if the user sees no other variant, as they do not know of any.
        Raises 404 not_found."""
        with self._database.session() as session:
            lock_for_writing(session)
            variants = all_variants(session, item_id, restrictions)
            if visible_variants(variants):
                own_media = Media()
                session.add(own_media)
                session.flush()
                session.execute(
                    update(MediaItem).where(MediaItem.id == item_id).values(media_id=own_media.id, rank=0)
                )
                media_id = variants[0].media_id
                set_authors_and_category(session, own_media.id, shared_tags_of(session, media_id))
                place_behind(session, own_media.id, media_id)
                session.commit()


def _two_or_more(ids: list[int], field: str) -> list[int]:
    """Each once. Raises 422 validation_error for fewer."""
    unique_ids = list(dict.fromkeys(ids))
    if len(unique_ids) < 2:
        raise validation_error(field, "At least two photos or videos")

    return unique_ids


def _seen(variants: list[Member]) -> list[int]:
    """Of a media: the ids of those the user sees. Raises 404 not_found if there are none."""
    visible_ids = [member.item_id for member in variants if member.is_visible]
    if not visible_ids:
        raise not_found()

    return visible_ids


def _agreed_tags(session: Session, variants: list[Member]) -> list[TagName]:
    """The authors and the category for all of them; a media without either leaves it to the others. Raises 409
    variants_differ."""
    of_media = [shared_tags_of(session, media_id) for media_id in dict.fromkeys(one.media_id for one in variants)]
    agreed: list[TagName] = []
    differing: list[str] = []
    for namespace in (AUTHOR_NAMESPACE, CATEGORY_NAMESPACE):
        given = [values for tags in of_media if (values := [tag for tag in tags if tag.namespace == namespace])]
        if any(values != given[0] for values in given):
            differing.append(namespace)
        elif given:
            agreed += given[0]

    if differing:
        detail = f"Variants have the same {' and '.join(differing)}. Change the tags first, then link them."
        raise Problem(409, "variants_differ", "They differ", detail, namespaces=differing)

    return agreed
