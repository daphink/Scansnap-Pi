"""Storage level: JPEG quality per level, unchanged resolution, lossless bilevel pages.

Worker tests on synthetic raw pages (seam 1). They run in the built image through
tests/docker-smoke.sh and skip locally without the OCR tools.
"""
from __future__ import annotations

import unittest

from pipeline import PipelineTestCase, RawPage, add_mark, as_captured, blank_sheet, body_lines, photo, text_page

# Storage level -> expected libjpeg quality range of color and grayscale Page images.
JPEG_QUALITY = {"compact": (67, 73), "balanced": (82, 88), "maximum": (92, 98)}


def picture_page():
    return photo(text_page(body_lines(8)), (30, 120, 180, 250))


def solid_black_page():
    """Solid black bars on white paper: clearly printed, high-contrast content."""
    page = RawPage(blank_sheet())
    for row in range(5):
        page = add_mark(page, (25, 30 + row * 45, 185 - row * 20, 50 + row * 45))
    return page


class StorageLevelTest(PipelineTestCase):
    def test_jpeg_quality_follows_the_storage_level_at_unchanged_resolution(self):
        for mode, page_mode in (("Color", "color"), ("Gray", "gray")):
            sizes = {}
            for level, quality in JPEG_QUALITY.items():
                with self.subTest(mode=mode, level=level):
                    pages = [as_captured(text_page(body_lines()), mode), as_captured(picture_page(), mode)]
                    result = self.run_worker(pages, SCAN_MODE=mode, SCAN_STORAGE_LEVEL=level)
                    self.assertPageCount(result, 2)
                    for page in result.pages:
                        self.assertPageImage(page, encoding="jpeg", page_mode=page_mode, jpeg_quality=quality)
                        self.assertPageSizeMm(page, (210, 297))
                    sizes[level] = [(page.page_image.width, page.page_image.height) for page in result.pages]
            self.assertEqual(sizes["compact"], sizes["balanced"], mode)
            self.assertEqual(sizes["maximum"], sizes["balanced"], mode)

    def test_jobs_without_a_storage_level_use_balanced(self):
        result = self.run_worker([as_captured(picture_page(), "Color")], SCAN_MODE="Color")
        self.assertPageImage(result.pages[0], encoding="jpeg", jpeg_quality=JPEG_QUALITY["balanced"])

    def test_old_paper_smoothing_settings_are_ignored(self):
        result = self.run_worker([as_captured(picture_page(), "Gray")], SCAN_MODE="Gray",
                                 SCAN_STORAGE_LEVEL="compact", SCAN_SMOOTH_BACKGROUND="0")
        self.assertPageImage(result.pages[0], encoding="jpeg", jpeg_quality=JPEG_QUALITY["compact"])
        self.assertPageSizeMm(result.pages[0], (210, 297))

    def test_bilevel_pages_are_lossless_jbig2_in_every_level(self):
        self.requireTools("jbig2")
        for level in JPEG_QUALITY:
            with self.subTest(level=level):
                page = as_captured(text_page(body_lines()), "Lineart")
                result = self.run_worker([page], SCAN_MODE="Lineart", SCAN_STORAGE_LEVEL=level)
                self.assertPageImage(result.pages[0], encoding="jbig2", page_mode="bw", jbig2_lossless=True)
                self.assertTextContains(result.pages[0], body_lines(1)[0].split()[:3])

    def test_auto_stores_black_and_white_pages_losslessly_beside_jpeg_pages(self):
        self.requireTools("jbig2")
        pages = [as_captured(solid_black_page(), "Auto"), as_captured(picture_page(), "Auto")]
        result = self.run_worker(pages, SCAN_MODE="Auto", SCAN_STORAGE_LEVEL="compact")
        self.assertPageCount(result, 2)
        self.assertPageImage(result.pages[0], encoding="jbig2", page_mode="bw", jbig2_lossless=True)
        self.assertPageImage(result.pages[1], encoding="jpeg", page_mode="color",
                             jpeg_quality=JPEG_QUALITY["compact"])


if __name__ == "__main__":
    unittest.main()
