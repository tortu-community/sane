"""Profile pictures: cleaning an upload, the /auth/me/picture routes, export and erase."""

from __future__ import annotations

import base64
import io
import os
from pathlib import Path

import pytest
from httpx import AsyncClient
from PIL import ExifTags, Image, ImageCms
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.audit import AuditEvent
from sane_core.auth.models import User
from sane_core.auth.service import create_user
from sane_core.config import get_settings
from sane_core.users import delete_my_data, export_user_data, reset_user_data_registry
from sane_core.users.picture import (
    HEIC_SUPPORTED,
    LARGE_SIDE,
    MAX_UPLOAD_BYTES,
    SMALL_SIDE,
    PictureTooLargeError,
    PictureTooManyPixelsError,
    PictureUnreadableError,
    process_picture,
    remove_picture,
    set_picture,
)
from tests.usernames import username_for

PASSWORD = "correct-horse-battery-staple"
ME = "/api/v1/auth/me"
PICTURE = "/api/v1/auth/me/picture"

#: A real HEIC file, 300x200, half red and half blue, with EXIF orientation 6
#: (rotate 90 clockwise), a camera make, a description and a GPS position.
#: Made once with pillow-heif's wheel (its x265 encoder), since Sane's Docker
#: image decodes HEIC but can't encode it. 792 bytes.
HEIC_PHOTO = Path(__file__).parent / "fixtures" / "phone.heic"

# Where HEIC must work (the backend CI job, the Docker image check), a missing
# decoder fails these tests instead of skipping them.
REQUIRE_HEIC = os.environ.get("SANE_REQUIRE_HEIC") == "1"
needs_heic = pytest.mark.skipif(
    not HEIC_SUPPORTED and not REQUIRE_HEIC,
    reason="the heic extra (pillow-heif) isn't installed",
)
GPS_LATITUDE = (47.0, 39.0, 30.5)  # Spokane-ish: must never come back out


@pytest.fixture(autouse=True)
def media_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Pictures go to a fresh media store; uploads aren't rate-limited here."""
    folder = tmp_path / "media"
    monkeypatch.setenv("MEDIA_STORE_DIR", str(folder))
    monkeypatch.setenv("RATE_LIMIT_ACCOUNT_PICTURE", "1000/minute")
    get_settings.cache_clear()
    reset_user_data_registry()
    yield folder
    reset_user_data_registry()


def _stored_files(folder: Path) -> set[str]:
    """Storage ids of the blobs in the media store (sidecars left out)."""
    if not folder.exists():
        return set()
    return {p.name for p in folder.iterdir() if p.suffix != ".json"}


def _delete_everything(folder: Path) -> None:
    """Remove the store's files behind Sane's back."""
    for blob in folder.iterdir():
        blob.unlink()


# ---------------------------------------------------------------------------
# Test pictures
# ---------------------------------------------------------------------------


def _exif_with_gps(orientation: int = 1) -> Image.Exif:
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = orientation
    exif[ExifTags.Base.Make] = "SecretCam"
    exif[ExifTags.Base.ImageDescription] = "my home"
    gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
    gps[ExifTags.GPS.GPSLatitudeRef] = "N"
    gps[ExifTags.GPS.GPSLatitude] = GPS_LATITUDE
    gps[ExifTags.GPS.GPSLongitudeRef] = "W"
    gps[ExifTags.GPS.GPSLongitude] = (117.0, 25.0, 33.0)
    return exif


XMP = (
    b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
    b'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
    b'<rdf:Description xmlns:exif="http://ns.adobe.com/exif/1.0/" '
    b'exif:GPSLatitude="47,39.5N"/></rdf:RDF></x:xmpmeta>'
)


