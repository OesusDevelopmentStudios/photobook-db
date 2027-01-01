# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import hashlib
import io
import os
import struct
import threading
import zlib
from pathlib import PurePosixPath

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from PIL import ExifTags, Image, PngImagePlugin
from sqlalchemy import update
from sqlalchemy.exc import OperationalError

from photobook_db.config import Config
from photobook_db.db.models import MediaItem as MediaModel
from photobook_db.services.access import Restrictions
from photobook_db.utils.exif_orientation import read_orientation
from photobook_db.utils.png_chunks import png_file

from ...helpers import change_tags, jpeg_bytes, upload, user_tags


def noise_jpeg_bytes(size: tuple[int, int]) -> bytes:
    """Random pixels compress badly, so the file is large for its size in pixels."""
    buffer = io.BytesIO()
    Image.effect_noise(size, 100).convert("RGB").save(buffer, format="JPEG")
    return buffer.getvalue()


def incoming_files(config: Config) -> list[str]:
    incoming_dir = config.library_dir / ".incoming"
    return os.listdir(incoming_dir) if incoming_dir.exists() else []


@pytest.fixture
def uploaded(client: TestClient, user_headers: dict[str, str]) -> dict:
    content = jpeg_bytes()
    metadata = {"original_filename": "beach.jpg", "category": "photo", "tags": ["summer"]}
    response = upload(client, user_headers, content, metadata)
    assert response.status_code == 201
    return response.json() | {"content": content}


def test_upload_returns_the_item(client: TestClient, user_headers: dict[str, str]) -> None:
    content = jpeg_bytes()
    metadata = {
        "original_filename": "beach.jpg",
        "file_mtime": "2018-07-14T16:02:11",
        "client_sha256": hashlib.sha256(content).hexdigest(),
        "authors": ["Sample Artist"],
        "category": "photo",
        "tags": ["summer"],
    }

    response = upload(client, user_headers, content, metadata)

    assert response.status_code == 201
    image = response.json()
    assert response.headers["location"] == f"/api/v1/items/{image['id']}"
    assert image["sha256"] == hashlib.sha256(content).hexdigest()
    assert (image["mime_type"], image["width"], image["height"]) == ("image/jpeg", 40, 30)
    assert (image["taken_at"], image["taken_at_source"]) == ("2018-07-14T16:02:11", "file_mtime")
    assert user_tags(image["tags"]) == ["general:summer"]
    media = client.get(f"/api/v1/media/{image['media_id']}", headers=user_headers).json()
    assert (media["authors"], media["category"], media["shown"]) == (["sample_artist"], "photo", image)
    assert image["imported_at"].endswith("Z")
    assert image["links"] == {
        "self": f"/api/v1/items/{image['id']}",
        "file": f"/api/v1/items/{image['id']}/file",
        "thumbnail": f"/api/v1/items/{image['id']}/thumbnail",
    }


def test_an_item_names_its_camera_and_software(client: TestClient, user_headers: dict[str, str]) -> None:
    exif = Image.Exif()
    exif[ExifTags.Base.Make], exif[ExifTags.Base.Model] = "Canon", "Canon EOS 6D"
    exif[ExifTags.Base.Software] = "Sample Editor 6.7"
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30)).save(buffer, format="JPEG", exif=exif)

    photo = upload(client, user_headers, buffer.getvalue()).json()
    drawing = upload(client, user_headers, jpeg_bytes()).json()

    fields = ("camera_make", "camera_model", "software")
    assert [photo[field] for field in fields] == ["Canon", "Canon EOS 6D", "Sample Editor 6.7"]
    assert client.get(f"/api/v1/items/{photo['id']}", headers=user_headers).json() == photo
    assert [drawing[field] for field in fields] == [None, None, None]


