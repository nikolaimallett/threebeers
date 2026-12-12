"""Photo upload processing (design.md §2, flows.md: photo lifecycle).

Uploads are accepted as JPEG/PNG/WebP/HEIC and validated by content, not by
the declared content type: the image is opened and loaded, the format is
checked against the allowlist, EXIF orientation is applied and the EXIF
dropped (only the transcoded JPEG is kept), and a ~500px thumbnail is made.
The original is discarded.
"""

import io
from dataclasses import dataclass

from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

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
