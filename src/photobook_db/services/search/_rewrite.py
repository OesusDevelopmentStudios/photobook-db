# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Wildcards are patterns, not tags, so a renamed or deleted tag leaves them alone; a removed namespace takes
them too."""

from collections.abc import Callable, Collection

from photobook_db.services.search._parser import All, AnyOf, DateMatch, Node, Not, TagMatch, parse_query
from photobook_db.services.tags import TagName


def renamed_in_term(term: str, old_tag: TagName, new_tag: TagName, namespace_names: Collection[str]) -> str:
    tree = _parse_term(term, namespace_names)
    if not _names(tree, lambda node: _is_tag(node, old_tag)):
        return term

    return term_text(_renamed(tree, old_tag, new_tag))


def without_tag_in_term(term: str, tag: TagName, namespace_names: Collection[str]) -> str | None:
    """The term without the tag, read as one no media item has: a|b → b, a,-b → a. None if the term then matches
    nothing; kept as written if it matches everything, as it still does."""
    return _without_in_term(term, lambda node: _is_tag(node, tag), namespace_names)


def without_namespace_in_term(term: str, namespace: str, namespace_names: Collection[str]) -> str | None:
    """Call it while the namespace still exists: afterwards the term would read its tags as general ones."""
    return _without_in_term(
        term, lambda node: isinstance(node, TagMatch) and node.namespace == namespace, namespace_names
    )


def _without_in_term(term: str, goes: Callable[[Node], bool], namespace_names: Collection[str]) -> str | None:
    tree = _parse_term(term, namespace_names)
    if not _names(tree, goes):
        return term

    remaining = _without(tree, goes)
    if remaining is False:
        return None

    return term if remaining is True else term_text(remaining)


def term_text(node: Node) -> str:
    """One term that parses back to the same tree. Every tag is written with its namespace."""
    if isinstance(node, Not):
        return f"({_text(node)})"  # a leading '-' would be refused in a stored term

    return _text(node)


def _text(node: Node) -> str:
    if isinstance(node, TagMatch):
        return f"{node.namespace}:{node.name}{'*' if node.any_name_starting else ''}"

    if isinstance(node, DateMatch):
        last = "" if node.last == node.first else f"..{node.last.isoformat()}"
        return f"date:{node.first.isoformat()}{last}"

    if isinstance(node, Not):
        return f"-{_grouped(node.operand)}"

    if isinstance(node, All):
        # ',' binds more tightly than '|'; groups inside groups keep their parentheses, so the tree stays the same
        return ",".join(_grouped(part) for part in node.operands)

    assert isinstance(node, AnyOf)
    return "|".join(f"({_text(part)})" if isinstance(part, AnyOf) else _text(part) for part in node.operands)


def _grouped(node: Node) -> str:
    return f"({_text(node)})" if isinstance(node, (All, AnyOf)) else _text(node)


def _parse_term(term: str, namespace_names: Collection[str]) -> Node:
    [tree] = parse_query(term, namespace_names).operands
    return tree


def _is_tag(node: Node, tag: TagName) -> bool:
    return isinstance(node, TagMatch) and not node.any_name_starting and TagName(node.namespace, node.name) == tag


def _names(node: Node, matches: Callable[[Node], bool]) -> bool:
    if isinstance(node, Not):
        return _names(node.operand, matches)

    if isinstance(node, (All, AnyOf)):
        return any(_names(operand, matches) for operand in node.operands)

    return matches(node)


def _renamed(node: Node, old_tag: TagName, new_tag: TagName) -> Node:
    if _is_tag(node, old_tag):
        return TagMatch(new_tag.namespace, new_tag.name)

    if isinstance(node, Not):
        return Not(_renamed(node.operand, old_tag, new_tag))

    if isinstance(node, (All, AnyOf)):
        operands = tuple(dict.fromkeys(_renamed(operand, old_tag, new_tag) for operand in node.operands))
        return operands[0] if len(operands) == 1 else type(node)(operands)

    return node


def _without(node: Node, goes: Callable[[Node], bool]) -> Node | bool:
    """The goners match nothing; a node that no longer depends on anything else becomes True or False."""
    if goes(node):
        return False

    if isinstance(node, Not):
        operand = _without(node.operand, goes)
        return not operand if isinstance(operand, bool) else Not(operand)

    if isinstance(node, (All, AnyOf)):
        deciding = isinstance(node, AnyOf)  # one True decides an OR, one False an AND
        operands: list[Node] = []
        for operand in (_without(operand, goes) for operand in node.operands):
            if operand is deciding:
                return deciding

            if not isinstance(operand, bool):
                operands.append(operand)

        if not operands:
            return not deciding

        return operands[0] if len(operands) == 1 else type(node)(tuple(operands))

    return node
