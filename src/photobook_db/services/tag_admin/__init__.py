# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Restrictions follow tag changes: they name the new tag after a rename, and lose a deleted one.
An owner (a copyright tag) is renamed, merged or deleted through the tags it owns, so that their items, terms and
copyright tags follow as for any rename."""

from collections.abc import Callable
from dataclasses import dataclass

from photobook_db.services.access import AccessService
from photobook_db.services.auto_tagging import AutoTaggingSettings
from photobook_db.services.jobs import JobInfo, Relayout
from photobook_db.services.media import MediaService
from photobook_db.services.search import (
    owner_left_in_term,
    owner_renamed_in_term,
    renamed_in_term,
    replaced_in_term,
    without_namespace_in_term,
    without_tag_in_term,
)
from photobook_db.services.storage import StorageService
from photobook_db.services.tags import (
    ALBUM_NAMESPACE,
    CATEGORY_NAMESPACE,
    COPYRIGHT_NAMESPACE,
    META_NAMESPACE,
    RATING_NAMESPACE,
    Implication,
    TagName,
    TagsService,
    conflicting_values,
    implied_tags,
)
from photobook_db.utils.problems import Problem


# Albums are named by users, meta tags describe the file, copyright tags come with owners
_WITHOUT_IMPLICATIONS = (ALBUM_NAMESPACE, META_NAMESPACE, COPYRIGHT_NAMESPACE)


@dataclass(frozen=True)
class MergePreview:
    """What a rename into an existing tag would do, for the admin to confirm first."""

    old_tag: TagName
    new_tag: TagName
    old_media_count: int
    new_media_count: int
    merged_owned: list[tuple[TagName, TagName]]  # an owner's tags that merge into the new owner's
    implied: list[TagName]  # what the new tag implies directly afterwards
    dropped_of_old: list[Implication]  # implications naming a merged-away tag that do not go over
    dropped_of_others: list[Implication]  # other tags' implications that would clash


class TagAdmin:
    def __init__(
        self,
        tags: TagsService,
        media: MediaService,
        access: AccessService,
        storage: StorageService,
        relayout: Relayout,
        auto_tagging: AutoTaggingSettings,
    ) -> None:
        self._tags = tags
        self._media = media
        self._access = access
        self._storage = storage
        self._relayout = relayout
        self._auto_tagging = auto_tagging

    def rename_tag(self, old_tag: TagName, new_tag_text: str, user_id: int | None) -> tuple[TagName, JobInfo | None]:
        """An existing new tag is merged; a rating may become a new value. An owner gives its new name to every tag it
        owns. Returns the job that moves the affected files, if any. Raises 404 not_found, 422 invalid_tag (also for
        another namespace: a tag stays in its own), or 422 namespace_read_only for meta."""
        new_tag = self._checked_new_tag(old_tag, new_tag_text)
        if new_tag == old_tag:
            return new_tag, None

        changed_ids: list[int] = []
        namespaces: set[str] = set()
        if old_tag.namespace == COPYRIGHT_NAMESPACE:
            # Made first with its owner, so that the owned tags bring it as it is, not a namesake without owner
            if not self._tags.tag_exists(new_tag):
                self._tags.create_tag(new_tag)

            # The owner's own terms first: renaming its tags takes the old owner tag off the items
            namespace_names = self._tags.namespace_names()
            self._rewrite_terms(lambda term: renamed_in_term(term, old_tag, new_tag, namespace_names))
            self._rewrite_terms(lambda term: owner_renamed_in_term(term, old_tag.name, new_tag.name, namespace_names))
            for owned in self._tags.owned_tags(old_tag.name):
                if owned.namespace == COPYRIGHT_NAMESPACE:  # a game goes along as it is, being one tag of its name
                    self._tags.set_copyright_owner(owned.name, new_tag.name)
                    changed_ids += self._media.complete_again(TagName(COPYRIGHT_NAMESPACE, owned.name, new_tag.name))
                else:
                    changed_ids += self._rename(owned, TagName(owned.namespace, owned.name, new_tag.name), namespaces)

        changed_ids += self._rename(old_tag, new_tag, namespaces)
        return new_tag, self._relayout_if_needed(changed_ids, namespaces, user_id)

    def merge_preview(self, old_tag: TagName, new_tag_text: str) -> MergePreview | None:
        """What rename_tag() would merge; None if the new tag does not exist yet (or is the old one). Changes nothing.
        Raises what rename_tag() raises for the same input."""
        new_tag = self._checked_new_tag(old_tag, new_tag_text)
        if new_tag == old_tag or not self._tags.tag_exists(new_tag):
            return None

        owned = self._tags.owned_tags(old_tag.name) if old_tag.namespace == COPYRIGHT_NAMESPACE else []
        owned = [tag for tag in owned if tag.namespace != COPYRIGHT_NAMESPACE]  # games go along unmerged
        merged_owned = [
            (tag, renamed)
            for tag in owned
            if self._tags.tag_exists(renamed := TagName(tag.namespace, tag.name, new_tag.name))
        ]
        plan = self._media.merge_plan(old_tag, new_tag)
        dropped = [row for tag, renamed in merged_owned for row in self._media.merge_plan(tag, renamed).dropped]
        dropped += plan.dropped
        merged_away = {old_tag, *(tag for tag, _renamed in merged_owned)}
        return MergePreview(
            old_tag,
            new_tag,
            self._tags.media_count(old_tag) or 0,
            self._tags.media_count(new_tag) or 0,
            merged_owned,
            plan.implications.get(new_tag, []),
            [row for row in dropped if merged_away & set(row)],
            [row for row in dropped if not merged_away & set(row)],
        )

    def set_owner(self, tag: TagName, owner: str | None, user_id: int | None) -> tuple[TagName, JobInfo | None]:
        """For every item with the tag: a rename to name@owner, or to the name alone; merged if that exists. A copyright
        tag, being one tag of its name, gets the owner itself, and its items and those of its tags get the owner's
        copyright tag; restricted tags keep hiding what they hid. Raises what rename_tag() raises, and 422 invalid_tag
        for an owner beyond two levels."""
        if tag.namespace != COPYRIGHT_NAMESPACE:
            return self.rename_tag(tag, str(TagName(tag.namespace, tag.name, owner)), user_id)

        self._check_admin_may_change(tag.namespace)
        self._check_exists(tag)
        new_tag = self.checked_copyright_owner(tag, owner)
        if new_tag == tag:
            return tag, None

        if tag.owner is not None:
            namespace_names = self._tags.namespace_names()
            self._rewrite_terms(lambda term: owner_left_in_term(term, tag, tag.owner, namespace_names))

        self._tags.set_copyright_owner(tag.name, new_tag.owner)
        self._media.complete_again(new_tag)
        return new_tag, None  # copyright tags are in no folder

    def checked_copyright_owner(self, tag: TagName, owner: str | None) -> TagName:
        """The copyright tag with that owner, typed as it may be. Two levels: refused for an owner that has an owner
        itself, and for a tag that owns another copyright tag. Raises 422 invalid_tag."""
        if owner is None:
            return TagName(COPYRIGHT_NAMESPACE, tag.name)

        new_tag = self._tags.parse_tag(str(TagName(COPYRIGHT_NAMESPACE, tag.name, owner)))
        if new_tag.owner == tag.name:
            raise _invalid_owner("A copyright tag cannot own itself.", new_tag)

        owners = self._tags.copyright_owners()
        if new_tag.owner in owners:
            raise _owner_has_one(new_tag.owner, owners[new_tag.owner], new_tag)

        owned = next((game for game, its_owner in owners.items() if its_owner == tag.name), None)
        if owned is not None:
            detail = f"copyright:{tag.name} owns copyright:{owned}: a copyright tag that owns another has no owner."
            raise _invalid_owner(detail, new_tag)

        return new_tag

    def create_tag(self, tag_text: str) -> TagName:
        """A tag no media item has yet, so that it is suggested; also an owner. Raises 409 already_exists,
        422 invalid_tag or 422 namespace_read_only."""
        tag = self._tags.parse_tag(tag_text)
        self._check_admin_may_change(tag.namespace)
        self._tags.create_tag(tag)
        return tag

    def delete_tag(self, tag: TagName, user_id: int | None) -> JobInfo | None:
        """The tags a deleted owner owned stay, without owner (merged into the tag of that name, if there is one), and
        a term naming the owner names them instead. The items of a deleted rating get rating_after() instead. Returns
        the job that moves the affected files, if any. Raises 404 not_found, 409 last_rating or rating_in_use, or 422
        namespace_read_only."""
        self._check_admin_may_change(tag.namespace)
        self._check_exists(tag)
        namespace_names = self._tags.namespace_names()
        if tag.namespace == COPYRIGHT_NAMESPACE:
            return self._delete_owner(tag, user_id)

        next_rating = None
        if tag.namespace == RATING_NAMESPACE:
            next_rating, stricter = self.rating_after(tag)
            if stricter:
                return self.rename_tag(tag, str(next_rating), user_id)[1]

        namesakes = self._tags.has_namesakes(tag)
        self._rewrite_terms(lambda term: without_tag_in_term(term, tag, namespace_names, namesakes))
        changed_ids = self._media.replace_tag(tag, next_rating)
        if tag.namespace == CATEGORY_NAMESPACE:
            self._auto_tagging.category_gone(tag)
        return self._relayout_if_needed(changed_ids, {tag.namespace}, user_id)

    def order_ratings(self, names: list[str], confirmed: bool = False) -> dict[str, list[str]]:
        """The most open first. Unless confirmed, changes nothing if a user would see more, and gives what each of them
        would. Raises 409 ratings_changed."""
        if sorted(names) == sorted(rating.name for rating in self._tags.ratings()) and not confirmed:
            newly_visible = self._access.newly_visible_ratings(names)
            if newly_visible:
                return newly_visible

        self._tags.order_ratings(names)
        return {}

    def rating_after(self, rating: TagName) -> tuple[TagName, bool]:
        """What the items get once it is deleted, as every item has a rating: the next stricter one, or the next more
        open one for the strictest; and whether it is stricter. Raises 404 not_found or 409 last_rating."""
        self._check_exists(rating)
        ratings = self._tags.ratings()
        place = ratings.index(rating)
        if place + 1 < len(ratings):
            return ratings[place + 1], True

        if place == 0:
            raise Problem(409, "last_rating", "The last rating", "Every photo and video needs a rating.")

        return ratings[place - 1], False

    def add_implication(self, tag: TagName, implied_text: str, user_id: int | None) -> JobInfo | None:
        """Every item with the tag gets the implied tag (created if new), now and from now on. Returns the job that
        moves the affected files, if any. Raises 404 not_found for an unknown tag, or 422 invalid_implication: a tag
        implying itself, also through others; album, meta or copyright tags; a fixed value that does not exist; two
        values of a single-value namespace for the tag, or for an item that has it."""
        self._check_exists(tag)
        implied = self._tags.parse_tag(implied_text)
        if not (self.takes_implications(tag.namespace) and self.takes_implications(implied.namespace)):
            raise _invalid_implication("Album, meta and copyright tags neither imply nor are implied.")

        try:
            [implied] = self._tags.resolve_tags([implied_text])  # a rating must be one of the ratings
        except Problem as problem:
            raise _invalid_implication(problem.detail or problem.title) from None

        implications = self._tags.implications()
        if implied == tag or tag in implied_tags([implied], implications):
            raise _invalid_implication(f"{implied} would imply {tag} again: a tag cannot imply itself.")

        with_new = implications | {tag: [*implications.get(tag, []), implied]}
        conflict = conflicting_values(implied_tags([tag], with_new), self._tags.single_value_namespace_names())
        if conflict is not None:
            namespace, values = conflict
            raise _invalid_implication(f"{tag} would imply two values of {namespace}: {_listed(values)}.")

        self._tags.add_implication(tag, implied)
        try:
            changed_ids = self._media.complete_again(tag)
        except Problem as problem:
            self._tags.remove_implication(tag, implied)
            values = problem.extra.get("tags", [])
            raise _invalid_implication(
                f"Some items with {tag} would get two values of {problem.extra.get('namespace')}: {', '.join(values)}."
            ) from None

        namespaces = {tag.namespace for tag in implied_tags([tag], with_new)}
        return self._relayout_if_needed(changed_ids, namespaces, user_id)

    def remove_implication(self, tag: TagName, implied: TagName) -> None:
        """The items keep their tags. Raises 404 not_found."""
        if not self._tags.remove_implication(tag, implied):
            raise Problem(404, "not_found", "Implication not found")

    def delete_namespace(self, name: str) -> None:
        """Raises 404 not_found, or 409 namespace_in_use for a built-in namespace or one the path template uses (so no
        file moves)."""
        self._tags.check_namespace_removable(name)
        namespace_names = self._tags.namespace_names()
        self._rewrite_terms(lambda term: without_namespace_in_term(term, name, namespace_names))
        self._media.delete_namespace_tags(name)
        self._tags.delete_namespace(name)

    def _delete_owner(self, owner: TagName, user_id: int | None) -> JobInfo | None:
        owned = self._tags.owned_tags(owner.name)
        without_owner = [TagName(tag.namespace, tag.name) for tag in owned]
        # The owner's terms first, while its tags are still known: renaming them takes the owner tag off the items
        namespace_names = self._tags.namespace_names()
        for game in (tag for tag in owned if tag.namespace == COPYRIGHT_NAMESPACE):
            self._rewrite_terms(lambda term, game=game: owner_left_in_term(term, game, owner.name, namespace_names))
        self._rewrite_terms(lambda term: replaced_in_term(term, owner, without_owner, namespace_names))
        changed_ids: list[int] = []
        namespaces: set[str] = set()
        for tag, plain in zip(owned, without_owner):
            if tag.namespace == COPYRIGHT_NAMESPACE:  # a game stays one tag of its name, without owner
                self._tags.set_copyright_owner(tag.name, None)
                changed_ids += self._media.complete_again(plain)
            else:
                changed_ids += self._rename(tag, plain, namespaces)

        self._media.replace_tag(owner, None)  # no item has it any more
        return self._relayout_if_needed(changed_ids, namespaces, user_id)

    def _rename(self, old_tag: TagName, new_tag: TagName, namespaces: set[str]) -> list[int]:
        """The changed items' ids; adds the namespaces in which they may have changed."""
        namespace_names = self._tags.namespace_names()
        namesakes = self._tags.has_namesakes(old_tag)
        if old_tag.namespace == RATING_NAMESPACE and self._tags.tag_exists(new_tag):
            self._access.follow_rating_merge(old_tag, new_tag)

        self._rewrite_terms(lambda term: renamed_in_term(term, old_tag, new_tag, namespace_names, namesakes))
        if old_tag.namespace == CATEGORY_NAMESPACE:
            if not self._tags.tag_exists(new_tag):
                self._tags.create_tag(new_tag)

            self._auto_tagging.follow_category_rename(old_tag, new_tag)

        changed_ids = self._media.replace_tag(old_tag, new_tag)
        if old_tag.namespace == CATEGORY_NAMESPACE:
            self._auto_tagging.category_gone(old_tag)
        implied = implied_tags([new_tag], self._tags.implications())
        namespaces |= {old_tag.namespace, new_tag.namespace, *(tag.namespace for tag in implied)}
        return changed_ids

    def _checked_new_tag(self, old_tag: TagName, new_tag_text: str) -> TagName:
        new_tag = self._tags.parse_tag(new_tag_text)
        self._check_admin_may_change(old_tag.namespace)
        if new_tag.namespace != old_tag.namespace:
            raise Problem(
                422,
                "invalid_tag",
                "Invalid tag",
                f"A tag stays in its namespace: {old_tag.namespace} tags are renamed to {old_tag.namespace} tags.",
                tag=new_tag_text,
            )

        self._check_exists(old_tag)
        if new_tag.namespace == COPYRIGHT_NAMESPACE:
            return self._renamed_copyright_tag(old_tag, new_tag, new_tag_text)

        return new_tag

    def _renamed_copyright_tag(self, old_tag: TagName, new_tag: TagName, new_tag_text: str) -> TagName:
        """A copyright name is one tag: renamed, it keeps its owner; merged, it gets the other's. Its owner is no part
        of a rename."""
        [existing] = self._tags.with_stored_owners([TagName(COPYRIGHT_NAMESPACE, new_tag.name)])
        owner = existing.owner if self._tags.tag_exists(existing) else old_tag.owner
        owns_games = any(tag.namespace == COPYRIGHT_NAMESPACE for tag in self._tags.owned_tags(old_tag.name))
        if owns_games and owner is not None:  # its games would be three levels down
            raise _owner_has_one(new_tag.name, owner, TagName(COPYRIGHT_NAMESPACE, new_tag.name, owner))

        if new_tag.owner is not None and new_tag.owner != owner:
            raise Problem(
                422,
                "invalid_tag",
                "Invalid tag owner",
                "A copyright tag keeps its owner when it is renamed.",
                tag=new_tag_text,
            )

        return TagName(COPYRIGHT_NAMESPACE, new_tag.name, owner)

    def takes_implications(self, namespace: str) -> bool:
        """Whether its tags may imply and be implied."""
        return namespace not in _WITHOUT_IMPLICATIONS

    def may_change(self, namespace: str) -> bool:
        """Whether the admin may add, rename and delete its tags: all but those the server sets from the files. Owners
        too, which users cannot set."""
        return namespace != META_NAMESPACE

    def _check_admin_may_change(self, namespace: str) -> None:
        if not self.may_change(namespace):
            raise Problem(
                422,
                "namespace_read_only",
                "Tags set by the server",
                f"The server sets the {namespace} tags from the files; they cannot be renamed, merged or deleted.",
            )

    def _check_exists(self, tag: TagName) -> None:
        if not self._tags.tag_exists(tag):
            raise Problem(404, "not_found", "Tag not found")

    def _rewrite_terms(self, rewrite: Callable[[str], str | None]) -> None:
        """Before the media change: after a crash in between, the tag still exists and the change can be repeated."""
        self._access.rewrite_restricted_tags(rewrite)
        self._auto_tagging.rewrite_terms(rewrite)

    def _relayout_if_needed(self, changed_ids: list[int], namespaces: set[str], user_id: int | None) -> JobInfo | None:
        if not changed_ids or not namespaces & self._storage.path_template_namespaces():
            return None

        return self._relayout.start(user_id, changed_ids)


def _invalid_owner(detail: str, tag: TagName) -> Problem:
    return Problem(422, "invalid_tag", "Invalid tag owner", detail, tag=str(tag))


def _owner_has_one(owner: str, its_owner: str, tag: TagName) -> Problem:
    detail = f"copyright:{owner} belongs to {its_owner}: a copyright tag that has an owner owns no other one."
    return _invalid_owner(detail, tag)


def _invalid_implication(detail: str) -> Problem:
    return Problem(422, "invalid_implication", "Invalid implication", detail)


def _listed(tags: list[TagName]) -> str:
    return ", ".join(str(tag) for tag in tags)


__all__ = ["MergePreview", "TagAdmin"]
