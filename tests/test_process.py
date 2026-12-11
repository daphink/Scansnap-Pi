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


class PaperSmoothingTest(unittest.TestCase):
    """Paper smoothing is always applied to color and grayscale Page images (#18)."""

    @staticmethod
    def grained_page() -> Image.Image:
        page = Image.new("RGB", (400, 400))
        for y in range(page.height):
            level = 222 + y % 17
            page.paste((level + 5, level + 2, level), (0, y, page.width, y + 1))
        page.paste((20, 20, 20), (150, 180, 250, 186))
        page.paste((200, 30, 40), (150, 220, 190, 250))
        return page

    def test_paper_becomes_white_and_ink_stays_in_every_profile_even_with_old_toggles(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "page.pnm"
            page = self.grained_page()
            for mode in ("Gray", "Color", "Auto"):
                (page.convert("L") if mode == "Gray" else page).save(path)
                for settings in ({}, {"SCAN_SMOOTH_BACKGROUND": "0"}, {"SCAN_REMOVE_BACKGROUND": "0"}):
                    with self.subTest(mode=mode, settings=settings), patch.dict(
                        "os.environ", {"SCAN_MODE": mode, "SCAN_RESOLUTION": "200", **settings}, clear=True
                    ):
                        output, = prepare_pages([path], root / "prepared")
                        with Image.open(output) as result:
                            self.assertEqual(result.mode, "L" if mode == "Gray" else "RGB")
                            self.assertAlmostEqual(result.info["dpi"][0], 200, places=1)
                            gray = result.convert("L")
                            if mode == "Auto":
                                self.assertLess(result.width, page.width)
                            else:
                                self.assertEqual(result.size, page.size)
                                self.assertEqual(gray.crop((0, 0, 400, 100)).getextrema(), (255, 255))
                                self.assertLess(gray.getpixel((200, 183)), 40)
                                if mode == "Color":
                                    red, green, blue = result.getpixel((170, 235))
                                    self.assertGreater(red, 180)
                                    self.assertLess(max(green, blue), 80)