def test_upload_gets_its_meta_tags_from_the_server(client: TestClient, user_headers: dict[str, str]) -> None:
    metadata = {"original_filename": "beach.jpg", "file_mtime": "2015-07-14T12:00:00Z"}

    response = upload(client, user_headers, jpeg_bytes(size=(1600, 1200)), metadata)

    assert [tag for tag in response.json()["tags"] if tag.startswith("meta:")] == [
        "meta:2015", "meta:hi_res", "meta:jpeg", "meta:still_image"
    ]


def test_upload_with_a_meta_tag_is_refused(client: TestClient, user_headers: dict[str, str], config: Config) -> None:
    metadata = {"original_filename": "beach.jpg", "tags": ["meta:video"]}

    response = upload(client, user_headers, jpeg_bytes(), metadata)

    assert (response.status_code, response.json()["code"], response.json()["tags"]) == (
        422, "tag_read_only", ["meta:video"]
    )
    assert incoming_files(config) == []


def test_duplicate_upload_names_the_existing_item(
    client: TestClient, user_headers: dict[str, str], uploaded: dict
) -> None:
    response = upload(client, user_headers, uploaded["content"])

    assert response.status_code == 409
    assert response.json()["existing_item_id"] == uploaded["id"]


@pytest.mark.parametrize(
    ("content", "metadata", "status", "code"),
    [
        (b"not an image", {"original_filename": "a.jpg"}, 415, "unsupported_media_type"),
        (None, {"original_filename": "a.jpg", "client_sha256": "0" * 64}, 422, "checksum_mismatch"),
        (None, {"original_filename": "a.jpg", "tags": ["a|b"]}, 422, "invalid_tag"),
    ],
)
def test_refused_uploads_leave_nothing_behind(
    client: TestClient,
    user_headers: dict[str, str],
    config: Config,
    content: bytes | None,
    metadata: dict,
    status: int,
    code: str,
) -> None:
    response = upload(client, user_headers, content or jpeg_bytes(), metadata)

    assert (response.status_code, response.json()["code"]) == (status, code)
    assert incoming_files(config) == []


@pytest.mark.parametrize(
    ("metadata", "field"),
    [
        ("{not json", "metadata"),
        ({"tags": ["summer"]}, "metadata.original_filename"),
        ({"original_filename": "a.jpg", "client_sha256": "short"}, "metadata.client_sha256"),
    ],
)
def test_invalid_metadata_names_the_field(
    client: TestClient, user_headers: dict[str, str], config: Config, metadata: dict | str, field: str
) -> None:
    response = upload(client, user_headers, jpeg_bytes(), metadata)

    assert response.status_code == 422
    assert response.json()["errors"][0]["field"].startswith(field)
    assert incoming_files(config) == []


def test_missing_part_is_named(client: TestClient, user_headers: dict[str, str]) -> None:
    response = client.post(
        "/api/v1/media",
        headers=user_headers,
        data={"metadata": '{"original_filename": "a.jpg"}'},
        files={"other": ("x", b"x")},
    )

    assert response.status_code == 422
    assert response.json()["errors"][0] == {"field": "file", "message": "This part is missing."}


def test_body_must_be_multipart(client: TestClient, user_headers: dict[str, str]) -> None:
    response = client.post("/api/v1/media", headers=user_headers, json={"original_filename": "a.jpg"})

    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "body"


@pytest.mark.parametrize(
    "image_size", [(300, 200), (1000, 800)], ids=["found while receiving", "refused by its announced size"]
)
def test_too_large_upload_is_refused(
    client: TestClient, user_headers: dict[str, str], config: Config, image_size: tuple[int, int]
) -> None:
    """How much is read of an upload refused by its announced size: test_upload_receiver.py."""
    client.app.state.settings.set("max_image_upload_bytes", 1000)
    client.app.state.settings.set("max_video_upload_bytes", 1000)

    response = upload(client, user_headers, noise_jpeg_bytes(image_size))

    assert response.status_code == 413
    assert (response.json()["code"], response.json()["limit_bytes"]) == ("file_too_large", 1000)
    assert incoming_files(config) == []


