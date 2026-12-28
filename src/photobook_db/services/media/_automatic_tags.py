# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What the tagger may add to an item and take back from it."""

from dataclasses import dataclass, field

from photobook_db.services.access import Restrictions
from photobook_db.services.tags import TagName, implied_tags, owner_copyright_tags


@dataclass(frozen=True)
class CategoryRules:
    """What the tagger follows in one category; the terms are matched as restricted tags are."""

    category: TagName
    skip: Restrictions  # an item with a matching tag is left alone
    never: Restrictions  # a matching tag is never added


@dataclass(frozen=True)
class TaggingItem:
    """An item as the tagger sees it."""

    id: int
    sha256: str
    revision: int
    storage_path: str
    video_duration_ms: int | None  # None for an image: a video is seen through its poster frame
    tags: dict[TagName, str]  # with their origins
    blocked: set[TagName]


@dataclass(frozen=True)
class AutomaticChange:
    """The tagger's change of one item."""

    media_id: int
    added: list[TagName] = field(default_factory=list)
    taken_back: list[TagName] = field(default_factory=list)


@dataclass(frozen=True)
class AutomaticChanges:
    """What the tagger's changes, or their removal, changed: the files of these media may belong elsewhere now, if the
    path template names one of the namespaces."""

    media_ids: list[int] = field(default_factory=list)
    namespaces: frozenset[str] = frozenset()  # of the tags added to them or taken off


def may_add(
    tag: TagName,
    old_tags: dict[TagName, str],
    blocked: set[TagName],
    implications: dict[TagName, list[TagName]],
    single_value: set[str],
    restrictions: Restrictions,
    never: Restrictions,
    copyright_owners: dict[str, str],
) -> bool:
    """Not if the tag, one it implies, or the owner of either is blocked on the item or matches "never"; not if it would
    replace a value of a single-value namespace that a human gave (so never a rating: every item has one, and none is
    the tagger's), or that a restriction names: taking one off could show the item to a restricted user. old_tags: the
    item's, with their origins; restrictions: every user's."""
    brought = [tag, *implied_tags([tag], implications)]
    brought += [owner for one in brought for owner in owner_copyright_tags(one, copyright_owners)]
    if any(one in blocked or never.is_tag_hidden(one) for one in brought):
        return False

    replaced = [
        old for old in old_tags
        if old.namespace in single_value and any(one.namespace == old.namespace and one != old for one in brought)
    ]
    return all(old_tags[old] == "auto" and not matches(old, restrictions) for old in replaced)


def may_take_back(tag: TagName, old_tags: dict[TagName, str], restrictions: Restrictions) -> bool:
    """Only its own tags, and none that a restriction names: only a human takes such a tag off."""
    return old_tags.get(tag) == "auto" and not matches(tag, restrictions)


def matches(tag: TagName, terms: Restrictions) -> bool:
    """By the tag itself, or by the copyright tags of its owner and of the owner's owner (which go with the owner's last
    tag)."""
    owners = terms.copyright_owners if tag.owner is not None else {}
    return any(terms.is_tag_hidden(one) for one in (tag, *owner_copyright_tags(tag, owners)))
