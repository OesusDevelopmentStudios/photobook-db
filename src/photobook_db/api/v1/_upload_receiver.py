# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Streamed: FastAPI's form handling would first write the whole upload to a temporary file, unlimited in size."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from fastapi import Request
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header

from photobook_db.services.importer import UploadProgress, file_too_large
from photobook_db.utils.problems import Problem

FILE_PART = "file"
METADATA_PART = "metadata"
METADATA_MAX_BYTES = 64 * 1024
_MULTIPART_OVERHEAD_BYTES = 64 * 1024  # boundaries and part headers on top of the file and the metadata


@dataclass
class _UploadState:
    target: Path
    max_file_bytes: int
    progress: UploadProgress
    too_large_announced: bool = False
    header_field: bytearray = field(default_factory=bytearray)
    header_value: bytearray = field(default_factory=bytearray)
    content_disposition: bytes = b""
    current_part: str | None = None
    file: BinaryIO | None = None
    seen_parts: set[str] = field(default_factory=set)
    metadata: bytearray = field(default_factory=bytearray)
    ended: bool = False


async def receive_upload(request: Request, target: Path, max_file_bytes: int, progress: UploadProgress) -> bytes:
    """On any error `target` is deleted; raises 413 file_too_large or 422 validation_error. An upload too large by
    its announced size is refused once its file part begins, so that its name is known, without reading the file."""
    boundary = _boundary(request)
    state = _UploadState(target, max_file_bytes, progress, _announced_too_large(request, max_file_bytes))
    parser = MultipartParser(boundary, _callbacks(state))
    received = 0
    try:
        async for chunk in request.stream():
            parser.write(chunk)
            received += len(chunk)
            if state.too_large_announced and received > METADATA_MAX_BYTES + _MULTIPART_OVERHEAD_BYTES:
                raise file_too_large(max_file_bytes)  # no file part after the metadata, where clients put it

        parser.finalize()
        _check_complete(state)
    except BaseException as error:
        _close_file(state)
        target.unlink(missing_ok=True)
        if isinstance(error, MultipartParseError):
            raise _invalid("body", "Not a valid multipart/form-data body.") from error

        raise

    _close_file(state)
    return bytes(state.metadata)


def _boundary(request: Request) -> bytes:
    content_type, options = parse_options_header(request.headers.get("content-type"))
    if content_type != b"multipart/form-data" or b"boundary" not in options:
        raise _invalid("body", "Send multipart/form-data with the parts 'file' and 'metadata'.")

    return options[b"boundary"]


def _announced_too_large(request: Request, max_file_bytes: int) -> bool:
    content_length = request.headers.get("content-length", "")
    largest_acceptable = max_file_bytes + METADATA_MAX_BYTES + _MULTIPART_OVERHEAD_BYTES
    return content_length.isdigit() and int(content_length) > largest_acceptable


def _callbacks(state: _UploadState) -> dict[str, object]:
    def on_part_begin() -> None:
        state.content_disposition = b""

    def on_header_field(data: bytes, start: int, end: int) -> None:
        state.header_field += data[start:end]

    def on_header_value(data: bytes, start: int, end: int) -> None:
        state.header_value += data[start:end]

    def on_header_end() -> None:
        if bytes(state.header_field).lower() == b"content-disposition":
            state.content_disposition = bytes(state.header_value)

        state.header_field.clear()
        state.header_value.clear()

    def on_headers_finished() -> None:
        _disposition, options = parse_options_header(state.content_disposition)
        part_name = options.get(b"name", b"").decode("utf-8", errors="replace")
        if part_name in state.seen_parts:
            raise _invalid(part_name, "This part was sent twice.")

        state.seen_parts.add(part_name)
        state.current_part = part_name
        if part_name == FILE_PART:
            state.progress.file_name = options.get(b"filename", b"").decode("utf-8", errors="replace")
            if state.too_large_announced:
                raise file_too_large(state.max_file_bytes)

            state.file = state.target.open("wb")

    def on_part_data(data: bytes, start: int, end: int) -> None:
        if state.current_part == FILE_PART and state.file is not None:
            state.progress.received_bytes += end - start
            if state.progress.received_bytes > state.max_file_bytes:
                raise file_too_large(state.max_file_bytes)

            state.file.write(data[start:end])
        elif state.current_part == METADATA_PART:
            state.metadata += data[start:end]
            if len(state.metadata) > METADATA_MAX_BYTES:
                raise _invalid(METADATA_PART, f"At most {METADATA_MAX_BYTES} bytes.")

    def on_part_end() -> None:
        if state.current_part == FILE_PART:
            _close_file(state)

        state.current_part = None

    def on_end() -> None:
        state.ended = True

    return {
        "on_part_begin": on_part_begin,
        "on_header_field": on_header_field,
        "on_header_value": on_header_value,
        "on_header_end": on_header_end,
        "on_headers_finished": on_headers_finished,
        "on_part_data": on_part_data,
        "on_part_end": on_part_end,
        "on_end": on_end,
    }


def _check_complete(state: _UploadState) -> None:
    for part_name in (FILE_PART, METADATA_PART):
        if part_name not in state.seen_parts:
            raise _invalid(part_name, "This part is missing.")

    if not state.ended:  # a file cut off is no file
        raise _invalid("body", "The body ends before its closing boundary.")


def _close_file(state: _UploadState) -> None:
    if state.file is not None:
        state.file.close()
        state.file = None


def _invalid(field_name: str, message: str) -> Problem:
    return Problem(
        422,
        "validation_error",
        "Invalid request",
        "The request body or parameters are invalid.",
        errors=[{"field": field_name, "message": message}],
    )