def test_get_item_returns_the_same_object(client: TestClient, user_headers: dict[str, str], uploaded: dict) -> None:
    response = client.get(f"/api/v1/items/{uploaded['id']}", headers=user_headers)

    assert response.status_code == 200
    assert response.json() == {key: value for key, value in uploaded.items() if key != "content"}


@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("GET", ""),
        ("GET", "/file"),
        ("GET", "/thumbnail"),
        ("GET", "/tag-counts"),
        ("GET", "/storyboard"),
        ("GET", "/storyboard/sprite"),
        ("POST", "/stream"),
        ("GET", "/rotation"),
        ("POST", "/rotation"),
    ],
)
def test_an_unknown_item_is_not_found(
    client: TestClient, user_headers: dict[str, str], method: str, suffix: str
) -> None:
    body = {"degrees": 90} if (method, suffix) == ("POST", "/rotation") else None
    assert client.request(method, f"/api/v1/items/999{suffix}", json=body, headers=user_headers).status_code == 404


@pytest.mark.parametrize(
    "method, path, body, field",
    [
        ("GET", f"/media/{2**63}", None, "path.media_id"),
        ("GET", f"/items/{2**63}", None, "path.item_id"),
        ("GET", f"/media?sort=random&seed={2**63}", None, "query.seed"),
        ("POST", "/items/bulk-tags", {"item_ids": [2**63], "add_tags": ["beach"]}, "body.item_ids.0"),
        ("POST", "/media/bulk-delete", {"media_ids": [-(2**63) - 1]}, "body.media_ids.0"),
    ],
    ids=["a media's id in the path", "an item's id in the path", "the seed", "a bulk change", "a bulk deletion"],
)
def test_a_number_the_database_cannot_hold_is_refused(
    client: TestClient, user_headers: dict[str, str], method: str, path: str, body: dict | None, field: str
) -> None:
    response = client.request(method, f"/api/v1{path}", json=body, headers=user_headers)

    assert (response.status_code, response.json()["errors"][0]["field"]) == (422, field)


def test_the_largest_number_the_database_holds_is_only_unknown(
    client: TestClient, user_headers: dict[str, str]
) -> None:
    for kind in ("media", "items"):
        assert client.get(f"/api/v1/{kind}/{2**63 - 1}", headers=user_headers).status_code == 404


def test_file_is_the_original(client: TestClient, user_headers: dict[str, str], uploaded: dict) -> None:
    response = client.get(f"/api/v1/items/{uploaded['id']}/file", headers=user_headers)

    assert response.status_code == 200
    assert response.content == uploaded["content"]
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["etag"] == f'"{uploaded["sha256"]}-0"'  # revision 0: as uploaded
    assert response.headers["content-disposition"] == 'inline; filename="beach.jpg"'


@pytest.mark.parametrize(("suffix", "etag_end"), [("/file", "-0"), ("/thumbnail", "-0-256")])
def test_unchanged_since_last_time_is_304(
    client: TestClient, user_headers: dict[str, str], uploaded: dict, suffix: str, etag_end: str
) -> None:
    etag = f'"{uploaded["sha256"]}{etag_end}"'

    response = client.get(f"/api/v1/items/{uploaded['id']}{suffix}", headers=user_headers | {"If-None-Match": etag})

    assert response.status_code == 304
    assert response.content == b""


def test_file_supports_ranges(client: TestClient, user_headers: dict[str, str], uploaded: dict) -> None:
    response = client.get(f"/api/v1/items/{uploaded['id']}/file", headers=user_headers | {"Range": "bytes=0-9"})

    assert response.status_code == 206
    assert response.content == uploaded["content"][:10]


@pytest.mark.parametrize("size", [256, 1024])
def test_thumbnail_is_cacheable_webp(
    client: TestClient, user_headers: dict[str, str], uploaded: dict, size: int
) -> None:
    response = client.get(f"/api/v1/items/{uploaded['id']}/thumbnail", params={"size": size}, headers=user_headers)

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/webp"
    assert response.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert response.headers["etag"] == f'"{uploaded["sha256"]}-0-{size}"'
    assert Image.open(io.BytesIO(response.content)).format == "WEBP"


