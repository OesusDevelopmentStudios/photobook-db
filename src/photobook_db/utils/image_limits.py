# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Decoding needs memory in proportion to the pixel count. JPEGs decode at a fraction of their size for thumbnails,
so they may be larger; Pillow's own limit is raised to theirs and the importer checks each format's limit."""

from PIL import Image

JPEG_MAX_PIXELS = 1_000_000_000
OTHER_MAX_PIXELS = 178_956_970  # Pillow's default limit
_JPEG_FORMATS = {"JPEG", "MPO"}

# Pillow refuses images over twice this value and warns above it.
Image.MAX_IMAGE_PIXELS = JPEG_MAX_PIXELS


def max_pixels(pillow_format: str) -> int:
    return JPEG_MAX_PIXELS if pillow_format in _JPEG_FORMATS else OTHER_MAX_PIXELS