def _half_and_half(size: tuple[int, int] = (300, 200)) -> Image.Image:
    """Left half red, right half blue."""
    image = Image.new("RGB", size, (220, 20, 20))
    image.paste((20, 20, 220), (size[0] // 2, 0, size[0], size[1]))
    return image


def _jpeg_with_metadata(orientation: int = 1) -> bytes:
    out = io.BytesIO()
    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    _half_and_half().save(
        out,
        "JPEG",
        exif=_exif_with_gps(orientation).tobytes(),
        icc_profile=srgb,
        xmp=XMP,
        comment=b"secret comment",
        quality=95,
    )
    return out.getvalue()


def _png(mode: str = "RGBA", size: tuple[int, int] = (64, 48)) -> bytes:
    image = Image.new(mode, size, (10, 200, 10, 128) if mode == "RGBA" else (10, 200, 10))
    out = io.BytesIO()
    image.save(out, "PNG", exif=_exif_with_gps().tobytes(), pnginfo=_png_text())
    return out.getvalue()


def _png_text():
    from PIL.PngImagePlugin import PngInfo  # noqa: PLC0415

    info = PngInfo()
    info.add_text("Comment", "GPS 47.6588 -117.4260")
    return info


def _decode(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def _webp_chunks(data: bytes) -> list[bytes]:
    """The RIFF chunk ids of a WebP file."""
    assert data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    chunks, offset = [], 12
    while offset + 8 <= len(data):
        chunk_id = data[offset : offset + 4]
        length = int.from_bytes(data[offset + 4 : offset + 8], "little")
        chunks.append(chunk_id)
        offset += 8 + length + (length & 1)
    return chunks


def _assert_clean_webp(data: bytes, side: int) -> Image.Image:
    image = _decode(data)
    assert image.format == "WEBP"
    assert image.size == (side, side)
    assert set(_webp_chunks(data)) <= {b"VP8 ", b"VP8L", b"VP8X", b"ALPH"}
    assert not ({"exif", "xmp", "icc_profile", "comment"} & set(image.info))
    assert dict(image.getexif()) == {}
    for leak in (b"Exif", b"GPS", b"SecretCam", b"my home", b"secret comment", b"xmpmeta"):
        assert leak not in data
    return image


# ---------------------------------------------------------------------------
# process_picture
# ---------------------------------------------------------------------------


def test_jpeg_is_cropped_shrunk_and_stripped_of_all_metadata() -> None:
    upload = _jpeg_with_metadata()
    # The test file really does carry the metadata that must go.
    original = _decode(upload)
    assert original.getexif().get_ifd(ExifTags.IFD.GPSInfo)
    assert {"icc_profile", "xmp", "comment"} <= set(original.info)

    processed = process_picture(upload)

    large = _assert_clean_webp(processed.large, LARGE_SIDE)
    _assert_clean_webp(processed.small, SMALL_SIDE)
    assert large.mode == "RGB"
    # Centre crop of a 300x200 picture: red on the left, blue on the right.
    red, blue = large.getpixel((40, 256)), large.getpixel((470, 256))
    assert red[0] > 180 and red[2] < 80
    assert blue[2] > 180 and blue[0] < 80


def test_exif_orientation_is_applied_before_it_is_stripped() -> None:
    # Orientation 6: the stored picture is shown turned 90 degrees clockwise,
    # so its left (red) half ends up on top.
    large = _decode(process_picture(_jpeg_with_metadata(orientation=6)).large)
    top, bottom = large.getpixel((256, 40)), large.getpixel((256, 470))
    assert top[0] > 180 and top[2] < 80
    assert bottom[2] > 180 and bottom[0] < 80


def test_png_keeps_transparency_and_loses_its_text_and_exif() -> None:
    processed = process_picture(_png())
    large = _assert_clean_webp(processed.large, LARGE_SIDE)
    assert large.mode == "RGBA"
    assert 100 < large.getpixel((256, 256))[3] < 160
    assert b"47.6588" not in processed.large


def test_palette_grey_and_cmyk_pictures_come_out_as_rgb() -> None:
    for mode in ("P", "L", "CMYK", "1"):
        out = io.BytesIO()
        image = Image.new(mode, (40, 40))
        image.save(out, "JPEG" if mode == "CMYK" else "PNG")
        assert _decode(process_picture(out.getvalue()).large).mode == "RGB"


def test_an_animation_keeps_its_first_frame_only() -> None:
    frames = [Image.new("RGB", (32, 32), color) for color in ((230, 0, 0), (0, 0, 230))]
    for fmt in ("GIF", "WEBP"):
        out = io.BytesIO()
        frames[0].save(out, fmt, save_all=True, append_images=frames[1:], duration=100, loop=0)
        large = _decode(process_picture(out.getvalue()).large)
        assert getattr(large, "n_frames", 1) == 1
        pixel = large.getpixel((256, 256))
        assert pixel[0] > 180 and pixel[2] < 60


@needs_heic
def test_heic_from_a_phone_is_read() -> None:
    assert HEIC_SUPPORTED, "SANE_REQUIRE_HEIC=1 but pillow-heif isn't installed"
    data = HEIC_PHOTO.read_bytes()
    assert data[4:12] == b"ftypheic"
    assert b"SecretCam" in data  # the metadata the output must lose

    processed = process_picture(data)

    large = _assert_clean_webp(processed.large, LARGE_SIDE)
    top = large.getpixel((256, 40))
    assert top[0] > 150 and top[2] < 100  # turned upright, like the JPEG
    _assert_clean_webp(processed.small, SMALL_SIDE)


def test_a_big_jpeg_is_shrunk() -> None:
    out = io.BytesIO()
    _half_and_half((4000, 3000)).save(out, "JPEG", quality=70)
    processed = process_picture(out.getvalue())
    _assert_clean_webp(processed.large, LARGE_SIDE)
    assert len(processed.large) < 40_000


def test_too_many_bytes_is_refused_before_decoding() -> None:
    with pytest.raises(PictureTooLargeError):
        process_picture(b"\xff" * (MAX_UPLOAD_BYTES + 1))


@pytest.mark.parametrize("size", [(8000, 7000), (10_000, 10_000)])
def test_too_many_pixels_is_refused_from_the_header(size: tuple[int, int]) -> None:
    # A small file that would decode to more than 50 megapixels. 10000x10000
    # is also over Pillow's own limit, whose warning counts as a refusal.
    out = io.BytesIO()
    Image.new("1", size).save(out, "PNG")
    assert len(out.getvalue()) < MAX_UPLOAD_BYTES
    with pytest.raises(PictureTooManyPixelsError):
        process_picture(out.getvalue())


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not a picture at all",
        b"\xff\xd8\xff\xe0" + b"\x00" * 64,  # a JPEG header and nothing else
        _png()[:60],  # a cut-off PNG
        b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\n",  # EPS is never tried
    ],
)
def test_garbage_is_refused(data: bytes) -> None:
    with pytest.raises(PictureUnreadableError):
        process_picture(data)


@pytest.mark.asvs("V5.2.2")
def test_a_format_outside_the_list_is_refused() -> None:
    out = io.BytesIO()
    Image.new("RGB", (20, 20)).save(out, "BMP")
    with pytest.raises(PictureUnreadableError):
        process_picture(out.getvalue())


# ---------------------------------------------------------------------------
# The routes
# ---------------------------------------------------------------------------


async def _register(client: AsyncClient, email: str = "pat@example.com") -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "username": username_for(email), "password": PASSWORD},
    )
    assert response.status_code == 201, response.text


