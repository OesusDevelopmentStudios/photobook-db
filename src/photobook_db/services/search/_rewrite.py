# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What a stored term (a restricted tag, a term of the tagger) becomes when tags change: the terms that take its place,
none if it goes. Wildcards are patterns, not tags, so a renamed or deleted tag leaves them alone; a removed namespace
takes them too. A term without owner names every owner's tag of its name: while another of them is left
(namesakes_remain), it keeps naming them, so that a restriction never lets more through."""

from collections.abc import Callable

from photobook_db.services.search._parser import TagMatch
from photobook_db.services.tags import OWNER_SEPARATOR, TagName

TermRewrite = Callable[[TagMatch], list[TagMatch]]


def renamed_in_term(
    term: TagMatch, old_tag: TagName, new_tag: TagName, namesakes_remain: bool = False
) -> list[TagMatch]:
    """character:hero stays when hero gets an owner; with namesakes left, hero → villain gives hero and villain."""
    if not _names_tag(term, old_tag):
        return [term]

    if term.owner is None and _names_tag(term, new_tag):
        return [term]  # hero names hero@sample_studio too

    renamed = _match_of(new_tag)
    return [term, renamed] if term.owner is None and namesakes_remain else [renamed]


def replaced_in_term(term: TagMatch, tag: TagName, replacements: list[TagName]) -> list[TagMatch]:
    """A term naming the tag names the replacements instead: a deleted owner's restriction copyright:sample_studio →
    character:hero and general:kid, the tags it owned."""
    return [_match_of(new_tag) for new_tag in replacements] if _names_tag(term, tag) else [term]


def owner_left_in_term(term: TagMatch, owned: TagName, old_owner: str) -> list[TagMatch]:
    """The copyright tag `owned` (a game) no longer belongs to old_owner (a studio): a term naming the studio, or a tag
    of the studio's (hero@sample_studio, which found the game's hero too), is joined by one naming the game's, so that
    they still find what it found."""
    if term == TagMatch(owned.namespace, old_owner):  # the studio itself
        return [term, TagMatch(owned.namespace, owned.name)]

    if term.owner != old_owner:
        return [term]

    if (term.namespace, term.name) == (owned.namespace, owned.name):  # the game itself, now without owner
        return [TagMatch(owned.namespace, owned.name)]

    return [term, TagMatch(term.namespace, term.name, owner=owned.name)]


def owner_renamed_in_term(term: TagMatch, old_owner: str, new_owner: str) -> list[TagMatch]:
    """An owner renamed, or merged into another: its tags are named with the new name, also those that are its only
    through a copyright tag it owns (hero@sample_studio for the hero of its game)."""
    return [TagMatch(term.namespace, term.name, owner=new_owner) if term.owner == old_owner else term]


def without_tag_in_term(term: TagMatch, tag: TagName, namesakes_remain: bool = False) -> list[TagMatch]:
    still_names_others = term.owner is None and namesakes_remain
    return [] if _names_tag(term, tag) and not still_names_others else [term]


def without_namespace_in_term(term: TagMatch, namespace: str) -> list[TagMatch]:
    return [] if term.namespace == namespace else [term]


def term_text(term: TagMatch) -> str:
    """As it is stored: with its namespace, so that it parses back to the same."""
    owner = "" if term.owner is None else f"{OWNER_SEPARATOR}{term.owner}"
    return f"{term.namespace}:{term.name}{'*' if term.any_name_starting else ''}{owner}"


def _match_of(tag: TagName) -> TagMatch:
    return TagMatch(tag.namespace, tag.name, owner=tag.owner)


def _names_tag(term: TagMatch, tag: TagName) -> bool:
    """Without owner, a term names the tag of any owner."""
    return (
        not term.any_name_starting
        and (term.namespace, term.name) == (tag.namespace, tag.name)
        and term.owner in (None, tag.owner)
    )
