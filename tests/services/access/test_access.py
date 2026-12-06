# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from datetime import datetime

import pytest
from sqlalchemy import delete, select

from photobook_db.db import Database
from photobook_db.db.models import Media, Namespace, Tag, User, media_tag
from photobook_db.services.access import AccessService, Restrictions
from photobook_db.services.auth import AuthService, Role, UserInfo
from photobook_db.services.tags import TagName
from photobook_db.utils.problems import Problem

from ...helpers import NAMESPACES, PASSWORD

# name → (tags, taken_at)
LIBRARY = {
    "safe_photo": (["category:photo", "rating:public", "general:beach"], datetime(2024, 5, 1)),
    "private_art": (["category:artwork", "rating:private"], datetime(2024, 5, 2)),
    "hero_art": (["category:artwork", "character:hero"], datetime(2024, 5, 3)),
    "draft_art": (["category:artwork", "general:draft"], datetime(2024, 5, 4)),
    "draft_photo": (["general:draft", "general:photo"], datetime(2024, 5, 5)),
    "old_untagged": ([], datetime(2020, 1, 1)),
}


def tags(*texts: str) -> list[TagName]:
    return [TagName(*text.split(":")) for text in texts]


@pytest.fixture
def access(database: Database) -> AccessService:
    return AccessService(database, lambda: NAMESPACES)


@pytest.fixture
def users(database: Database) -> dict[str, UserInfo]:
    auth = AuthService(database)
    return {
        "restricted_user": auth.create_user("restricted_user", PASSWORD, Role.USER),
        "admin": auth.create_user("admin_user", PASSWORD, Role.ADMIN),
    }


@pytest.fixture
def library(database: Database) -> Database:
    with database.session() as session:
        namespace_rows = session.execute(select(Namespace.name, Namespace.id))
        namespace_ids = {name: namespace_id for name, namespace_id in namespace_rows}
        existing = session.execute(select(Namespace.name, Tag.name, Tag.id).join(Tag, Tag.namespace_id == Namespace.id))
        tag_ids = {f"{namespace}:{name}": tag_id for namespace, name, tag_id in existing}  # e.g. the ratings
        for number, (name, (tag_texts, taken_at)) in enumerate(LIBRARY.items()):
            image = Media(
                sha256=f"{number:064x}", storage_path=name, original_filename=name, mime_type="image/jpeg",
                width=1, height=1, file_size=1, taken_at=taken_at, taken_at_source="exif",
                imported_at=taken_at, updated_at=taken_at,
            )
            session.add(image)
            session.flush()
            for tag_text in tag_texts:
                if tag_text not in tag_ids:
                    namespace, tag_name = tag_text.split(":")
                    tag = Tag(namespace_id=namespace_ids[namespace], name=tag_name)
                    session.add(tag)
                    session.flush()
                    tag_ids[tag_text] = tag.id

                session.execute(media_tag.insert().values(media_id=image.id, tag_id=tag_ids[tag_text]))

        session.commit()

    return database


def restrictions(access: AccessService, user: UserInfo, restricted: list[str]) -> Restrictions:
    access.set_restricted_tags(user.id, restricted)
    return access.restrictions_for(user)


def visible(database: Database, user_restrictions: Restrictions) -> set[str]:
    with database.session() as session:
        return set(session.scalars(select(Media.original_filename).where(user_restrictions.visible_media_filter())))


def test_no_restrictions_until_set(access: AccessService, users: dict[str, UserInfo]) -> None:
    assert access.restricted_tags(users["restricted_user"].id) == []
    assert not access.restrictions_for(users["restricted_user"]).active


def test_replaces_the_whole_list_sorted_and_without_repeats(access: AccessService, users: dict[str, UserInfo]) -> None:
    access.set_restricted_tags(users["restricted_user"].id, ["rating:private", "character:*"])
    stored = access.set_restricted_tags(
        users["restricted_user"].id, [" rating:private ", "category:refs", "rating:private"]
    )

    assert stored == ["category:refs", "rating:private"]
    assert access.restricted_tags(users["restricted_user"].id) == stored


