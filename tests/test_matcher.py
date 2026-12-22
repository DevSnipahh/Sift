"""Offline tests for same-photograph matching, without external services."""
from io import BytesIO
from pathlib import Path
import sys
import unittest

import numpy as np
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from matcher import Matcher, suggest_crop


def pattern(seed, size=(240, 240)):
    rng = np.random.default_rng(seed)
    colors = rng.integers(0, 256, (8, 8, 3), dtype=np.uint8)
    large = Image.fromarray(colors).resize(size, Image.Resampling.BICUBIC)
    fine = rng.integers(0, 256, (35, 40, 3), dtype=np.uint8)
    return Image.blend(large, Image.fromarray(fine).resize(size), 0.3)


def jpg(image, quality=61):
    with BytesIO() as data:
        image.save(data, format="JPEG", quality=quality)
        data.seek(0)
        with Image.open(data) as decoded:
            return decoded.convert("RGB")


class TestMatcher(unittest.TestCase):
    def test_exact_resized_and_unrelated(self):
        source = pattern(14, (370, 215))
        m = Matcher(source)
        exact = m.compare(source.copy())
        self.assertAlmostEqual(exact.score, 100)
        self.assertIsNone(exact.box)
        self.assertGreater(m.compare(jpg(source.resize((148, 86)))).score, 90)
        self.assertLess(m.compare(pattern(99)).score, 70)

    def test_obscured_edges(self):
        ref = pattern(1)
        middle = (48, 48, 192, 192)
        with_border = pattern(7)
        with_border.paste(ref.crop(middle), middle)
        m = Matcher(jpg(with_border))
        candidate = pattern(3, (736, 548))
        candidate.paste(ref.resize((128, 128)), (512, 122))
        result = m.compare(jpg(candidate))
        self.assertEqual(result.method, "Center detail")
        self.assertGreater(result.score, 70)
        x1, y1, x2, y2 = result.box
        self.assertAlmostEqual((x1 + x2) / 2, 576, delta=5)
        self.assertAlmostEqual((y1 + y2) / 2, 186, delta=5)

    def test_small_blurred_tile_inside_large_image(self):
        source = pattern(44)
        tile = source.resize((40, 40)).resize((240, 240), Image.Resampling.NEAREST)
        m = Matcher(jpg(tile.filter(ImageFilter.GaussianBlur(radius=3))))
        large = pattern(5, (1920, 1280))
        wrong = m.compare(large)
        large.paste(source.resize((58, 58)), (913, 261))
        right = m.compare(jpg(large, quality=82))
        self.assertGreater(right.score, wrong.score + 20)
        self.assertGreater(right.score, 70)
        x1, y1, x2, y2 = right.box
        self.assertAlmostEqual((x1 + x2) / 2, 942, delta=5)
        self.assertAlmostEqual((y1 + y2) / 2, 290, delta=5)

    def test_match_bounds_and_input_preservation(self):
        r = pattern(55)
        m = Matcher(r)
        for size in [(24, 24), (25, 8400), (913, 24), (290, 344), (801, 1660)]:
            c = pattern(22, size)
            before = c.tobytes()
            result = m.compare(c)
            self.assertEqual(before, c.tobytes())
            self.assertTrue(0 <= result.score <= 100)
            if result.box:
                x1, y1, x2, y2 = result.box
                self.assertTrue(0 <= x1 < x2 <= size[0])
                self.assertTrue(0 <= y1 < y2 <= size[1])

    def test_uniform_images(self):
        blank = Image.new("RGB", (80, 80), "white")
        m = Matcher(blank)
        self.assertEqual(m.compare(blank).score, 100)
        self.assertLess(m.compare(Image.new("RGB", blank.size, "black")).score, 5)
        self.assertIsNone(suggest_crop(blank))


if __name__ == "__main__":
    unittest.main()
