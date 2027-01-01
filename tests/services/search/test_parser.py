# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from datetime import date

import pytest

from photobook_db.services.search import All, AnyOf, DateMatch, Node, Not, QuotedMatch, TagMatch, parse_query
from photobook_db.utils.problems import Problem

from ...helpers import NAMESPACES


def tag(namespace: str, name: str) -> TagMatch:
    return TagMatch(namespace, name)


def starting(namespace: str, name: str) -> TagMatch:
    return TagMatch(namespace, name, any_name_starting=True)


def general(*names: str) -> tuple[TagMatch, ...]:
    return tuple(tag("general", name) for name in names)


def query(*terms: Node) -> All:
    return All(terms)


def parsed(text: str) -> All:
    return parse_query(text, NAMESPACES)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("general:tag1,tag2,tag3", query(All(general("tag1", "tag2", "tag3")))),
        ("tag1,tag2,tag3", query(All(general("tag1", "tag2", "tag3")))),
        ("rating:private|public", query(AnyOf((tag("rating", "private"), tag("rating", "public"))))),
        ("album:album_1,album_2", query(All((tag("album", "album_1"), tag("album", "album_2"))))),
        ("album:album_1|album_2", query(AnyOf((tag("album", "album_1"), tag("album", "album_2"))))),
        (
            "general:(tag_1,tag_2)|(tag_3,tag_4)",
            query(AnyOf((All(general("tag_1", "tag_2")), All(general("tag_3", "tag_4"))))),
        ),
        (
            "general:tag1,tag2,tag3 category:artwork rating:private|public album:album_1,album_2",
            query(
                All(general("tag1", "tag2", "tag3")),
                tag("category", "artwork"),
                AnyOf((tag("rating", "private"), tag("rating", "public"))),
                All((tag("album", "album_1"), tag("album", "album_2"))),
            ),
        ),
        (
            "(category:photo,rating:public)|(category:artwork,author:sample_artist)",
            query(
                AnyOf((
                    All((tag("category", "photo"), tag("rating", "public"))),
                    All((tag("category", "artwork"), tag("author", "sample_artist"))),
                ))
            ),
        ),
        ("category:artwork|author:x", query(AnyOf((tag("category", "artwork"), tag("author", "x"))))),
        ("-rating:private|restricted", query(Not(AnyOf((tag("rating", "private"), tag("rating", "restricted")))))),
        (
            "(category:photo,-rating:private)|category:artwork",
            query(AnyOf((All((tag("category", "photo"), Not(tag("rating", "private")))), tag("category", "artwork")))),
        ),
        ("author:first*,second*", query(All((starting("author", "first"), starting("author", "second"))))),
        (
            "year:2024|2025 album:vacation*",
            query(
                AnyOf((
                    DateMatch(date(2024, 1, 1), date(2024, 12, 31)),
                    DateMatch(date(2025, 1, 1), date(2025, 12, 31)),
                )),
                starting("album", "vacation"),
            ),
        ),
        pytest.param("   ", All(()), id="empty_query_finds_every_item"),
        pytest.param("re:zero", query(tag("general", "re:zero")), id="unknown_prefix_stays_part_of_a_general_tag"),
        pytest.param(
            "album:(a1,a2)", query(All((tag("album", "a1"), tag("album", "a2")))),
            id="prefix_of_a_group_applies_inside_it",
        ),
        pytest.param(
            "album:(a1,category:photo)", query(All((tag("album", "a1"), tag("category", "photo")))),
            id="own_prefix_wins_over_the_groups",
        ),
        pytest.param("character:*", query(starting("character", "")), id="star_alone_means_any_tag_in_the_namespace"),
        pytest.param(
            "Author:First* SUMMER", query(starting("author", "first"), tag("general", "summer")),
            id="values_and_prefixes_are_normalised_like_tags",
        ),
        pytest.param(
            "-a,b", query(Not(All(general("a", "b")))), id="minus_at_the_start_of_a_term_negates_all_of_it"
        ),
        ("character:Hero@Sample_Studio", query(TagMatch("character", "hero", owner="sample_studio"))),
        ("hero@studio_a|hero", query(AnyOf((TagMatch("general", "hero", owner="studio_a"), tag("general", "hero"))))),
        ('album:"Summer trip"', query(QuotedMatch("album", "Summer trip"))),
        (
            '"summer trip"*  beach',
            query(QuotedMatch("general", "summer trip", any_ending=True), tag("general", "beach")),
        ),
        (
            '-album:"a b"|"c  d",e "f g"',
            query(
                Not(AnyOf((QuotedMatch("album", "a b"), All((QuotedMatch("album", "c  d"), tag("album", "e")))))),
                QuotedMatch("general", "f g"),
            ),
        ),
        (
            '(album:"a b",-"c d")|x y',
            query(
                AnyOf((All((QuotedMatch("album", "a b"), Not(QuotedMatch("general", "c d")))), tag("general", "x"))),
                tag("general", "y"),
            ),
        ),
        pytest.param(
            'album:" (a|b), -c* rating:x@y "', query(QuotedMatch("album", "(a|b), -c* rating:x@y")),
            id="no_operators_in_quotes",
        ),
        pytest.param('album:"the ""big"" one"', query(QuotedMatch("album", 'the "big" one')), id="two_quotes_are_one"),
        pytest.param('5"_disc a"b', query(*general('5"_disc', 'a"b')), id="a_quote_inside_a_value_is_a_character"),
        pytest.param('album:"Cafe\u0301 x"', query(QuotedMatch("album", "Caf\u00e9 x")), id="quoted_text_is_composed"),
    ],
)
def test_examples(text: str, expected: All) -> None:
    assert parsed(text) == expected