async def _upload(
    client: AsyncClient, data: bytes, *, name: str = "me.jpg", content_type: str = "image/jpeg"
):
    return await client.post(PICTURE, files={"file": (name, data, content_type)})


async def test_a_new_user_has_no_picture(client: AsyncClient) -> None:
    await _register(client)
    me = (await client.get(ME)).json()
    assert me["picture_url"] is None and me["picture_small_url"] is None
    assert "picture_id" not in me
    response = await client.get(PICTURE)
    assert response.status_code == 404
    assert response.json()["error"] == "not_found"


@pytest.mark.asvs("V5.3.1")
async def test_upload_then_fetch_both_sizes(
    client: AsyncClient, db_session: AsyncSession, media_dir: Path
) -> None:
    await _register(client)

    response = await _upload(client, _jpeg_with_metadata())

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["picture_url"].startswith(f"{PICTURE}?v=")
    assert body["picture_small_url"].endswith("&size=small")
    assert (await client.get(ME)).json()["picture_url"] == body["picture_url"]
    user = (await db_session.execute(select(User))).scalar_one()
    assert _stored_files(media_dir) == {user.picture_id, user.picture_small_id}

    large = await client.get(body["picture_url"])
    assert large.status_code == 200
    assert large.headers["content-type"] == "image/webp"
    assert large.headers["x-content-type-options"] == "nosniff"
    assert large.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert "Cookie" in large.headers["vary"]
    _assert_clean_webp(large.content, LARGE_SIDE)
    small = await client.get(body["picture_small_url"])
    _assert_clean_webp(small.content, SMALL_SIDE)

    # Without the current v, the browser revalidates; the ETag answers 304.
    plain = await client.get(PICTURE)
    assert plain.headers["cache-control"] == "private, no-cache"
    again = await client.get(PICTURE, headers={"If-None-Match": plain.headers["etag"]})
    assert again.status_code == 304
    assert again.content == b""

    event = (
        await db_session.execute(
            select(AuditEvent).where(AuditEvent.action == "user.picture.update")
        )
    ).scalar_one()
    assert (event.actor_id, event.target_id) == (user.id, user.id)


