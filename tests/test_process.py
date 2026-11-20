from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scansnap"))
from process import classify_auto_page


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
