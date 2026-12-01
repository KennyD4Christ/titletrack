"""Validating and cleaning an uploaded site-plan image. Pure: no database, no request, no settings writes.

The file is untrusted. Nothing the browser says about it (its name, its Content-Type) is used to decide what it is.
Pillow identifies the format from the bytes, restricted to PNG and JPEG (a phone's JPEG with extra pictures,
"MPO", is read as the JPEG it contains). The checks run in this order so that the expensive step, decoding, only
ever happens to an image that has already passed every cheap one:

  1. size in bytes                       (before Pillow sees anything)
  2. format, from the file's own header  (PNG, JPEG; GIF, WEBP, BMP and the rest are refused)
  3. animation                           (an animated PNG is refused)
  4. width, height and pixel count       (read from the header: nothing has been decoded yet)
  5. colour mode
  6. decode                              (a truncated or damaged file fails here)
  7. EXIF orientation applied, transparency flattened onto white, metadata dropped by re-encoding in the SAME
     format (a PNG stays a PNG, a JPEG a JPEG), then the size of the result is checked again.

Memory: the decode, rotate and re-encode of a 12-megapixel image adds roughly 95 MB (measured on Python 3.10,
3.12 and 3.14 with Pillow 12.3.0). Copies are avoided where they can be: the image is rotated only when its EXIF
orientation says so, and converted only when its mode needs it. Call this OUTSIDE any database transaction.
"""
import hashlib
import io
from dataclasses import dataclass

from django.conf import settings
from PIL import Image, ImageOps, UnidentifiedImageError

PNG = "image/png"
JPEG = "image/jpeg"

# Formats Pillow may try. MPO is a JPEG that carries extra pictures; Pillow reports it as "MPO" even when only
# PNG and JPEG are allowed, so it is accepted below and treated as the JPEG it is (first picture only).
_PLUGINS = ["PNG", "JPEG"]
_ACCEPTED_FORMATS = {"PNG": PNG, "JPEG": JPEG, "MPO": JPEG}
_ACCEPTED_MODES = {"1", "L", "LA", "P", "RGB", "RGBA"}
_ORIENTATION_TAG = 0x0112

DEFAULT_MAX_UPLOAD_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_PIXELS = 12_000_000
DEFAULT_MAX_DIMENSION = 6000
DEFAULT_MIN_DIMENSION = 300


class ImageRejected(ValueError):
    """The upload cannot be used. The message says why, in words a manager can act on (the API answers 400)."""


@dataclass(frozen=True)
class ProcessedImage:
    data: bytes                 # the cleaned, re-encoded bytes: what is stored and served
    content_type: str           # "image/png" or "image/jpeg"
    width: int                  # after any EXIF rotation
    height: int
    byte_size: int
    sha256: str                 # of `data`
    source_format: str          # what the upload was ("PNG", "JPEG" or "MPO"), for the audit record


def max_upload_bytes():
    return int(getattr(settings, "SITE_PLAN_MAX_UPLOAD_BYTES", DEFAULT_MAX_UPLOAD_BYTES))


def max_pixels():
    return int(getattr(settings, "SITE_PLAN_MAX_PIXELS", DEFAULT_MAX_PIXELS))


def max_dimension():
    return int(getattr(settings, "SITE_PLAN_MAX_DIMENSION", DEFAULT_MAX_DIMENSION))


def min_dimension():
    return int(getattr(settings, "SITE_PLAN_MIN_DIMENSION", DEFAULT_MIN_DIMENSION))


def _megabytes(count):
    return f"{count / (1024 * 1024):.1f} MB"


def process_upload(data):
    """Validate `data` (the uploaded bytes) and return the cleaned image. Raises ImageRejected."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ImageRejected("The file is empty.")
    if len(data) > max_upload_bytes():
        raise ImageRejected(
            f"The image is {_megabytes(len(data))}, which is over the {_megabytes(max_upload_bytes())} limit. "
            "Export it at a lower resolution and upload it again.")

    try:
        image = Image.open(io.BytesIO(bytes(data)), formats=_PLUGINS)
    except Image.DecompressionBombError:
        raise ImageRejected("The image has far too many pixels. "
                            f"The limit is {max_pixels():,} pixels in total.") from None
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
        raise ImageRejected("The file is not a PNG or JPEG image.") from None

    source_format = image.format
    if source_format not in _ACCEPTED_FORMATS:
        raise ImageRejected("Only PNG and JPEG images can be used.")
    content_type = _ACCEPTED_FORMATS[source_format]
    if source_format == "PNG" and (getattr(image, "is_animated", False) or getattr(image, "n_frames", 1) > 1):
        raise ImageRejected("Animated images cannot be used. Upload a still PNG or JPEG.")

    # Everything from here until image.load() reads only the file's header.
    width, height = image.size
    if min(width, height) < min_dimension():
        raise ImageRejected(f"The image is {width} x {height} pixels. Each side must be at least "
                            f"{min_dimension()} pixels.")
    if max(width, height) > max_dimension():
        raise ImageRejected(f"The image is {width} x {height} pixels. The longest side can be at most "
                            f"{max_dimension():,} pixels.")
    if width * height > max_pixels():
        raise ImageRejected(f"The image is {width} x {height} pixels ({width * height:,} in total). "
                            f"The limit is {max_pixels():,} pixels.")
    if image.mode not in _ACCEPTED_MODES:
        raise ImageRejected(f"The image uses a colour mode that is not supported ({image.mode}). "
                            "Save it as a standard 8-bit RGB or greyscale PNG or JPEG.")

    try:
        image.load()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise ImageRejected("The image file is damaged or incomplete.") from None

    # Rotate only when the file asks for it: exif_transpose copies the whole image.
    if image.getexif().get(_ORIENTATION_TAG, 1) != 1:
        image = ImageOps.exif_transpose(image)
    image = _flattened(image)

    out = io.BytesIO()
    if content_type == PNG:
        image.save(out, "PNG", compress_level=6)         # no optimize pass: it costs CPU for little gain
    else:
        image.save(out, "JPEG", quality=90)
    cleaned = out.getvalue()
    if len(cleaned) > max_upload_bytes():
        raise ImageRejected(
            f"After cleaning, the image is {_megabytes(len(cleaned))}, over the {_megabytes(max_upload_bytes())} "
            "limit. Export it at a lower resolution and upload it again.")

    return ProcessedImage(
        data=cleaned, content_type=content_type, width=image.width, height=image.height,
        byte_size=len(cleaned), sha256=hashlib.sha256(cleaned).hexdigest(), source_format=source_format)


def _flattened(image):
    """The image as plain greyscale ("L") or RGB, transparency painted over white (a printed plan has a white
    page behind it). A mode that is already "L" or "RGB" is returned as it is, with no copy."""
    mode = image.mode
    has_transparency = mode in ("RGBA", "LA") or (mode == "P" and "transparency" in image.info)
    if has_transparency:
        rgba = image.convert("RGBA")
        page = Image.new("RGB", rgba.size, (255, 255, 255))
        page.paste(rgba, mask=rgba.getchannel("A"))
        return page
    if mode == "1":
        return image.convert("L")
    if mode == "P":
        return image.convert("RGB")
    return image
