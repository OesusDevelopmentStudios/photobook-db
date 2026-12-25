# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Which tags an item gets from its duplicates when they are merged into it."""

from photobook_db.services.tags import CATEGORY_NAMESPACE, META_NAMESPACE, RATING_NAMESPACE, TagName

Origins = dict[TagName, str]  # an item's tags, each with who gave it

# An item that gets a tag from two sides keeps the first of these
ORIGIN_STRENGTH = ("user", "kept", "owner", "auto")


def stronger_origin(first: str, second: str) -> str:
    return min(first, second, key=ORIGIN_STRENGTH.index)


def differing_values(
    kept: Origins, others: list[Origins], single_value: set[str], ratings: list[TagName]
) -> dict[str, list[TagName]]:
    """By namespace with one value per item: the values, if there are several, the suggested one first. That is the
    kept item's, but of ratings the strictest: a more open one could show the item to someone who may not see it.
    ratings: all, the most open first"""
    values: dict[str, dict[TagName, None]] = {}
    for tag in (tag for tags in (kept, *others) for tag in tags):
        if tag.namespace in single_value:
            values.setdefault(tag.namespace, {})[tag] = None

    differing = {namespace: list(tags) for namespace, tags in values.items() if len(tags) > 1}
    if RATING_NAMESPACE in differing:
        differing[RATING_NAMESPACE].sort(key=ratings.index, reverse=True)

    return differing


def brought_tags(
    kept: Origins, others: list[Origins], chosen: dict[str, TagName], blocked: set[TagName]
) -> Origins:
    """What the others' tags add to the kept item's, with their origins. Not their meta tags, which describe the file,
    nor copyright tags that follow from owners, as they come by themselves. The tagger's tags come only within the
    category they were learned in, and not if they are blocked from the item. chosen: the value of each namespace of
    differing_values(); a human confirmed it."""
    category = chosen.get(CATEGORY_NAMESPACE) or _category(kept) or next(filter(None, map(_category, others)), None)
    brought: Origins = {}
    for tags in others:
        for tag, origin in tags.items():
            if tag.namespace == META_NAMESPACE or tag.namespace in chosen or origin == "owner":
                continue
            if origin == "auto" and (tag in blocked or _category(tags) != category):
                continue

            brought[tag] = stronger_origin(origin, brought.get(tag, origin))

    for tag in chosen.values():
        origins = [tags[tag] for tags in (kept, *others) if tag in tags]
        brought[tag] = "kept" if set(origins) == {"auto"} else min(origins, key=ORIGIN_STRENGTH.index)

    return brought


def _category(tags: Origins) -> TagName | None:
    return next((tag for tag in tags if tag.namespace == CATEGORY_NAMESPACE), None)
