"""Offline format and validation checks for the local web app."""
import gzip
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import importlib.util

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import media_files as media


def encode(im, fmt, **kwargs):
    fp = io.BytesIO()
    im.save(fp, fmt, **kwargs)
    return fp


def vector(contents, attrs='viewBox="0 0 64 32"'):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" {attrs}>'
            f'{contents}</svg>').encode()


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.im = Image.new("RGB", (64, 64), "orange")

    def test_roundtrip(self):
        for fmt in ("JPEG", "PNG", "GIF", "WEBP", "AVIF", "BMP", "TIFF", "ICO",
                    "JPEG2000", "ICNS", "DIB", "PCX", "TGA", "QOI", "PPM", "DDS", "SGI"):
            with self.subTest(format=fmt):
                decoded, ext = media.decode(encode(self.im, fmt))
                self.assertEqual(decoded.mode, "RGB")
                self.assertEqual(ext, media.FORMATS[fmt])
                self.assertGreater(decoded.getpixel((4, 4))[0], 190)

    @unittest.skipUnless("HEIF" in Image.SAVE, "requires pillow-heif")
    def test_heif(self):
        im, ext = media.decode(encode(self.im, "HEIF"))
        self.assertEqual((im.size, im.mode, ext), ((64, 64), "RGB", "heic"))

    @unittest.skipUnless("JXL" in Image.SAVE, "requires pillow-jxl-plugin")
    def test_jpeg_xl(self):
        im, ext = media.decode(encode(self.im, "JXL"))
        self.assertEqual((im.size, im.mode, ext), ((64, 64), "RGB", "jxl"))

    def test_path_detection_and_exif(self):
        orientation = Image.Exif()
        orientation[274] = 6
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "misleading.bin"
            self.im.resize((48, 96)).save(path, "JPEG", exif=orientation)
            im, ext = media.decode(path)
        self.assertEqual(im.size, (96, 48))
        self.assertEqual(ext, "jpg")

    def test_transparency_and_animated_first_frame(self):
        rgba = Image.new("RGBA", (30, 30), (100, 0, 0, 0))
        rgba.putpixel((1, 1), (255, 0, 0, 128))
        im, _ = media.decode(encode(rgba, "PNG"))
        self.assertEqual(im.getpixel((0, 0)), (255, 255, 255))
        self.assertEqual(im.getpixel((1, 1)), (255, 127, 127))
        gif = encode(self.im, "GIF", save_all=True,
                     append_images=[Image.new("RGB", self.im.size, "black")])
        first, ext = media.decode(gif)
        self.assertEqual(first.getpixel((1, 1)), (255, 165, 0))
        self.assertEqual(ext, "gif")

    def test_previews_preserve_input(self):
        source = self.im.resize((1450, 510))
        preview = media.thumbnail(source)
        with Image.open(io.BytesIO(preview)) as im:
            self.assertEqual(im.format, "JPEG")
            self.assertEqual(im.mode, "RGB")
            self.assertEqual(im.width, 420)
            self.assertLessEqual(im.height, 300)
        self.assertEqual(source.size, (1450, 510))

    def test_bounds_and_unsupported(self):
        media.validate_reference(self.im.resize((24, 24)))
        with self.assertRaises(ValueError):
            media.validate_reference(self.im.resize((23, 24)))
        with mock.patch.object(media, "MAX_PIXELS", 1024):
            with self.assertRaises(ValueError):
                media.decode(encode(self.im, "PNG"))
            with self.assertRaises(ValueError):
                media.validate_reference(self.im)
        for contents in (b"<html>not an image</html>", b"", b"%PDF-1.6", b"<svgx/>"):
            with self.subTest(data=contents), self.assertRaises(ValueError):
                media.decode(io.BytesIO(contents))

    @unittest.skipUnless(importlib.util.find_spec("resvg_py"), "requires resvg-py")
    def test_svg_and_compressed_svg(self):
        graphic = vector("""
            <defs><linearGradient id="tint">
              <stop offset="0" stop-color="#f00"/><stop offset="1" stop-color="#00f"/>
            </linearGradient></defs>
            <rect width="64" height="32" fill="url(#tint)"/>
        """)
        for original, suffix in ((graphic, "svg"), (gzip.compress(graphic), "svgz")):
            im, ext = media.decode(io.BytesIO(original))
            self.assertEqual(ext, suffix)
            self.assertEqual(im.size, (64, 32))
            self.assertGreater(im.getpixel((4, 4))[0], 200)
            self.assertGreater(im.getpixel((60, 4))[2], 200)

    def test_svg_restricted_to_standalone_artwork(self):

        bad = [
            vector('<image href="https://invalid.example/photo.png"/>'),
            vector('<image href="file:///not-an-image"/>'),
            vector('<script></script>'),
            vector('<path onclick="test()"/>'),
            vector('<foreignObject><p>HTML</p></foreignObject>'),
            vector('<style>@import "x";</style>'),
            vector('<path fill="url(other.svg#color)"/>'),
            vector('<path style="fill:URL(https://invalid.example)"/>'),
            vector('<text style="font:12px serif">No font loading</text>'),
            b'<!DOCTYPE svg>' + vector(""),
            b'<?xml-stylesheet href="file:///image"?>' + vector(""),
            vector('<g>' * 43 + '</g>' * 43),
            vector('', 'width="12000" height="4000"'),
            gzip.compress(vector('<script></script>')),
            gzip.compress(b' ' * (1024 * 1024 + 128)),
        ]
        with mock.patch.dict(sys.modules, {"resvg_py": mock.MagicMock()}):
            for idx, data in enumerate(bad):
                with self.subTest(case=idx), self.assertRaises(ValueError):
                    media.decode(io.BytesIO(data))
            sys.modules["resvg_py"].svg_to_bytes.assert_not_called()


if __name__ == "__main__":
    unittest.main()