def test_thumbnail_size_must_be_256_or_1024(client: TestClient, user_headers: dict[str, str], uploaded: dict) -> None:
    response = client.get(f"/api/v1/items/{uploaded['id']}/thumbnail", params={"size": 512}, headers=user_headers)

    assert response.status_code == 422


def test_missing_thumbnail_is_made_again(client: TestClient, user_headers: dict[str, str], uploaded: dict) -> None:
    client.app.state.previews.delete_thumbnails(uploaded["sha256"])

    response = client.get(f"/api/v1/items/{uploaded['id']}/thumbnail", headers=user_headers)

    assert response.status_code == 200
    assert client.app.state.previews.thumbnail_path(uploaded["sha256"], 256).exists()


# A new revision: the file changed, e.g. by a saved rotation.
def test_a_new_revision_has_new_etags_and_thumbnails(
    client: TestClient, user_headers: dict[str, str], uploaded: dict
) -> None:
    assert uploaded["revision"] == 0
    with client.app.state.database.session() as session:
        session.execute(update(MediaModel).where(MediaModel.id == uploaded["id"]).values(revision=1))
        session.commit()

    image = client.get(f"/api/v1/items/{uploaded['id']}", headers=user_headers).json()
    file = client.get(image["links"]["file"], headers=user_headers)
    thumbnail = client.get(image["links"]["thumbnail"], headers=user_headers)

    assert image["revision"] == 1
    assert image["links"]["file"] == f"/api/v1/items/{uploaded['id']}/file?rev=1"
    assert image["links"]["thumbnail"] == f"/api/v1/items/{uploaded['id']}/thumbnail?rev=1"
    assert file.headers["etag"] == f'"{uploaded["sha256"]}-1"'
    assert thumbnail.headers["etag"] == f'"{uploaded["sha256"]}-1-256"'
    assert client.app.state.previews.thumbnail_path(uploaded["sha256"], 256, revision=1).exists()


def rotate(client: TestClient, headers: dict[str, str], media_id: int, degrees: int) -> Response:
    return client.post(f"/api/v1/items/{media_id}/rotation", json={"degrees": degrees}, headers=headers)


def image_file(client: TestClient, headers: dict[str, str], media_id: int) -> bytes:
    return client.get(f"/api/v1/items/{media_id}/file", headers=headers).content


def jpeg_image_data(content: bytes) -> bytes:
    """Everything from the start of the scan: the compressed pixels"""
    return content[content.index(b"\xff\xda"):]


def test_turns_a_jpeg_in_its_exif_orientation(client: TestClient, user_headers: dict[str, str], uploaded: dict) -> None:
    response = rotate(client, user_headers, uploaded["id"], 90)

    assert response.status_code == 200
    image = response.json()
    assert (image["width"], image["height"]) == (30, 40)
    assert image["revision"] == 1
    assert image["sha256"] == uploaded["sha256"]  # still a duplicate of the uploaded file
    assert image["storage_path"] == uploaded["storage_path"]
    content = image_file(client, user_headers, uploaded["id"])
    assert read_orientation(content) == 6
    assert jpeg_image_data(content) == jpeg_image_data(uploaded["content"])
    assert image["file_size"] == len(content)


def test_makes_new_thumbnails_after_a_turn(client: TestClient, user_headers: dict[str, str], uploaded: dict) -> None:
    thumbnails = client.app.state.previews

    rotate(client, user_headers, uploaded["id"], 90)

    response = client.get(f"/api/v1/items/{uploaded['id']}/thumbnail", params={"rev": 1}, headers=user_headers)
    assert Image.open(io.BytesIO(response.content)).size == (30, 40)
    assert thumbnails.thumbnail_path(uploaded["sha256"], 256, revision=1).exists()
    assert not thumbnails.thumbnail_path(uploaded["sha256"], 256).exists()


