# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import io
import json
import os
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from PIL import Image

from photobook_db.services.previews._layout import StoryboardLayout, storyboard_layout
from photobook_db.services.previews._pictures import upright_image_fitting, webp, write_atomically
from photobook_db.services.video_probe import VideoProbe
from photobook_db.utils.problems import Problem

THUMBNAIL_SIZES = (256, 1024)  # longest side in pixels
THUMBNAIL_QUALITY = 80
POSTER_LATEST_MS = 10_000
# Each frame is a seek of its own, so a few at once are much faster on a server with a few cores.
FRAME_WORKERS = min(4, os.cpu_count() or 1)
# A video FFmpeg reads only very slowly must not keep a request for long: frames not started by then are left out.
DEADLINE_SECONDS = 120.0
STORYBOARD_QUALITY = 75


class PreviewsService:
    def __init__(self, previews_dir: Path, video_probe: VideoProbe) -> None:
        self._previews_dir = previews_dir
        self._video_probe = video_probe
        self._storyboard_locks = _LocksByKey()

    def thumbnail_path(self, sha256: str, size: int, revision: int = 0) -> Path:
        """<size>/<first two hex digits>/<sha256>[-<revision>].webp: no folder gets too many files."""
        if size not in THUMBNAIL_SIZES:
            raise ValueError(f"Thumbnail sizes are {THUMBNAIL_SIZES}, not {size}")

        name = sha256 if revision == 0 else f"{sha256}-{revision}"
        return self._previews_dir / str(size) / sha256[:2] / f"{name}.webp"

    def create_thumbnails(
        self, path: Path, sha256: str, revision: int = 0, video_duration_ms: int | None = None
    ) -> None:
        """video_duration_ms: None for an image. Raises 415 unsupported_media_type for damaged data."""
        largest = max(THUMBNAIL_SIZES)
        if video_duration_ms is None:
            picture = upright_image_fitting(path, largest)
        else:
            picture = upright_image_fitting(io.BytesIO(self._poster_frame(path, video_duration_ms)), largest)

        for size in sorted(THUMBNAIL_SIZES, reverse=True):
            picture.thumbnail((size, size))  # each smaller size from the previous one, not the original
            write_atomically(self.thumbnail_path(sha256, size, revision), webp(picture, THUMBNAIL_QUALITY))

    def thumbnail_file(
        self, source: Path, sha256: str, size: int, revision: int = 0, video_duration_ms: int | None = None
    ) -> Path:
        """Made again from the source if missing, e.g. after the thumbnail folder was cleared. Raises as
        create_thumbnails()."""
        path = self.thumbnail_path(sha256, size, revision)
        if not path.exists():
            self.create_thumbnails(source, sha256, revision, video_duration_ms)

        return path

    def delete_thumbnails(self, sha256: str, revision: int = 0) -> None:
        for size in THUMBNAIL_SIZES:
            self.thumbnail_path(sha256, size, revision).unlink(missing_ok=True)

    def delete_previews(self, sha256: str, revision: int = 0) -> None:
        """Everything made for a media item: its thumbnails, and a video's storyboard."""
        self.delete_thumbnails(sha256, revision)
        self.sprite_path(sha256).unlink(missing_ok=True)
        self._layout_path(sha256).unlink(missing_ok=True)

    def storyboard(self, video_path: Path, sha256: str, duration_ms: int, width: int, height: int) -> StoryboardLayout:
        """Two calls for the same video make it once. Raises 503 storyboard_unavailable."""
        stored = self._stored_layout(sha256)
        if stored is not None:
            return stored

        with self._storyboard_locks.holding(sha256):
            stored = self._stored_layout(sha256)  # made while this call waited
            if stored is not None:
                return stored

            if not self._video_probe.available():
                raise storyboard_unavailable("The server has no FFmpeg to read videos with.")

            layout = storyboard_layout(duration_ms, width, height)
            sprite = self._sprite(video_path, layout)
            write_atomically(self.sprite_path(sha256), webp(sprite, STORYBOARD_QUALITY))
            # Written last: a layout on disk means its sprite is complete.
            write_atomically(self._layout_path(sha256), json.dumps(layout.to_json()).encode())
            return layout

    def sprite_path(self, sha256: str) -> Path:
        """storyboard/<first two hex digits>/<sha256>.webp; it exists once storyboard() has returned."""
        return self._previews_dir / "storyboard" / sha256[:2] / f"{sha256}.webp"

    def _layout_path(self, sha256: str) -> Path:
        return self.sprite_path(sha256).with_suffix(".json")

    def _stored_layout(self, sha256: str) -> StoryboardLayout | None:
        try:
            layout = StoryboardLayout.from_json(json.loads(self._layout_path(sha256).read_text()))
        except (OSError, ValueError, KeyError, TypeError):
            return None  # not made yet, or damaged: made again

        return layout if self.sprite_path(sha256).exists() else None

    def _poster_frame(self, path: Path, duration_ms: int) -> bytes:
        """At a tenth of the video, at most 10 s in, past a black start or a fade; else its first picture."""
        largest = max(THUMBNAIL_SIZES)
        frame = self._video_probe.frame(path, min(duration_ms // 10, POSTER_LATEST_MS), largest)
        frame = frame if frame is not None else self._video_probe.frame(path, 0, largest)
        if frame is None:
            raise Problem(
                415,
                "unsupported_media_type",
                "The video cannot be decoded",
                "FFmpeg reads the file but cannot decode its pictures.",
            )

        return frame

    def _sprite(self, video_path: Path, layout: StoryboardLayout) -> Image.Image:
        deadline = time.monotonic() + DEADLINE_SECONDS
        size = (layout.frame_width, layout.frame_height)

        def frame_at(at_ms: int) -> Image.Image | None:
            if time.monotonic() > deadline:
                return None

            return _decoded(self._video_probe.frame(video_path, at_ms, max(size)), size)

        with ThreadPoolExecutor(FRAME_WORKERS) as pool:
            frames = _gaps_filled(list(pool.map(frame_at, layout.frame_times_ms())))

        sprite = Image.new("RGB", layout.sprite_size())
        for index, frame in enumerate(frames):
            sprite.paste(frame, layout.frame_box(index))

        return sprite


def storyboard_unavailable(detail: str) -> Problem:
    return Problem(503, "storyboard_unavailable", "No storyboard", detail)


def _decoded(png: bytes | None, size: tuple[int, int]) -> Image.Image | None:
    if png is None:
        return None

    try:
        with Image.open(io.BytesIO(png)) as frame:
            return frame.convert("RGB").resize(size) if frame.size != size else frame.convert("RGB")
    except (OSError, ValueError):
        return None


def _gaps_filled(frames: list[Image.Image | None]) -> list[Image.Image]:
    """A missing frame shows the nearest one that was made. Raises 503 if there is none."""
    made = {index: frame for index, frame in enumerate(frames) if frame is not None}
    if not made:
        raise storyboard_unavailable("FFmpeg cannot decode the video's pictures.")

    # On a tie the earlier frame: it is what was on screen just before.
    return [made[min(made, key=lambda found: abs(found - index))] for index in range(len(frames))]


class _LocksByKey:
    """A lock per key, kept only while someone holds or waits for it."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, tuple[threading.Lock, int]] = {}

    @contextmanager
    def holding(self, key: str) -> Iterator[None]:
        with self._guard:
            lock, users = self._locks.get(key, (threading.Lock(), 0))
            self._locks[key] = (lock, users + 1)

        try:
            with lock:
                yield
        finally:
            with self._guard:
                lock, users = self._locks[key]
                if users == 1:
                    del self._locks[key]
                else:
                    self._locks[key] = (lock, users - 1)
