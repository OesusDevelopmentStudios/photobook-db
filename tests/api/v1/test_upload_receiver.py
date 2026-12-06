# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import cast

import pytest
from fastapi import Request

from photobook_db.api.v1._upload_receiver import receive_upload
from photobook_db.services.importer import UploadProgress
from photobook_db.utils.time import utc_now

from ...helpers import raised_problem

BOUNDARY = "boundary-of-the-test"
CHUNK_BYTES = 16 * 1024
METADATA = b'{"original_filename": "beach.jpg"}'


def part(headers: str, content: bytes) -> bytes:
    return f"--{BOUNDARY}\r\nContent-Disposition: form-data; {headers}\r\n\r\n".encode() + content + b"\r\n"


def body(*parts: bytes) -> bytes:
    return b"".join(parts) + f"--{BOUNDARY}--\r\n".encode()


class StreamedRequest:
    """As much of a request as the receiver reads: its headers, and its body in chunks, counted as they are read."""

    def __init__(self, content: bytes) -> None:
        self.headers = {
            "content-type": f"multipart/form-data; boundary={BOUNDARY}",
            "content-length": str(len(content)),
        }
        self.chunks = [content[start:start + CHUNK_BYTES] for start in range(0, len(content), CHUNK_BYTES)]
        self.chunks_read = 0

    async def stream(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            self.chunks_read += 1
            yield chunk


def receive(request: StreamedRequest, target: Path, max_file_bytes: int, progress: UploadProgress) -> bytes:
    return asyncio.run(receive_upload(cast(Request, request), target, max_file_bytes, progress))


def test_learns_the_file_name(tmp_path: Path) -> None:
    file_part = part('name="file"; filename="beach.jpg"', b"xyz")
    request = StreamedRequest(body(part('name="metadata"', METADATA), file_part))
    progress = UploadProgress(user_id=1, started_at=utc_now())

    metadata = receive(request, tmp_path / "incoming", 1000, progress)

    assert (metadata, progress.file_name, progress.received_bytes) == (METADATA, "beach.jpg", 3)
    assert (tmp_path / "incoming").read_bytes() == b"xyz"


def test_too_large_by_its_announced_size_is_refused_as_the_file_begins(tmp_path: Path) -> None:
    file_part = part('name="file"; filename="dunes.jpg"', b"x" * (1024 * 1024))
    request = StreamedRequest(body(part('name="metadata"', METADATA), file_part))
    progress = UploadProgress(user_id=1, started_at=utc_now())

    problem = raised_problem(lambda: receive(request, tmp_path / "incoming", 1000, progress))

    assert (problem.code, problem.extra["limit_bytes"]) == ("file_too_large", 1000)
    assert progress.file_name == "dunes.jpg"
    assert request.chunks_read == 1  # the file's own bytes are not read
    assert not (tmp_path / "incoming").exists()


def test_too_large_without_a_file_part_after_the_metadata_is_refused_soon(tmp_path: Path) -> None:
    request = StreamedRequest(body(
        part('name="metadata"', METADATA),
        part('name="other"', b"x" * (1024 * 1024)),
        part('name="file"; filename="dunes.jpg"', b"x"),
    ))
    progress = UploadProgress(user_id=1, started_at=utc_now())

    problem = raised_problem(lambda: receive(request, tmp_path / "incoming", 1000, progress))

    assert problem.code == "file_too_large"
    assert progress.file_name == ""
    assert request.chunks_read <= 9  # 128 KiB: the metadata's limit and the multipart overhead


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b"not multipart at all", id="not_multipart"),
        pytest.param(
            part('name="metadata"', METADATA) + f"--{BOUNDARY}\r\nContent-Disposition: form-data; ".encode()
            + b'name="file"; filename="beach.jpg"\r\n\r\nhalf a fi',
            id="cut_off",
        ),
    ],
)
def test_a_broken_body_is_refused(tmp_path: Path, content: bytes) -> None:
    progress = UploadProgress(user_id=1, started_at=utc_now())

    problem = raised_problem(lambda: receive(StreamedRequest(content), tmp_path / "incoming", 1000, progress))

    assert (problem.status, problem.code, problem.extra["errors"][0]["field"]) == (422, "validation_error", "body")
    assert not (tmp_path / "incoming").exists()