def test_without_quotes_they_are_part_of_a_name() -> None:
    """As a stored restriction has them"""
    assert parse_query('general:"hero"', NAMESPACES, quotes=False) == query(tag("general", '"hero"'))


@pytest.mark.parametrize(
    ("text", "position"), [("album:trip", 0), ('x -ALBUM:"a b"', 3), ("(x,album:*)", 3), ("general:(x|album:a)", 11)]
)
def test_a_refused_prefix_says_why(text: str, position: int) -> None:
    with pytest.raises(Problem) as raised:
        parse_query(text, NAMESPACES, refused_prefixes={"album": "Not by album"})

    assert (raised.value.code, raised.value.detail) == ("invalid_query", "Not by album")
    assert raised.value.extra["position"] == position


def test_quoted_text_as_a_tag() -> None:
    assert QuotedMatch("general", "Summer  Trip", any_ending=True).as_tag() == starting("general", "summer_trip")


@pytest.mark.parametrize(
    ("text", "first", "last"),
    [
        ("month:2024-02", date(2024, 2, 1), date(2024, 2, 29)),  # a leap year
        ("month:2025-12", date(2025, 12, 1), date(2025, 12, 31)),
        ("date:2025-07-14", date(2025, 7, 14), date(2025, 7, 14)),
        ("date:2025-01-01..2025-06-30", date(2025, 1, 1), date(2025, 6, 30)),
        ("year:2020..2022", date(2020, 1, 1), date(2022, 12, 31)),
    ],
)
def test_dates(text: str, first: date, last: date) -> None:
    assert parsed(text) == query(DateMatch(first, last))


@pytest.mark.parametrize(
    ("text", "position", "detail"),
    [
        ("(a,b", 4, "Expected ')'"),
        ('x album:"a b', 8, "Expected a closing '\"'"),
        ('album:"  " x', 6, "Expected a value"),
        ('"a b"c d', 5, "Unexpected 'c'"),
        ('"a b"@c', 5, "Unexpected '@'"),
        ('("a b" c)', 6, "Expected ')'; a space ends a term, so a group cannot contain spaces"),
        ('year:"2025"', 5, "Expected a year like 2025"),
        ("a)", 1, "Unexpected ')'"),
        ("a,,b", 2, "Expected a value"),
        ("|a", 0, "Expected a value"),
        ("a|", 2, "Expected a value"),
        ("-", 1, "Expected a value"),
        ("p*l", 1, "'*' can only be at the end of a value"),
        ("general:(a, b)", 11, "Expected a value; a space ends a term, so a group cannot contain spaces"),
        ("general:(a ,b)", 10, "Expected ')'; a space ends a term, so a group cannot contain spaces"),
        ("year:20x5", 5, "Expected a year like 2025"),
        ("month:2025-7", 6, "Expected a month like 2025-07"),
        ("date:2025-13-01", 5, "No such date: 2025-13-01"),
        ("date:2025-06-30..2025-01-01", 5, "The range ends before it starts"),
        ("date:2025-01-01..later", 17, "Expected a date like 2025-07-14"),
        ("hero@studio_*", 12, "'*' cannot be combined with an owner"),
        ("@sample_studio", 0, "Expected a tag name before '@'"),
        ("hero@", 5, "Expected one owner's name after '@'"),
        ("hero@a@b", 5, "Expected one owner's name after '@'"),
        pytest.param(
            "summer beach,,sand", 13, "Expected a value", id="error_position_counts_from_the_start_of_the_whole_query"
        ),
    ],
)
def test_errors_say_what_was_expected_and_where(text: str, position: int, detail: str) -> None:
    with pytest.raises(Problem) as raised:
        parsed(text)

    assert (raised.value.status, raised.value.code) == (400, "invalid_query")
    assert (raised.value.extra["position"], raised.value.detail) == (position, detail)
