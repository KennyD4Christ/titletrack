"""The site-plan image pipeline (tracker/site_plan_images.py). No database: every test builds its image in memory."""
import io
import struct
import zlib
from unittest import mock

from django.test import SimpleTestCase, override_settings
from PIL import Image, ImageFile

from . import site_plan_images as images
from .site_plan_samples import make_jpeg, make_png


def opened(processed):
    return Image.open(io.BytesIO(processed.data))


def encode(image, fmt, **kwargs):
    out = io.BytesIO()
    image.save(out, fmt, **kwargs)
    return out.getvalue()


class AcceptedImageTests(SimpleTestCase):
    def test_png_stays_png(self):
        result = images.process_upload(make_png(400, 300))
        self.assertEqual((result.content_type, result.width, result.height), ("image/png", 400, 300))
        self.assertEqual(result.source_format, "PNG")
        self.assertEqual(opened(result).format, "PNG")
        self.assertEqual(result.byte_size, len(result.data))

    def test_jpeg_stays_jpeg(self):
        result = images.process_upload(make_jpeg(400, 300))
        self.assertEqual((result.content_type, result.width, result.height), ("image/jpeg", 400, 300))
        self.assertEqual(opened(result).format, "JPEG")

    def test_the_hash_is_of_the_stored_bytes_and_repeatable(self):
        upload = make_png(400, 300)
        first, second = images.process_upload(upload), images.process_upload(upload)
        import hashlib
        self.assertEqual(first.sha256, hashlib.sha256(first.data).hexdigest())
        self.assertEqual(first.sha256, second.sha256)
        self.assertNotEqual(first.sha256, images.process_upload(make_png(400, 300, tag=2)).sha256)

    def test_a_phone_jpeg_with_extra_pictures_is_read_as_the_jpeg_it_contains(self):
        first, extra = Image.new("RGB", (400, 300), "red"), Image.new("RGB", (400, 300), "blue")
        mpo = encode(first, "MPO", save_all=True, append_images=[extra])
        self.assertEqual(Image.open(io.BytesIO(mpo), formats=["PNG", "JPEG"]).format, "MPO")   # the premise
        result = images.process_upload(mpo)
        self.assertEqual((result.content_type, result.source_format), ("image/jpeg", "MPO"))
        self.assertEqual(opened(result).format, "JPEG")
        self.assertEqual(getattr(opened(result), "n_frames", 1), 1)


class RejectedFileTests(SimpleTestCase):
    def assertRejected(self, data, fragment=""):
        with self.assertRaises(images.ImageRejected) as caught:
            images.process_upload(data)
        self.assertIn(fragment, str(caught.exception))
        return caught.exception

    def test_it_is_a_value_error_so_the_api_can_answer_400(self):
        self.assertTrue(issubclass(images.ImageRejected, ValueError))

    def test_empty_and_non_bytes(self):
        self.assertRejected(b"", "empty")
        self.assertRejected(None, "empty")

    def test_formats_other_than_png_and_jpeg(self):
        sample = Image.new("RGB", (400, 300), "white")
        for fmt in ("GIF", "WEBP", "BMP", "TIFF"):
            with self.subTest(fmt=fmt):
                self.assertRejected(encode(sample, fmt), "not a PNG or JPEG")
        self.assertRejected(b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", "not a PNG")
        self.assertRejected(b"%PDF-1.4 not an image", "not a PNG")
        self.assertRejected(bytes(range(256)) * 40, "not a PNG")

    def test_size_limit_and_its_boundary(self):
        upload = make_png(400, 300)
        with override_settings(SITE_PLAN_MAX_UPLOAD_BYTES=len(upload)):
            images.process_upload(upload)                                         # exactly at the limit: accepted
        with override_settings(SITE_PLAN_MAX_UPLOAD_BYTES=len(upload) - 1):
            self.assertRejected(upload, "over the")

    def test_a_truncated_file(self):
        for name, upload in (("png", make_png(400, 300)), ("jpeg", make_jpeg(400, 300))):
            with self.subTest(name):
                self.assertRejected(upload[: len(upload) // 2])

    def test_an_animated_png(self):
        frames = [Image.new("RGB", (400, 300), colour) for colour in ("red", "green")]
        self.assertRejected(encode(frames[0], "PNG", save_all=True, append_images=frames[1:]), "Animated")

    def test_the_colour_modes_that_are_not_supported(self):
        self.assertRejected(encode(Image.new("I;16", (400, 300)), "PNG"), "colour mode")
        self.assertRejected(encode(Image.new("CMYK", (400, 300)), "JPEG"), "colour mode")


@override_settings(SITE_PLAN_MAX_DIMENSION=500, SITE_PLAN_MAX_PIXELS=100_000, SITE_PLAN_MIN_DIMENSION=50)
class LimitTests(SimpleTestCase):
    def test_each_limit_at_its_boundary(self):
        for width, height, ok in ((500, 200, True),      # longest side and total pixels exactly at the limit
                                  (500, 201, False),     # one row over the pixel limit
                                  (501, 100, False),     # one column over the longest side
                                  (50, 50, True),        # shortest side exactly at the minimum
                                  (49, 100, False)):     # one under
            with self.subTest(size=(width, height)):
                upload = make_png(width, height)
                if ok:
                    self.assertEqual(images.process_upload(upload).width, width)
                else:
                    with self.assertRaises(images.ImageRejected):
                        images.process_upload(upload)

    def test_the_size_is_judged_from_the_header_before_anything_is_decoded(self):
        upload = make_png(501, 100)
        with mock.patch.object(ImageFile.ImageFile, "load", side_effect=AssertionError("decoded")):
            with self.assertRaises(images.ImageRejected):
                images.process_upload(upload)


class DecompressionBombTests(SimpleTestCase):
    def test_a_small_file_that_claims_a_huge_image_is_refused_without_decoding_it(self):
        big = Image.new("1", (20000, 20000), 0)                    # 400 million pixels, a few KB as a PNG
        upload = encode(big, "PNG")
        del big
        self.assertLess(len(upload), images.max_upload_bytes())
        with mock.patch.object(ImageFile.ImageFile, "load", side_effect=AssertionError("decoded")):
            with self.assertRaises(images.ImageRejected):
                images.process_upload(upload)

    def test_a_header_that_claims_more_than_pillows_own_limit(self):
        def chunk(kind, body):
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        header = struct.pack(">IIBBBBB", 100000, 100000, 1, 0, 0, 0, 0)
        upload = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b""))
                  + chunk(b"IEND", b""))
        with self.assertRaises(images.ImageRejected) as caught:
            images.process_upload(upload)
        self.assertIn("too many pixels", str(caught.exception))