@needs_heic
async def test_heic_upload_comes_back_as_webp(client: AsyncClient) -> None:
    assert HEIC_SUPPORTED, "SANE_REQUIRE_HEIC=1 but pillow-heif isn't installed"
    await _register(client)

    response = await _upload(
        client, HEIC_PHOTO.read_bytes(), name="IMG_0001.HEIC", content_type="image/heic"
    )

    assert response.status_code == 200, response.text
    large = await client.get(response.json()["picture_url"])
    assert large.status_code == 200
    assert large.headers["content-type"] == "image/webp"
    image = _assert_clean_webp(large.content, LARGE_SIDE)
    top = image.getpixel((256, 40))
    assert top[0] > 150 and top[2] < 100  # upright
    small = await client.get(response.json()["picture_small_url"])
    assert small.headers["content-type"] == "image/webp"
    _assert_clean_webp(small.content, SMALL_SIDE)


async def test_png_upload_with_a_lying_name_and_type(client: AsyncClient) -> None:
    await _register(client)
    response = await _upload(client, _png(), name="me.gif", content_type="text/plain")
    assert response.status_code == 200, response.text


@pytest.mark.asvs("V5.2.2")
async def test_garbage_upload_is_refused_in_the_envelope(
    client: AsyncClient, media_dir: Path
) -> None:
    await _register(client)
    response = await _upload(client, b"<svg onload=alert(1)>", name="x.jpg")
    assert response.status_code == 422
    body = response.json()
    assert body["error"] == "picture_unreadable"
    assert body["message"] == "That file isn't a picture Sane can read. Try a JPEG or PNG."
    assert "trace_id" in body
    assert _stored_files(media_dir) == set()
    assert (await client.get(ME)).json()["picture_url"] is None


async def test_upload_without_a_file_part(client: AsyncClient) -> None:
    await _register(client)
    response = await client.post(PICTURE, files={"other": ("x.png", _png(), "image/png")})
    assert response.status_code == 422
    assert response.json()["error"] == "picture_missing"


@pytest.mark.asvs("V5.2.1")
async def test_oversized_upload_is_refused(client: AsyncClient, media_dir: Path) -> None:
    await _register(client)
    response = await _upload(client, b"\x00" * (MAX_UPLOAD_BYTES + 1))
    assert response.status_code == 413
    assert response.json()["error"] == "picture_too_large"
    assert response.json()["message"] == "A picture can be at most 10 MB."
    # A declared length over the cap is refused before the body is read.
    response = await client.post(
        PICTURE,
        content=b"--x--",
        headers={
            "Content-Type": "multipart/form-data; boundary=x",
            "Content-Length": str(MAX_UPLOAD_BYTES * 2),
        },
    )
    assert response.status_code == 413
    assert _stored_files(media_dir) == set()


