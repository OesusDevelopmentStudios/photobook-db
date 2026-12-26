# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What a change of its tags does to one media item: implications, owners, ratings, and who gave each tag. Nothing here
reads or writes the database."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Literal

from photobook_db.services.media._merging import stronger_origin
from photobook_db.services.tags import (
    CATEGORY_NAMESPACE,
    COPYRIGHT_NAMESPACE,
    RATING_NAMESPACE,
    TagName,
    conflicting_values,
    implied_tags,
    owner_copyright_tags,
)
from photobook_db.utils.problems import Problem

# Given the tags an item would have after a change; raises a Problem to cancel the whole change.
TagChangeCheck = Callable[[list[TagName]], None]
Changer = Literal["user", "admin", "tagger"]  # who changes an item's tags


@dataclass(frozen=True)
class TagChange:
    media_id: int
    removed: list[TagName]
    added: dict[TagName, str]  # with their origins
    marked: dict[TagName, str]  # tags the item keeps, with a new origin
    blocked: list[TagName]  # the tagger never adds them to the item again
    unblocked: list[TagName]


@dataclass(frozen=True)
class ChangeRules:
    """What each item's change needs, read once for all of them."""

    single_value: set[str]
    implications: dict[TagName, list[TagName]]
    check: TagChangeCheck
    by: Changer
    default_rating: TagName | None  # the most open one; None only in a library without ratings
    copyright_owners: dict[str, str]  # each copyright tag that has an owner, with its owner's name
    merged: tuple[TagName, TagName] | None = None
    brought: dict[TagName, str] = field(default_factory=dict)  # those of the additions that have an origin already


def no_check(_tags: list[TagName]) -> None:
    """Admins are never restricted."""


def tag_change(
    media_id: int, old_tags: dict[TagName, str], additions: list[TagName], removals: set[TagName], rules: ChangeRules
) -> TagChange | None:
    """None if nothing changes. A user adding a tag the tagger gave keeps it, and taking one off blocks it. A rating can
    be replaced, not taken off: without another it stays. Raises what completed_tags_of() raises."""
    by_user = rules.by == "user"
    # Those that follow from owners are found anew, in completed_tags_of()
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
    new_tags = completed_tags_of(changed, rules, rating)
    # The category after the implications: one may bring another
    outdated = _of_the_old_category(old_tags, new_tags) - set(rules.brought) if rules.merged is None else set()
    if outdated:
        changed = [tag for tag in changed if tag not in outdated]
        new_tags = completed_tags_of(changed, rules, rating)
    origins = _origins(new_tags, _merged_origins(old_tags, rules), additions, rules.implications, rules.by)
    origins |= {tag: "owner" for tag in new_tags if follows_from_owners(tag, changed)}
    if by_user:
        blocked += [
            tag for tag, origin in old_tags.items()
            if tag not in new_tags and origin in ("auto", "kept") and tag not in outdated
        ]

    change = TagChange(
        media_id,
        removed=[tag for tag in old_tags if tag not in new_tags],
        added={tag: origins[tag] for tag in new_tags if tag not in old_tags},
        marked={tag: origins[tag] for tag in new_tags if tag in old_tags and origins[tag] != old_tags[tag]},
        blocked=list(dict.fromkeys(blocked)),
        unblocked=[tag for tag in new_tags if origins[tag] != "auto" and old_tags.get(tag, "auto") == "auto"],
    )
    return change if change.removed or change.added or change.marked else None


def change_unless_conflicting(
    media_id: int, old_tags: dict[TagName, str], additions: list[TagName], removals: set[TagName], rules: ChangeRules
) -> TagChange | None:
    """For changes nobody waits for an answer to: without the additions if their implications give two values of a
    single-value namespace, and no change at all if the item's own tags do (until an admin settles it)."""
    for tried in (additions, []) if additions else ([],):
        try:
            return tag_change(media_id, old_tags, tried, removals, rules)
        except Problem as problem:
            if problem.code != "implication_conflict":
                raise

    return None


def completed_tags_of(tags: list[TagName], rules: ChangeRules, rating: TagName | None) -> list[TagName]:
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


def _rating_of(tags: Iterable[TagName]) -> TagName | None:
    return next((tag for tag in tags if tag.namespace == RATING_NAMESPACE), None)


def _of_the_old_category(old_tags: dict[TagName, str], changed: list[TagName]) -> set[TagName]:
    """The tagger's tags, when the item's category changes: they were learned in the old one. Not when the category
    itself is renamed or merged."""
    old_category = {tag for tag in old_tags if tag.namespace == CATEGORY_NAMESPACE}
    new_category = {tag for tag in changed if tag.namespace == CATEGORY_NAMESPACE}
    if old_category == new_category:
        return set()

    return {tag for tag, origin in old_tags.items() if origin == "auto"}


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


def _merged_origins(old_tags: dict[TagName, str], rules: ChangeRules) -> dict[TagName, str]:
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


def follows_from_owners(tag: TagName, given: list[TagName]) -> bool:
    """For a tag completed_tags_of() gave: nobody set it by hand."""
    return tag.namespace == COPYRIGHT_NAMESPACE and tag not in given