def test_tags_need_not_exist_yet(access: AccessService, users: dict[str, UserInfo]) -> None:
    assert access.set_restricted_tags(users["restricted_user"].id, ["rating:secret"]) == ["rating:secret"]


def test_a_tag_is_kept_with_its_namespace(access: AccessService, users: dict[str, UserInfo]) -> None:
    assert access.set_restricted_tags(users["restricted_user"].id, ["Beach", "author:an*"]) == [
        "author:an*",
        "general:beach",
    ]


@pytest.mark.parametrize(
    "tag", ["two tags", "-rating:private", "rating:private|restricted", "rating:private,draft", "(a", "year:2024"]
)
def test_refuses_anything_but_a_tag_or_pattern(access: AccessService, users: dict[str, UserInfo], tag: str) -> None:
    with pytest.raises(Problem) as raised:
        access.set_restricted_tags(users["restricted_user"].id, ["rating:private", tag])

    assert raised.value.extra["errors"][0]["field"] == "body.restricted_tags.1"
    assert access.restricted_tags(users["restricted_user"].id) == []


def test_admins_are_never_restricted(access: AccessService, users: dict[str, UserInfo]) -> None:
    access.set_restricted_tags(users["admin"].id, ["rating:private"])

    assert access.restricted_tags(users["admin"].id) == ["rating:private"]  # kept, in case the role changes
    assert not access.restrictions_for(users["admin"]).active


def test_restrictions_go_with_the_user(access: AccessService, users: dict[str, UserInfo], database: Database) -> None:
    access.set_restricted_tags(users["restricted_user"].id, ["rating:private"])

    with database.session() as session:
        session.execute(delete(User).where(User.id == users["restricted_user"].id))
        session.commit()

    assert access.restricted_tags(users["restricted_user"].id) == []


@pytest.mark.parametrize(
    ("restricted", "hidden"),
    [
        (["rating:private"], {"private_art"}),
        (["character:*"], {"hero_art"}),
        (["general:draft"], {"draft_art", "draft_photo"}),
        (["category:artwork", "general:photo"], {"private_art", "hero_art", "draft_art", "draft_photo"}),
    ],
)
def test_hides_media_with_any_restricted_tag(
    access: AccessService, users: dict[str, UserInfo], library: Database, restricted: list[str], hidden: set[str]
) -> None:
    assert visible(library, restrictions(access, users["restricted_user"], restricted)) == set(LIBRARY) - hidden


def test_unrestricted_user_sees_everything(
    access: AccessService, users: dict[str, UserInfo], library: Database
) -> None:
    assert visible(library, access.restrictions_for(users["restricted_user"])) == set(LIBRARY)


def test_refuses_restricted_tags_as_invalid(access: AccessService, users: dict[str, UserInfo]) -> None:
    user_restrictions = restrictions(access, users["restricted_user"], ["rating:private", "general:draft"])

    with pytest.raises(Problem) as raised:
        user_restrictions.check_tags_allowed(tags("category:photo", "general:draft", "rating:private"))

    assert (raised.value.status, raised.value.code, raised.value.title) == (422, "invalid_tag", "Invalid tag")
    assert raised.value.extra == {"tag": "general:draft"}


def test_allows_other_tags(access: AccessService, users: dict[str, UserInfo]) -> None:
    user_restrictions = restrictions(access, users["restricted_user"], ["rating:private", "general:draft"])

    user_restrictions.check_tags_allowed(tags("category:artwork", "general:photo"))


@pytest.mark.parametrize(
    ("tag", "hidden"),
    [
        ("rating:private", True),
        ("rating:public", False),
        ("character:hero", True),  # character:* hides every character
    ],
)
def test_hides_restricted_tags_from_autocomplete(
    access: AccessService, users: dict[str, UserInfo], tag: str, hidden: bool
) -> None:
    user_restrictions = restrictions(access, users["restricted_user"], ["rating:private", "character:*"])

    assert user_restrictions.is_tag_hidden(tags(tag)[0]) is hidden