# A tag change moves the file while a turn waits for its turn: the turn reads and writes the file at its new
# place, not where it was.
def test_a_turn_waits_while_files_change(client: TestClient, uploaded: dict) -> None:
    storage = client.app.state.storage
    moved_to = PurePosixPath("elsewhere") / PurePosixPath(uploaded["storage_path"]).name
    revisions: list[int] = []

    def turn() -> None:
        revisions.append(client.app.state.rotation.rotate(uploaded["id"], 90, Restrictions([])).revision)

    with storage.changing_files():
        turner = threading.Thread(target=turn)
        turner.start()
        turner.join(timeout=0.3)
        assert turner.is_alive()
        storage.move_media_file(uploaded["id"], moved_to)

    turner.join(timeout=5)
    assert revisions == [1]
    assert not storage.absolute_path(uploaded["storage_path"]).exists()
    assert read_orientation(storage.absolute_path(moved_to).read_bytes()) == 6


def test_a_failed_turn_leaves_the_file_as_it_was(
    client: TestClient, user_headers: dict[str, str], uploaded: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(*_arguments: object) -> None:
        raise OperationalError("UPDATE media_item", {}, Exception("database is locked"))

    monkeypatch.setattr(client.app.state.media, "record_file_change", locked)

    with pytest.raises(OperationalError):
        client.app.state.rotation.rotate(uploaded["id"], 90, Restrictions([]))

    assert image_file(client, user_headers, uploaded["id"]) == uploaded["content"]
    assert not client.app.state.previews.thumbnail_path(uploaded["sha256"], 256, revision=1).exists()
    assert client.app.state.previews.thumbnail_path(uploaded["sha256"], 256).exists()


def test_turns_add_up(client: TestClient, user_headers: dict[str, str], uploaded: dict) -> None:
    rotate(client, user_headers, uploaded["id"], 90)

    image = rotate(client, user_headers, uploaded["id"], 90).json()

    assert (image["width"], image["height"]) == (40, 30)
    assert image["revision"] == 2
    assert read_orientation(image_file(client, user_headers, uploaded["id"])) == 3


def test_turns_the_pixels_of_a_png(client: TestClient, user_headers: dict[str, str]) -> None:
    original = Image.new("RGB", (40, 30), "red")
    original.paste("blue", (20, 0, 40, 30))
    buffer = io.BytesIO()
    original.save(buffer, format="PNG")
    uploaded = upload(client, user_headers, buffer.getvalue(), {"original_filename": "flag.png"}).json()

    image = rotate(client, user_headers, uploaded["id"], 270).json()

    assert (image["width"], image["height"]) == (30, 40)
    turned = Image.open(io.BytesIO(image_file(client, user_headers, uploaded["id"])))
    assert turned.format == "PNG"
    assert turned.tobytes() == original.transpose(Image.Transpose.ROTATE_90).tobytes()  # lossless


def test_a_turned_png_keeps_its_text_and_exif(client: TestClient, user_headers: dict[str, str]) -> None:
    text = PngImagePlugin.PngInfo()
    text.add_text("Title", "Beach")
    exif = Image.Exif()
    exif[ExifTags.Base.Make] = "Canon"
    content = image_bytes(Image.new("RGB", (40, 30), "red"), "PNG", pnginfo=text, exif=exif, dpi=(100, 200))
    uploaded = upload(client, user_headers, content, {"original_filename": "beach.png"}).json()

    rotate(client, user_headers, uploaded["id"], 90)

    turned = Image.open(io.BytesIO(image_file(client, user_headers, uploaded["id"])))
    turned.load()
    assert turned.text == {"Title": "Beach"}
    assert turned.getexif()[ExifTags.Base.Make] == "Canon"
    assert [round(dots) for dots in turned.info["dpi"]] == [200, 100]


def image_bytes(image: Image.Image, image_format: str, **options: object) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=image_format, **options)
    return buffer.getvalue()