@pytest.mark.asvs("V5.2.1")
async def test_too_many_pixels_upload(client: AsyncClient) -> None:
    await _register(client)
    out = io.BytesIO()
    Image.new("1", (8000, 7000)).save(out, "PNG")
    response = await _upload(client, out.getvalue(), name="big.png", content_type="image/png")
    assert response.status_code == 422
    assert response.json()["error"] == "picture_too_many_pixels"


async def test_replacing_and_removing_delete_the_old_files(
    client: AsyncClient, db_session: AsyncSession, media_dir: Path
) -> None:
    await _register(client)
    first = (await _upload(client, _jpeg_with_metadata())).json()
    first_files = _stored_files(media_dir)
    assert len(first_files) == 2

    second = (await _upload(client, _png(), name="me.png", content_type="image/png")).json()

    assert second["picture_url"] != first["picture_url"]
    second_files = _stored_files(media_dir)
    assert len(second_files) == 2 and not (second_files & first_files)
    # The old URL now revalidates and gets the new picture.
    old = await client.get(first["picture_url"])
    assert old.headers["cache-control"] == "private, no-cache"
    assert _decode(old.content).mode == "RGBA"

    removed = await client.delete(PICTURE)
    assert removed.status_code == 204
    assert _stored_files(media_dir) == set()
    assert (await client.get(ME)).json()["picture_url"] is None
    assert (await client.get(PICTURE)).status_code == 404
    assert (await client.delete(PICTURE)).status_code == 204  # nothing to remove
    actions = [
        e.action
        for e in (await db_session.execute(select(AuditEvent).order_by(AuditEvent.id))).scalars()
        if e.action.startswith("user.picture.")
    ]
    assert sorted(actions) == ["user.picture.remove", "user.picture.update", "user.picture.update"]


async def test_a_picture_whose_file_went_missing_is_a_404(
    client: AsyncClient, media_dir: Path
) -> None:
    await _register(client)
    await _upload(client, _jpeg_with_metadata())
    _delete_everything(media_dir)
    assert (await client.get(PICTURE)).status_code == 404


async def test_the_routes_need_a_signed_in_user(client: AsyncClient) -> None:
    assert (await _upload(client, _png())).status_code == 401
    assert (await client.get(PICTURE)).status_code == 401
    assert (await client.delete(PICTURE)).status_code == 401


async def test_one_user_cannot_see_or_change_anothers_picture(
    app, client: AsyncClient, media_dir: Path
) -> None:
    from httpx import ASGITransport  # noqa: PLC0415

    await _register(client, "pat@example.com")
    mine = (await _upload(client, _jpeg_with_metadata())).json()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as theirs:
        await _register(theirs, "sam@example.com")
        # My picture's URL, asked for by someone else, is their own (none).
        assert (await theirs.get(mine["picture_url"])).status_code == 404
        assert (await theirs.delete(PICTURE)).status_code == 204
        await _upload(theirs, _png(), name="sam.png", content_type="image/png")
        # The admin route is for Sane admins only.
        me_id = (await client.get(ME)).json()["id"]
        assert (await theirs.delete(f"/api/v1/admin/users/{me_id}/picture")).status_code == 403
        assert (await theirs.get(f"/api/v1/admin/users/{me_id}/picture")).status_code == 403
    assert (await client.get(ME)).json()["picture_url"] == mine["picture_url"]
    assert _decode((await client.get(PICTURE)).content).mode == "RGB"  # still my JPEG
    assert len(_stored_files(media_dir)) == 4


# ---------------------------------------------------------------------------
# Transactions, export and delete my data
# ---------------------------------------------------------------------------


