# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What the server asks the tagger process to learn and apply, and its answers, as they go through the pipe. Items are
places in the category's list of pictures: the process never sees the library's ids."""

from dataclasses import asdict, dataclass, field
from typing import Any

from photobook_db.services.auto_tagging._fingerprints import Picture


@dataclass(frozen=True)
class TagItems:
    yes: list[int]  # a human gave the tag
    removed: list[int]  # blocked: a human took the tagger's tag off
    automatic: list[int]  # the tagger gave it


@dataclass(frozen=True)
class LearnRequest:
    category: str  # names the category's model choice and rules in the tagger's file
    model: str | None  # None: compare both, when due
    numbers: dict[str, tuple[int, int]]  # by model: the examples a tag needs, and the percent it must be right
    pictures: list[Picture]  # the category's items, in the order they were imported
    human_tag_counts: list[int]  # of the learned kind, for each picture
    tags: dict[str, TagItems]  # those with at least the lowest number of examples

    def to_json(self) -> dict[str, Any]:
        return {"do": "learn", **asdict(self)}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "LearnRequest":
        return cls(
            data["category"],
            data["model"],
            {model: (examples, percent) for model, (examples, percent) in data["numbers"].items()},
            [Picture(**picture) for picture in data["pictures"]],
            data["human_tag_counts"],
            {tag: TagItems(**items) for tag, items in data["tags"].items()},
        )


@dataclass(frozen=True)
class TagResult:
    examples: int
    accuracy: float  # in its own test: the share of right ones among the items it would add the tag to
    found: float  # in its own test: the share of the human examples among them
    ready: bool


@dataclass(frozen=True)
class LearnResult:
    model: str | None  # the one used; None while there is nothing to learn
    rankings: dict[str, float] = field(default_factory=dict)  # of a comparison made now, by model
    missing: dict[str, list[Picture]] = field(default_factory=dict)  # by model: read these first, then ask again
    tags: dict[str, TagResult] = field(default_factory=dict)  # each learned tag's own test
    add: dict[str, list[int]] = field(default_factory=dict)  # by tag: items it would add the tag to
    take_back: dict[str, list[int]] = field(default_factory=dict)  # by tag: items it would take its own tag from

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "LearnResult":
        return cls(
            data["model"],
            data["rankings"],
            {model: [Picture(**picture) for picture in pictures] for model, pictures in data["missing"].items()},
            {tag: TagResult(**result) for tag, result in data["tags"].items()},
            data["add"],
            data["take_back"],
        )


@dataclass(frozen=True)
class ApplyRequest:
    """New or changed pictures through a category's rules, without learning again."""

    category: str
    model: str  # whose rules: the one the category's last learning used
    pictures: list[Picture]
    tags: list[list[str]]  # each picture's tags now, any origin
    automatic: list[list[str]]  # those of them the tagger gave

    def to_json(self) -> dict[str, Any]:
        return {"do": "apply", **asdict(self)}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "ApplyRequest":
        pictures = [Picture(**picture) for picture in data["pictures"]]
        return cls(data["category"], data["model"], pictures, data["tags"], data["automatic"])


@dataclass(frozen=True)
class ApplyResult:
    add: list[list[str]]  # for each picture
    take_back: list[list[str]]
    missing: list[Picture]  # without a fingerprint by the model: read these first

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "ApplyResult":
        return cls(data["add"], data["take_back"], [Picture(**picture) for picture in data["missing"]])