def png_bytes(colour_type: int, bit_depth: int, samples: int, transparent: bytes | None = None) -> bytes:
    """2 × 2 black pixels, of kinds Pillow does not write."""
    rows = (b"\x00" + bytes((2 * samples * bit_depth + 7) // 8)) * 2
    chunks = [
        (b"IHDR", struct.pack(">IIBBBBB", 2, 2, bit_depth, colour_type, 0, 0, 0)),
        (b"IDAT", zlib.compress(rows)),
        (b"IEND", b""),
    ]
    if transparent is not None:
        chunks.insert(1, (b"tRNS", transparent))

    return png_file(chunks)


def bmp_with_transparency() -> bytes:
    masks = struct.pack("<IIII", 0xFF0000, 0xFF00, 0xFF, 0xFF000000)
    header = struct.pack("<IiiHHIIiiII", 108, 2, 2, 1, 32, 3, 16, 2835, 2835, 0, 0) + masks + b"BGRs" + bytes(48)
    return struct.pack("<2sIHHI", b"BM", 14 + 108 + 16, 0, 0, 14 + 108) + header + bytes([1, 2, 3, 128]) * 4


RED, BLUE = Image.new("RGB", (4, 2), "red"), Image.new("RGB", (4, 2), "blue")


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("sea.webp", image_bytes(RED, "WEBP")),
        ("animation.png", image_bytes(RED, "PNG", save_all=True, append_images=[BLUE])),
        ("deep-rgb.png", png_bytes(colour_type=2, bit_depth=16, samples=3)),
        ("deep-grey-alpha.png", png_bytes(colour_type=4, bit_depth=16, samples=2)),
        ("deep-rgba.png", png_bytes(colour_type=6, bit_depth=16, samples=4)),
        ("few-greys.png", png_bytes(colour_type=0, bit_depth=4, samples=1, transparent=b"\x00\x01")),
        ("transparent.bmp", bmp_with_transparency()),
        ("damaged-exif.jpg", image_bytes(RED, "JPEG", exif=b"Exif\x00\x00damaged")),
    ],
)
def test_refuses_a_turn_that_would_lose_something(
    client: TestClient, user_headers: dict[str, str], name: str, content: bytes
) -> None:
    uploaded = upload(client, user_headers, content, {"original_filename": name}).json()

    told = client.get(f"/api/v1/items/{uploaded['id']}/rotation", headers=user_headers)
    response = rotate(client, user_headers, uploaded["id"], 90)

    assert told.json() == {"supported": False}
    assert response.status_code == 422
    assert response.json()["code"] == "rotation_not_supported"
    assert image_file(client, user_headers, uploaded["id"]) == content
    assert client.get(f"/api/v1/items/{uploaded['id']}", headers=user_headers).json()["revision"] == 0


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("photo.jpg", image_bytes(RED, "JPEG")),
        ("scan.tif", image_bytes(RED, "TIFF")),
        ("flag.png", image_bytes(RED, "PNG")),
        ("palette.png", image_bytes(RED.convert("P"), "PNG")),
        ("deep-grey.png", png_bytes(colour_type=0, bit_depth=16, samples=1)),
        ("few-greys.png", png_bytes(colour_type=0, bit_depth=4, samples=1)),
        ("flag.bmp", image_bytes(RED, "BMP")),
    ],
)
def test_tells_what_can_be_turned(
    client: TestClient, user_headers: dict[str, str], name: str, content: bytes
) -> None:
    uploaded = upload(client, user_headers, content, {"original_filename": name}).json()

    told = client.get(f"/api/v1/items/{uploaded['id']}/rotation", headers=user_headers)

    assert told.json() == {"supported": True}
    assert image_file(client, user_headers, uploaded["id"]) == content  # only asked
    assert rotate(client, user_headers, uploaded["id"], 90).status_code == 200


