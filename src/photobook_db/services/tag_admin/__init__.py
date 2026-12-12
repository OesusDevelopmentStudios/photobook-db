# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Restrictions and hidden filters follow tag changes: they name the new tag after a rename, and lose a deleted one."""

from collections.abc import Callable

from photobook_db.services.access import AccessService, Restrictions
from photobook_db.services.media import MediaService
from photobook_db.services.jobs import JobInfo, Relayout
from photobook_db.services.preferences import PreferencesService
from photobook_db.services.search import renamed_in_term, without_namespace_in_term, without_tag_in_term
from photobook_db.services.storage import StorageService
from photobook_db.services.tags import ALBUM_NAMESPACE, TagName, TagsService, normalized_tag_name
from photobook_db.utils.problems import Problem


class TagAdmin:
    def __init__(
        self,
        tags: TagsService,
        media: MediaService,
        access: AccessService,
        preferences: PreferencesService,
        storage: StorageService,
        relayout: Relayout,
    ) -> None:
        self._tags = tags
        self._media = media
        self._access = access
        self._preferences = preferences
        self._storage = storage
        self._relayout = relayout

    def rename_tag(self, old_tag: TagName, new_tag_text: str, user_id: int | None) -> tuple[TagName, JobInfo | None]:
        """An existing new tag is merged. Returns the job that moves the affected files, if any. Raises 404 not_found,
        422 invalid_tag, or 422 namespace_read_only for the server's own tags (meta), either one."""
        self._check_admin_may_change(old_tag.namespace)
        self._check_admin_may_change(self._tags.parse_tag(new_tag_text).namespace)
        [new_tag] = self._tags.resolve_tags([new_tag_text], new_values_allowed=True)  # renaming a rating renames it
        self._check_exists(old_tag)
        if new_tag == old_tag:
            return new_tag, None

        namespace_names = self._tags.namespace_names()
        namesakes = self._tags.has_namesakes(old_tag)
        self._rewrite_terms(lambda term: renamed_in_term(term, old_tag, new_tag, namespace_names, namesakes))
        changed_ids = self._media.replace_tag(old_tag, new_tag)
        return new_tag, self._relayout_if_needed(changed_ids, {old_tag.namespace, new_tag.namespace}, user_id)

    def rename_album(self, name: str, new_name: str, user_id: int, restrictions: Restrictions) -> TagName:
        """A user's rename, as rename_tag() does it: the album keeps its order, and the media the user cannot see go
        with it. Any user who sees one of its media may. Never a merge: raises 409 album_exists for a name a tag has
        already; 422 invalid_tag for a name restricted for the user, as for a malformed one; also 404 not_found."""
        if not self._media.album_is_visible(name, restrictions):
            raise Problem(404, "not_found", "Album not found")

        old_tag = TagName(ALBUM_NAMESPACE, normalized_tag_name(name))
        [new_tag] = self._tags.resolve_tags([f"{ALBUM_NAMESPACE}:{new_name}"])  # always an album: the first ":" counts
        if restrictions.is_tag_hidden(new_tag):  # before album_exists, which would tell that such an album exists
            raise Problem(422, "invalid_tag", "Invalid name", "This name cannot be used.", tag=new_name)

        if new_tag == old_tag:
            return new_tag

        if self._tags.tag_exists(new_tag):
            raise Problem(
                409, "album_exists", "Album exists", f"An album is called {new_tag.name} already; choose another name."
            )

        renamed, _job = self.rename_tag(old_tag, str(new_tag), user_id)
        return renamed

    def create_tag(self, tag_text: str) -> TagName:
        """A tag no media item has yet, so that it is suggested. Raises 409 already_exists, 422 invalid_tag or
        422 namespace_read_only."""
        self._check_admin_may_change(self._tags.parse_tag(tag_text).namespace)
        [tag] = self._tags.resolve_tags([tag_text], new_values_allowed=True)
        self._tags.create_tag(tag)
        return tag

    def delete_tag(self, tag: TagName, user_id: int | None) -> JobInfo | None:
        """Returns the job that moves the affected files, if any. Raises 404 not_found or 422 namespace_read_only."""
        self._check_admin_may_change(tag.namespace)
        self._check_exists(tag)
        namespace_names = self._tags.namespace_names()
        namesakes = self._tags.has_namesakes(tag)
        self._rewrite_terms(lambda term: without_tag_in_term(term, tag, namespace_names, namesakes))
        changed_ids = self._media.replace_tag(tag, None)
        return self._relayout_if_needed(changed_ids, {tag.namespace}, user_id)

    def delete_namespace(self, name: str) -> None:
        """Raises 404 not_found, or 409 namespace_in_use for a built-in namespace or one the path template uses (so no
        file moves)."""
        self._tags.check_namespace_removable(name)
        namespace_names = self._tags.namespace_names()
        self._rewrite_terms(lambda term: without_namespace_in_term(term, name, namespace_names))
        self._media.delete_namespace_tags(name)
        self._tags.delete_namespace(name)

    def _check_admin_may_change(self, namespace: str) -> None:
        if namespace in self._tags.read_only_namespace_names():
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
        self._preferences.rewrite_hidden_filters(rewrite)

    def _relayout_if_needed(self, changed_ids: list[int], namespaces: set[str], user_id: int | None) -> JobInfo | None:
        if not changed_ids or not namespaces & self._storage.path_template_namespaces():
            return None

        return self._relayout.start(user_id, changed_ids)


__all__ = ["TagAdmin"]
