"""Photo uploads (design.md §2, flows.md: photo lifecycle): processing,
the check-in form's error states, storage, serving, rendering, and the
removal on check-in delete."""

import io

import pytest
from PIL import Image
from sqlalchemy import func, select

from app.models import Checkin, Photo
from app.photos import MAX_PHOTO_BYTES, PhotoError, process_photo


def _jpeg_bytes(width=800, height=600, exif=None):
    img = Image.new("RGB", (width, height), "red")
    buf = io.BytesIO()
    if exif is None:
        img.save(buf, format="JPEG")
    else:
        img.save(buf, format="JPEG", exif=exif)
    return buf.getvalue()


def _png_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (120, 90), "green").save(buf, format="PNG")
    return buf.getvalue()


def _gif_bytes():
    buf = io.BytesIO()
    Image.new("P", (10, 10)).save(buf, format="GIF")
    return buf.getvalue()


def _log_checkin_with_photos(client, drink, extract_csrf, files, **extra):
    html = client.get("/checkins/new").text
    data = {"drink_id": drink.id, "csrf_token": extract_csrf(html)}
    data.update(extra)
    return client.post("/checkins/new", data=data, files=files, follow_redirects=False)


# --- processing ---------------------------------------------------------------------


def test_process_photo_jpeg():
    processed = process_photo(_jpeg_bytes())
    assert processed.image_bytes[:2] == b"\xff\xd8"  # JPEG magic
    assert processed.thumb_bytes[:2] == b"\xff\xd8"
    assert (processed.width, processed.height) == (800, 600)


def test_process_photo_png():
    processed = process_photo(_png_bytes())
    output = Image.open(io.BytesIO(processed.image_bytes))
    output.load()
    assert output.format == "JPEG"
    assert (processed.width, processed.height) == (120, 90)


def test_process_photo_heic():
    img = Image.new("RGB", (300, 200), "blue")
    buf = io.BytesIO()
    img.save(buf, format="HEIF")
    processed = process_photo(buf.getvalue())
    output = Image.open(io.BytesIO(processed.image_bytes))
    output.load()
    assert output.format == "JPEG"  # transcoded
    assert (processed.width, processed.height) == (300, 200)


def test_process_photo_thumbnail_is_500px():
    processed = process_photo(_jpeg_bytes(800, 600))
    thumb = Image.open(io.BytesIO(processed.thumb_bytes))
    thumb.load()
    assert thumb.size == (500, 375)


def test_process_photo_applies_and_strips_exif():
    exif = Image.Exif()
    exif[0x0112] = 6  # orientation: rotate 90 degrees
    processed = process_photo(_jpeg_bytes(200, 100, exif=exif.tobytes()))
    # Orientation applied: the stored image is transposed...
    assert (processed.width, processed.height) == (100, 200)
    # ...and the EXIF is gone.
    output = Image.open(io.BytesIO(processed.image_bytes))
    output.load()
    assert "exif" not in output.info


def test_process_photo_corrupt():
    with pytest.raises(PhotoError) as exc_info:
        process_photo(b"this is not an image at all")
    assert "valid image" in str(exc_info.value)


def test_process_photo_disallowed_format():
    with pytest.raises(PhotoError) as exc_info:
        process_photo(_gif_bytes())
    assert "JPEG, PNG, WebP, or HEIC" in str(exc_info.value)


def test_process_photo_too_large():
    with pytest.raises(PhotoError) as exc_info:
        process_photo(b"\x00" * (MAX_PHOTO_BYTES + 1))
    assert "10 MB or smaller" in str(exc_info.value)


def test_process_photo_rgba_composited_onto_white():
    buf = io.BytesIO()
    Image.new("RGBA", (50, 50), (255, 0, 0, 128)).save(buf, format="PNG")
    processed = process_photo(buf.getvalue())
    output = Image.open(io.BytesIO(processed.image_bytes))
    output.load()
    assert output.mode == "RGB"


# --- the check-in form -----------------------------------------------------------------


def test_checkin_photo_round_trip(signed_up_client, db, drink, extract_csrf):
    response = _log_checkin_with_photos(
        signed_up_client,
        drink,
        extract_csrf,
        files={"photos": ("photo.jpg", _jpeg_bytes(), "image/jpeg")},
    )
    assert response.status_code == 303

    checkin = db.scalar(select(Checkin))
    photo = db.scalar(select(Photo))
    assert checkin is not None
    assert photo is not None
    assert photo.checkin_id == checkin.id
    assert (photo.width, photo.height) == (800, 600)
    assert photo.path == f"photos/{checkin.id}/{photo.id}.jpg"
    assert photo.thumb_path == f"photos/{checkin.id}/{photo.id}_thumb.jpg"

    # Only the transcoded JPEG + thumbnail are kept, on the volume beside
    # the database (design.md §2, §7).
    photos_dir = signed_up_client.app.state.photos_dir
    assert (photos_dir.parent / photo.path).is_file()
    assert (photos_dir.parent / photo.thumb_path).is_file()

    # Both are served.
    thumb = signed_up_client.get(f"/photos/{checkin.id}/{photo.id}_thumb.jpg")
    assert thumb.status_code == 200
    assert thumb.headers["content-type"] == "image/jpeg"
    full = signed_up_client.get(f"/photos/{checkin.id}/{photo.id}.jpg")
    assert full.status_code == 200


