from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scansnap"))
from process import classify_auto_page, prepare_pages


class ColorClassificationTest(unittest.TestCase):
    def test_color_and_brightness_boundaries(self):
        cases = [
            ((20, 40, 47), "Gray"),     # Channel spread 27
            ((20, 40, 48), "Color"),    # Channel spread 28
            ((12, 32, 45), "Gray"),     # Channel sum 89
            ((12, 33, 45), "Color"),    # Channel sum 90
            ((255, 255, 227), "Color"),
            ((255, 255, 228), "Gray"),
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "page.png"
            for rgb, expected in cases:
                with self.subTest(rgb=rgb):
                    Image.new("RGB", (50, 50), rgb).save(path)
                    self.assertEqual(classify_auto_page(path), expected)

    def test_color_area_threshold_on_black_and_white_page(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "page.png"
            page = Image.new("RGB", (100, 100), "white")
            page.paste("black", (0, 10, 100, 20))
            for pixels, expected in [(9, "Lineart"), (10, "Color")]:
                with self.subTest(pixels=pixels):
                    page.paste("red", (0, 0, pixels, 1))
                    page.save(path)
                    self.assertEqual(classify_auto_page(path), expected)


class PaperWhiteningTest(unittest.TestCase):
    def test_grayscale_texture_is_whitened_and_old_smoothing_settings_are_ignored(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "page.pnm"
            gray = Image.new("L", (40, 40))
            for y in range(gray.height):
                gray.paste(222 + y % 17, (0, y, gray.width, y + 1))
            for x, tone in enumerate([30, 120, 195]):
                gray.paste(tone, (x * 4, 8, x * 4 + 2, 30))
            for mode in ("Gray", "Auto"):
                gray.convert("RGB" if mode == "Auto" else "L").save(path)
                for old in ({}, {"SCAN_SMOOTH_BACKGROUND": "0"}, {"SCAN_REMOVE_BACKGROUND": "0"}):
                    with self.subTest(mode=mode, old=old), patch.dict("os.environ", {
                        "SCAN_MODE": mode, "SCAN_RESOLUTION": "300", **old,
                    }, clear=True):
                        output, = prepare_pages([path], root / "prepared")
                        with Image.open(output) as result:
                            self.assertEqual(result.mode, "L")
                            expected = gray.point(lambda v: 255 if v >= 222 else v)
                            self.assertEqual(result.tobytes(), expected.tobytes())

    def test_texture_and_ink_in_color_profiles(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "page.pnm"
            image = Image.new("RGB", (160, 180))
            for y in range(image.height):
                level = 222 + y % 17
                image.paste((level + 5, level + 2, level), (0, y, image.width, y + 1))
            inks = [(30, 30, 30), (175, 175, 175), (250, 250, 200), (195, 225, 250)]
            for x, ink in enumerate(inks):
                image.paste(ink, (72 + 4 * x, 80, 76 + 4 * x, 100))
            image.save(path)
            for mode in ("Color", "Auto"):
                with self.subTest(mode=mode), patch.dict("os.environ", {
                    "SCAN_MODE": mode, "SCAN_RESOLUTION": "200",
                }):
                    output, = prepare_pages([path], root / "prepared")
                    with Image.open(output) as result:
                        self.assertEqual(result.mode, "RGB")
                        self.assertEqual(set(result.getdata()), {(255, 255, 255), *inks})
                        self.assertAlmostEqual(result.info["dpi"][0], 200, places=1)
                        if mode == "Color":
                            self.assertEqual(result.size, image.size)
                        else:
                            self.assertLess(result.width, image.width)