async def test_a_rolled_back_upload_leaves_no_files_and_keeps_the_old_picture(
    db_session: AsyncSession, media_dir: Path
) -> None:
    user = await create_user(db_session, email="pat@example.com", password=PASSWORD)
    await set_picture(db_session, user, _png())
    await db_session.commit()
    kept = (user.picture_id, user.picture_small_id)

    await set_picture(db_session, user, _jpeg_with_metadata())
    await db_session.rollback()

    assert _stored_files(media_dir) == set(kept)
    await db_session.refresh(user)
    assert (user.picture_id, user.picture_small_id) == kept

    # A removal that rolls back keeps the files too.
    assert await remove_picture(db_session, user)
    await db_session.rollback()
    assert _stored_files(media_dir) == set(kept)


async def test_export_includes_the_picture(db_session: AsyncSession) -> None:
    user = await create_user(db_session, email="pat@example.com", password=PASSWORD)
    empty = await export_user_data(db_session, user)
    assert empty["sources"]["sane.profile_picture"] == {"rows": [], "left_out": []}

    await set_picture(db_session, user, _jpeg_with_metadata())
    data = await export_user_data(db_session, user)

    (row,) = data["sources"]["sane.profile_picture"]["rows"]
    assert (row["content_type"], row["width"], row["encoding"]) == ("image/webp", 512, "base64")
    _assert_clean_webp(base64.b64decode(row["data"]), LARGE_SIDE)
    assert data["sources"]["sane.profile_picture"]["left_out"] == []


async def test_export_route_includes_the_picture(client: AsyncClient) -> None:
    await _register(client)
    await _upload(client, _png())
    data = (await client.get("/api/v1/auth/me/export")).json()
    (row,) = data["sources"]["sane.profile_picture"]["rows"]
    picture = _decode(base64.b64decode(row["data"]))
    assert picture.size == (LARGE_SIDE, LARGE_SIDE)


async def test_delete_my_data_removes_the_picture_and_its_files(
    db_session: AsyncSession, media_dir: Path
) -> None:
    user = await create_user(db_session, email="pat@example.com", password=PASSWORD)
    other = await create_user(db_session, email="sam@example.com", password=PASSWORD)
    await set_picture(db_session, user, _jpeg_with_metadata())
    await set_picture(db_session, other, _png())
    await db_session.commit()
    theirs = {other.picture_id, other.picture_small_id}
    mine = {user.picture_id, user.picture_small_id}

    result = await delete_my_data(db_session, user)
    assert _stored_files(media_dir) == theirs | mine  # not before the commit
    await db_session.commit()

    assert result.erased["sane.profile_picture"] == 1
    assert (user.picture_id, user.picture_small_id) == (None, None)
    assert _stored_files(media_dir) == theirs  # mine gone once committed, theirs kept


async def test_delete_my_data_route_removes_the_picture(
    client: AsyncClient, media_dir: Path
) -> None:
    await _register(client)
    await _upload(client, _jpeg_with_metadata())
    response = await client.post("/api/v1/auth/me/delete", json={"confirm": "pat@example.com"})
    assert response.status_code == 200
    assert response.json()["erased"]["sane.profile_picture"] == 1
    assert _stored_files(media_dir) == set()


async def test_soft_delete_keeps_the_picture(db_session: AsyncSession, media_dir: Path) -> None:
    from sane_core.users import soft_delete_user  # noqa: PLC0415

    user = await create_user(db_session, email="pat@example.com", password=PASSWORD)
    await set_picture(db_session, user, _png())
    await soft_delete_user(db_session, user)
    await db_session.commit()
    assert user.picture_id is not None
    assert len(_stored_files(media_dir)) == 2


async def test_a_file_that_wont_delete_does_not_fail_the_commit(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    user = await create_user(db_session, email="pat@example.com", password=PASSWORD)
    await set_picture(db_session, user, _png())
    await db_session.commit()

    async def broken(self, storage_id: str) -> bool:
        raise OSError("read-only volume")

    from sane_core.storage import LocalDiskMediaStore  # noqa: PLC0415

    monkeypatch.setattr(LocalDiskMediaStore, "delete", broken)
    await remove_picture(db_session, user)
    await db_session.commit()
    assert user.picture_id is None
    assert "Could not delete picture file" in caplog.text