def test_checkin_multiple_photos(signed_up_client, db, drink, extract_csrf):
    response = signed_up_client.post(
        "/checkins/new",
        data={
            "drink_id": drink.id,
            "csrf_token": extract_csrf(signed_up_client.get("/checkins/new").text),
        },
        files=[
            ("photos", ("a.jpg", _jpeg_bytes(), "image/jpeg")),
            ("photos", ("b.png", _png_bytes(), "image/png")),
        ],
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert db.scalar(select(func.count()).select_from(Photo)) == 2


def test_checkin_photo_wrong_format_preserves_form(signed_up_client, db, drink, extract_csrf):
    response = _log_checkin_with_photos(
        signed_up_client,
        drink,
        extract_csrf,
        files={"photos": ("photo.jpg", b"this is not an image", "image/jpeg")},
        note="keep me",
    )
    assert response.status_code == 200
    assert "valid image" in response.text
    assert "keep me" in response.text  # the form is preserved
    assert db.scalar(select(func.count()).select_from(Checkin)) == 0


def test_checkin_photo_disallowed_format(signed_up_client, db, drink, extract_csrf):
    response = _log_checkin_with_photos(
        signed_up_client,
        drink,
        extract_csrf,
        files={"photos": ("photo.gif", _gif_bytes(), "image/gif")},
    )
    assert response.status_code == 200
    assert "JPEG, PNG, WebP, or HEIC" in response.text
    assert db.scalar(select(func.count()).select_from(Checkin)) == 0


def test_checkin_photo_too_large(signed_up_client, db, drink, extract_csrf):
    response = _log_checkin_with_photos(
        signed_up_client,
        drink,
        extract_csrf,
        files={"photos": ("photo.jpg", b"\x00" * (MAX_PHOTO_BYTES + 1), "image/jpeg")},
    )
    assert response.status_code == 200
    assert "10 MB or smaller" in response.text
    assert db.scalar(select(func.count()).select_from(Checkin)) == 0


# --- serving --------------------------------------------------------------------------


def test_serve_photo_unknown_404s(signed_up_client):
    assert signed_up_client.get("/photos/nope/nope.jpg").status_code == 404


def test_serve_photo_rejects_traversal(signed_up_client, db, drink, extract_csrf):
    _log_checkin_with_photos(
        signed_up_client,
        drink,
        extract_csrf,
        files={"photos": ("photo.jpg", _jpeg_bytes(), "image/jpeg")},
    )
    checkin = db.scalar(select(Checkin))
    # Encoded traversal cannot escape the photos directory.
    response = signed_up_client.get(f"/photos/{checkin.id}/..%2F..%2Fthreebeers.db")
    assert response.status_code == 404


# --- rendering --------------------------------------------------------------------------


def test_photos_render_on_timeline(signed_up_client, db, drink, extract_csrf):
    _log_checkin_with_photos(
        signed_up_client,
        drink,
        extract_csrf,
        files={"photos": ("photo.jpg", _jpeg_bytes(), "image/jpeg")},
    )
    page = signed_up_client.get("/")
    assert 'class="photo-thumb"' in page.text
    assert "/photos/" in page.text


def test_photos_render_on_checkin_detail(signed_up_client, db, drink, extract_csrf):
    _log_checkin_with_photos(
        signed_up_client,
        drink,
        extract_csrf,
        files={"photos": ("photo.jpg", _jpeg_bytes(), "image/jpeg")},
    )
    checkin = db.scalar(select(Checkin))
    page = signed_up_client.get(f"/checkins/{checkin.id}")
    assert 'class="photo-thumb"' in page.text
    assert 'class="lightbox"' in page.text


def test_photos_render_on_drink_detail(signed_up_client, db, drink, extract_csrf):
    _log_checkin_with_photos(
        signed_up_client,
        drink,
        extract_csrf,
        files={"photos": ("photo.jpg", _jpeg_bytes(), "image/jpeg")},
    )
    page = signed_up_client.get(f"/drinks/{drink.id}")
    assert 'class="photo-thumb"' in page.text


# --- removal on delete --------------------------------------------------------------------


def test_checkin_delete_removes_photos(signed_up_client, db, drink, extract_csrf):
    _log_checkin_with_photos(
        signed_up_client,
        drink,
        extract_csrf,
        files={"photos": ("photo.jpg", _jpeg_bytes(), "image/jpeg")},
    )
    checkin = db.scalar(select(Checkin))
    photo = db.scalar(select(Photo))
    # Capture the id before the delete: the row goes away, and an expired
    # instance can no longer be refreshed.
    checkin_id = checkin.id
    photo_id = photo.id
    photos_dir = signed_up_client.app.state.photos_dir
    image_file = photos_dir.parent / photo.path
    thumb_file = photos_dir.parent / photo.thumb_path
    assert image_file.is_file()

    html = signed_up_client.get(f"/checkins/{checkin_id}").text
    response = signed_up_client.post(
        f"/checkins/{checkin_id}/delete",
        data={"csrf_token": extract_csrf(html)},
        follow_redirects=False,
    )
    assert response.status_code == 303

    # The check-in is tombstoned; the photo files and rows are gone — the
    # content is genuinely gone (flows.md: photo lifecycle).
    db.expire_all()
    assert db.get(Checkin, checkin_id).deleted == 1
    assert db.scalar(select(func.count()).select_from(Photo)) == 0
    assert not image_file.exists()
    assert not thumb_file.exists()
    assert signed_up_client.get(f"/photos/{checkin_id}/{photo_id}.jpg").status_code == 404
