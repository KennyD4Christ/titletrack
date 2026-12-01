"""Small generated images for the site-plan tests (not a test module, and nothing in the app imports it)."""
import io

from PIL import Image, ImageDraw


def _drawing(width, height, tag):
    """A plan-like picture. Different `tag`s give different pictures, so different hashes."""
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    colour = ((37 * tag) % 256, (91 * tag + 40) % 256, (173 * tag + 90) % 256)
    inset = max(1, min(width, height) // 12)
    for step in range(1, 6):
        left, top = step * inset, step * inset
        right, bottom = width - 1 - step * inset, height - 1 - step * inset
        if right > left and bottom > top:
            draw.rectangle([left, top, right, bottom], outline=colour, width=2)
    draw.text((4, 4), f"{tag}", fill=(0, 0, 0))
    return image


def make_png(width=400, height=300, tag=1, mode="RGB"):
    image = _drawing(width, height, tag)
    if mode != "RGB":
        image = image.convert(mode)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def make_jpeg(width=400, height=300, tag=1, exif=None, quality=92):
    out = io.BytesIO()
    kwargs = {"exif": exif} if exif is not None else {}
    _drawing(width, height, tag).save(out, "JPEG", quality=quality, **kwargs)
    return out.getvalue()