class CleaningTests(SimpleTestCase):
    def test_exif_rotation_is_applied_and_metadata_is_gone(self):
        exif = Image.Exif()
        exif[0x0112] = 6                                          # rotate 270 degrees to display
        exif[0x010F] = "SecretCameraMaker"
        exif.get_ifd(0x8825)[2] = (6.0, 27.0, 0.0)                # a GPS latitude
        upload = make_jpeg(400, 300, exif=exif)
        self.assertIn(b"SecretCameraMaker", upload)               # the premise: the upload carries it
        result = images.process_upload(upload)
        self.assertEqual((result.width, result.height), (300, 400))            # rotated, and recorded as such
        self.assertEqual(dict(opened(result).getexif()), {})
        self.assertNotIn(b"SecretCameraMaker", result.data)
        self.assertNotIn(b"Exif", result.data)

    def test_png_text_chunks_are_dropped(self):
        from PIL.PngImagePlugin import PngInfo
        info = PngInfo()
        info.add_text("Author", "SecretPerson")
        out = io.BytesIO()
        Image.new("RGB", (400, 300), "white").save(out, "PNG", pnginfo=info)
        self.assertIn(b"SecretPerson", out.getvalue())
        result = images.process_upload(out.getvalue())
        self.assertNotIn(b"SecretPerson", result.data)
        self.assertEqual(opened(result).text, {})

    def test_data_appended_after_the_image_is_dropped(self):
        trailer = b"PK\x03\x04 hidden archive"
        for upload in (make_png(400, 300) + trailer, make_jpeg(400, 300) + trailer):
            with self.subTest(upload[:4]):
                self.assertNotIn(trailer, images.process_upload(upload).data)

    def test_transparency_is_flattened_onto_white(self):
        transparent = Image.new("RGBA", (400, 300), (255, 0, 0, 0))
        transparent.putpixel((10, 10), (0, 0, 255, 255))
        result = images.process_upload(encode(transparent, "PNG"))
        picture = opened(result)
        self.assertEqual(picture.mode, "RGB")
        self.assertEqual(picture.getpixel((200, 150)), (255, 255, 255))        # transparent -> white page
        self.assertEqual(picture.getpixel((10, 10)), (0, 0, 255))              # opaque pixel kept

    def test_palette_png_with_transparency_is_flattened_too(self):
        palette = Image.new("P", (400, 300), 0)                    # every pixel is palette entry 0
        palette.putpalette([255, 0, 0] + [0, 0, 0] * 255)           # entry 0 is red ...
        out = io.BytesIO()
        palette.save(out, "PNG", transparency=0)                    # ... but marked fully transparent
        picture = opened(images.process_upload(out.getvalue()))
        self.assertEqual(picture.mode, "RGB")
        self.assertEqual(picture.getpixel((200, 150)), (255, 255, 255))

    def test_modes_are_normalised(self):
        for mode, expected in (("L", "L"), ("1", "L"), ("P", "RGB"), ("LA", "RGB"), ("RGB", "RGB")):
            with self.subTest(mode=mode):
                result = images.process_upload(make_png(400, 300, mode=mode))
                self.assertEqual(opened(result).mode, expected)

    def test_a_cleaned_image_that_is_over_the_limit_is_refused(self):
        import os
        noise = Image.frombytes("RGB", (300, 300), os.urandom(300 * 300 * 3))
        small = encode(noise, "JPEG", quality=30)
        with override_settings(SITE_PLAN_MAX_UPLOAD_BYTES=10_000_000):
            cleaned = images.process_upload(small).byte_size
        self.assertGreater(cleaned, len(small))                                # re-encoding at 90 grew it
        with override_settings(SITE_PLAN_MAX_UPLOAD_BYTES=(len(small) + cleaned) // 2):
            with self.assertRaises(images.ImageRejected) as caught:
                images.process_upload(small)
        self.assertIn("After cleaning", str(caught.exception))


class SettingsTests(SimpleTestCase):
    def test_defaults(self):
        self.assertEqual(images.DEFAULT_MAX_UPLOAD_BYTES, 5 * 1024 * 1024)
        self.assertEqual(images.DEFAULT_MAX_PIXELS, 12_000_000)
        self.assertEqual(images.DEFAULT_MAX_DIMENSION, 6000)
        self.assertEqual(images.DEFAULT_MIN_DIMENSION, 300)
