"""Photo upload processing (design.md §2, flows.md: photo lifecycle).

Uploads are accepted as JPEG/PNG/WebP/HEIC and validated by content, not by
the declared content type: the image is opened and loaded, the format is
checked against the allowlist, EXIF orientation is applied and the EXIF
dropped (only the transcoded JPEG is kept), and a ~500px thumbnail is made.
The original is discarded.
"""

import io
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps
from pillow_heif import register_heif_opener
from sqlalchemy.orm import Session

from app.models import Checkin, Photo
from app.util import utcnow_iso

# The Pillow plugin for HEIC/HEIF openers (design.md §2).
register_heif_opener()

# flows.md: 10 MB per photo, ~500px thumbnails.
MAX_PHOTO_BYTES = 10 * 1024 * 1024
THUMB_PX = 500

# flows.md photo lifecycle: JPEG/PNG/WebP + HEIC. HEIC/HEIF images open as
# format "HEIF" (pillow-heif).
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "HEIF"}

# Recorded decision: flows.md sets no JPEG quality; 85 is the common
# quality/size sweet spot for phone photos.
JPEG_QUALITY = 85

_WRONG_FORMAT = "That photo isn't a valid image."
_WRONG_TYPE = "Photos must be JPEG, PNG, WebP, or HEIC."
_TOO_LARGE = "Photos must be 10 MB or smaller."


@dataclass(frozen=True)
class ProcessedPhoto:
    image_bytes: bytes  # the transcoded JPEG, EXIF stripped
    thumb_bytes: bytes  # the ~500px thumbnail
    width: int  # full-size dimensions, post-orientation
    height: int


class PhotoError(ValueError):
    """An upload the server will not store; the message is user-facing."""


def process_photo(data: bytes) -> ProcessedPhoto:
    """Validate and transcode one upload. Raises PhotoError with a
    user-facing message when the upload is too large, not an accepted
    image format, or not a readable image."""
    if len(data) > MAX_PHOTO_BYTES:
        raise PhotoError(_TOO_LARGE)
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception as exc:  # unreadable/corrupt image data
        raise PhotoError(_WRONG_FORMAT) from exc
    if image.format not in ALLOWED_FORMATS:
        raise PhotoError(_WRONG_TYPE)

    # Apply the EXIF orientation, then drop the EXIF entirely: saving
    # without an exif argument keeps the metadata out of the output.
    image = ImageOps.exif_transpose(image)
    if image.mode in ("RGBA", "LA", "P"):
        # JPEG has no alpha: composite onto white.
        image = image.convert("RGBA")
        background = Image.new("RGBA", image.size, (255, 255, 255, 255))
        image = Image.alpha_composite(background, image).convert("RGB")
    elif image.mode != "RGB":
        image = image.convert("RGB")

    width, height = image.size
    image_buf = io.BytesIO()
    image.save(image_buf, format="JPEG", quality=JPEG_QUALITY)

    thumb = image.copy()
    thumb.thumbnail((THUMB_PX, THUMB_PX))
    thumb_buf = io.BytesIO()
    thumb.save(thumb_buf, format="JPEG", quality=JPEG_QUALITY)

    return ProcessedPhoto(
        image_bytes=image_buf.getvalue(),
        thumb_bytes=thumb_buf.getvalue(),
        width=width,
        height=height,
    )


async def read_upload_capped(upload, limit: int = MAX_PHOTO_BYTES) -> bytes:
    """Read an upload in chunks, refusing anything past ``limit`` before it is
    fully buffered. Starlette's UploadFile carries no size attribute, so the
    cap has to be enforced while reading — an oversized upload must not be
    pulled whole into memory first."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise PhotoError(_TOO_LARGE)
        chunks.append(chunk)
    return b"".join(chunks)


def store_photo(
    db: Session,
    photos_dir: Path,
    checkin: Checkin,
    photo_id: str,
    processed: ProcessedPhoto,
) -> Photo:
    """Write one transcoded photo + thumbnail to the volume and add its row;
    the caller commits. A client-supplied photo_id is only as trusted as its
    shape, so the resolved targets are checked to stay inside the photos
    directory before a byte is written (design.md §4: ids are UUIDs)."""
    directory = photos_dir / checkin.id
    directory.mkdir(parents=True, exist_ok=True)
    image_path = directory / f"{photo_id}.jpg"
    thumb_path = directory / f"{photo_id}_thumb.jpg"
    root = photos_dir.resolve()
    for target in (image_path, thumb_path):
        if not target.resolve().is_relative_to(root):
            raise PhotoError("That photo id is not valid.")
    image_path.write_bytes(processed.image_bytes)
    thumb_path.write_bytes(processed.thumb_bytes)
    photo = Photo(
        id=photo_id,
        checkin_id=checkin.id,
        path=f"photos/{checkin.id}/{photo_id}.jpg",
        thumb_path=f"photos/{checkin.id}/{photo_id}_thumb.jpg",
        width=processed.width,
        height=processed.height,
        created_at=utcnow_iso(),
    )
    db.add(photo)
    return photo