def test_a_turned_bmp_keeps_its_resolution(client: TestClient, user_headers: dict[str, str]) -> None:
    content = image_bytes(RED, "BMP", dpi=(100, 200))
    uploaded = upload(client, user_headers, content, {"original_filename": "flag.bmp"}).json()

    rotate(client, user_headers, uploaded["id"], 90)

    turned = Image.open(io.BytesIO(image_file(client, user_headers, uploaded["id"])))
    assert [round(dots) for dots in turned.info["dpi"]] == [200, 100]


def test_keeps_the_16_bits_of_a_grey_png(client: TestClient, user_headers: dict[str, str]) -> None:
    original = Image.new("I;16", (4, 2))
    original.putpixel((1, 0), 12345)
    uploaded = upload(client, user_headers, image_bytes(original, "PNG"), {"original_filename": "deep.png"}).json()

    rotate(client, user_headers, uploaded["id"], 90)

    turned = Image.open(io.BytesIO(image_file(client, user_headers, uploaded["id"])))
    assert turned.mode == "I;16"
    assert turned.getpixel((1, 1)) == 12345


def test_turns_only_by_quarters(client: TestClient, user_headers: dict[str, str], uploaded: dict) -> None:
    assert rotate(client, user_headers, uploaded["id"], 45).status_code == 422


def test_search_shows_the_item_of_a_media(client: TestClient, user_headers: dict[str, str], uploaded: dict) -> None:
    response = client.get("/api/v1/media", params={"q": "category:photo summer"}, headers=user_headers)

    assert response.status_code == 200
    body = response.json()
    assert [media["shown"] for media in body["items"]] == [
        {key: value for key, value in uploaded.items() if key != "content"}
    ]
    assert body["next_cursor"] is None


def test_search_pages_with_the_cursor(client: TestClient, user_headers: dict[str, str]) -> None:
    for colour in ("red", "green", "blue"):
        upload(client, user_headers, jpeg_bytes(colour=colour))

    first = client.get("/api/v1/media", params={"limit": 2}, headers=user_headers).json()
    second = client.get(
        "/api/v1/media", params={"limit": 2, "cursor": first["next_cursor"]}, headers=user_headers
    ).json()

    assert len(first["items"]) == 2 and len(second["items"]) == 1
    assert second["next_cursor"] is None


def test_the_first_page_says_how_many_a_search_finds(
    client: TestClient, user_headers: dict[str, str], uploaded: dict
) -> None:
    for colour in ("red", "green"):
        upload(client, user_headers, jpeg_bytes(colour=colour))

    first = client.get("/api/v1/media", params={"limit": 2}, headers=user_headers).json()
    second = client.get(
        "/api/v1/media", params={"limit": 2, "cursor": first["next_cursor"]}, headers=user_headers
    ).json()
    photos = client.get("/api/v1/media", params={"q": "category:photo summer"}, headers=user_headers).json()

    assert (first["total"], second["total"], photos["total"]) == (3, None, 1)


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 501}, {"sort": "size"}, {"sort": "random"}])
def test_invalid_search_parameters(client: TestClient, user_headers: dict[str, str], params: dict) -> None:
    assert client.get("/api/v1/media", params=params, headers=user_headers).status_code == 422


def test_counts_the_media_of_each_of_its_tags(client: TestClient, user_headers: dict[str, str], uploaded: dict) -> None:
    upload(client, user_headers, jpeg_bytes(colour="red"), {"original_filename": "dusk.jpg", "tags": ["summer"]})

    response = client.get(f"/api/v1/items/{uploaded['id']}/tag-counts", headers=user_headers)

    counts = {item["tag"]: item["media_count"] for item in response.json()["items"]}
    assert [item["tag"] for item in response.json()["items"]] == ["category:photo", *uploaded["tags"]]
    assert (counts["general:summer"], counts["category:photo"], counts["meta:jpeg"]) == (2, 1, 2)


