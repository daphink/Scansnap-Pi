import io
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scansnap"))
from process import prepare_pages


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
                            self.assertEqual(result.size, page.size)
                            self.assertEqual(gray.crop((0, 0, 400, 100)).getextrema(), (255, 255))
                            self.assertLess(gray.getpixel((200, 183)), 40)
                            if mode != "Gray":
                                red, green, blue = result.getpixel((170, 235))
                                self.assertGreater(red, 180)
                                self.assertLess(max(green, blue), 80)


class SliverPageTest(unittest.TestCase):
    """The backend's crop leaves slivers of a few pixels for blank back sides (job I5vQIQ: 3 x 1763 px)."""

    def test_sliver_is_dropped_as_blank_and_the_next_page_is_kept(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            sliver, sheet = root / "p0001.pnm", root / "p0002.pnm"
            Image.new("RGB", (3, 1763), (226, 226, 226)).save(sliver)
            PaperSmoothingTest.grained_page().save(sheet)
            with patch.dict("os.environ", {"SCAN_MODE": "Auto", "SCAN_RESOLUTION": "300"}, clear=True), \
                    patch("sys.stdout", new_callable=io.StringIO) as log:
                prepared = prepare_pages([sliver, sheet], root / "prepared")
            self.assertEqual(len(prepared), 1)
            self.assertRegex(log.getvalue(), r"(?m)^Dropped blank page 1\b")
            self.assertNotRegex(log.getvalue(), r"(?m)^Dropped blank page 2\b")

    def test_sliver_is_prepared_when_blank_pages_are_kept(self):
        # The edge bands of the line shading fit within a page only a few pixels high or wide.
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for size in ((3, 1763), (1763, 3), (5, 4)):
                path = root / "page.pnm"
                Image.new("RGB", size, (226, 226, 226)).save(path)
                with self.subTest(size=size), patch.dict(
                    "os.environ", {"SCAN_MODE": "Auto", "SCAN_RESOLUTION": "300", "BLANK_STDDEV": "0"}, clear=True
                ):
                    output, = prepare_pages([path], root / "prepared")
                    with Image.open(output) as result:
                        self.assertEqual(result.size, size)