def test_adds_and_removes_tags(client: TestClient, user_headers: dict[str, str], uploaded: dict) -> None:
    response = change_tags(client, user_headers, uploaded["id"], ["Sunset"], ["summer"])

    assert response.status_code == 200
    assert user_tags(response.json()["items"][0]["tags"]) == ["general:sunset"]


def test_a_folder_forming_tag_moves_the_file(client: TestClient, user_headers: dict[str, str], uploaded: dict) -> None:
    response = change_tags(client, user_headers, uploaded["id"], ["category:artwork"])

    assert response.json()["items"][0]["shown"]["storage_path"].startswith("artwork/")
    file_response = client.get(f"/api/v1/items/{uploaded['id']}/file", headers=user_headers)
    assert file_response.content == uploaded["content"]


@pytest.mark.parametrize(
    ("path_id", "body", "status", "code"),
    [
        (None, {"add_tags": ["a|b"]}, 422, "invalid_tag"),
        (999, {"add_tags": ["summer"]}, 404, "not_found"),
        (None, {"add_tags": ["meta:video"]}, 422, "tag_read_only"),
        (None, {"remove_tags": ["meta:jpeg"]}, 422, "tag_read_only"),
        (None, {"add_tags": ["summer", "Author:sample_artist"]}, 422, "invalid_tag"),
        (None, {"add_tags": ["category:photo"]}, 422, "invalid_tag"),
        (None, {"remove_tags": ["album:trip"]}, 422, "invalid_tag"),
    ],
)
def test_tag_change_refusals(
    client: TestClient,
    user_headers: dict[str, str],
    uploaded: dict,
    path_id: int | None,
    body: dict,
    status: int,
    code: str,
) -> None:
    body = {"item_ids": [path_id or uploaded["id"]]} | body
    response = client.post("/api/v1/items/bulk-tags", json=body, headers=user_headers)

    assert (response.status_code, response.json()["code"]) == (status, code)


def test_bulk_changes_every_item(client: TestClient, user_headers: dict[str, str]) -> None:
    ids = [upload(client, user_headers, jpeg_bytes(colour=colour)).json()["id"] for colour in ("red", "green")]

    body = {"item_ids": ids, "add_tags": ["trip"]}

    response = client.post("/api/v1/items/bulk-tags", json=body, headers=user_headers)

    assert [item["id"] for item in response.json()["items"]] == ids
    assert [user_tags(item["tags"]) for item in response.json()["items"]] == [["general:trip"], ["general:trip"]]
    for item_id in ids:
        item = client.get(f"/api/v1/items/{item_id}", headers=user_headers).json()
        assert user_tags(item["tags"]) == ["general:trip"]


def test_bulk_refuses_meta_tags(client: TestClient, user_headers: dict[str, str], uploaded: dict) -> None:
    body = {"item_ids": [uploaded["id"]], "add_tags": ["meta:video"]}

    response = client.post("/api/v1/items/bulk-tags", json=body, headers=user_headers)

    assert (response.status_code, response.json()["code"]) == (422, "tag_read_only")


def test_bulk_with_an_unknown_id_changes_nothing(
    client: TestClient, user_headers: dict[str, str], uploaded: dict
) -> None:
    body = {"item_ids": [uploaded["id"], 999], "add_tags": ["trip"]}

    response = client.post("/api/v1/items/bulk-tags", json=body, headers=user_headers)

    assert response.status_code == 404
    assert "general:trip" not in client.get(f"/api/v1/items/{uploaded['id']}", headers=user_headers).json()["tags"]


@pytest.mark.parametrize("route, field", [
    ("items/bulk-tags", "item_ids"), ("media/bulk-change", "media_ids"), ("media/bulk-delete", "media_ids"),
])
@pytest.mark.parametrize("ids", [[], list(range(1, 1002))], ids=["none", "over 1000"])
def test_bulk_takes_1_to_1000(
    client: TestClient, user_headers: dict[str, str], route: str, field: str, ids: list[int]
) -> None:
    response = client.post(f"/api/v1/{route}", json={field: ids}, headers=user_headers)

    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == f"body.{field}"
