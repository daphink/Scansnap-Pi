"""End-to-end tests of the page processing worker on synthetic raw pages.

They need Tesseract, OCRmyPDF, Poppler and pikepdf and run in the built image through
tests/docker-smoke.sh. Without those tools they skip.
"""
from __future__ import annotations

import unittest

from pipeline import PipelineTestCase, as_captured, body_lines, photo, text_page


class WorkerPipelineTest(PipelineTestCase):
    def test_text_page_becomes_one_searchable_page(self):
        result = self.run_worker([text_page(["INVOICE NUMBER 4711", "PAYMENT DUE TOMORROW"])],
                                 SCAN_MODE="Gray")
        self.assertPageCount(result, 1)
        self.assertTextContains(result.pages[0], ["INVOICE", "4711", "PAYMENT"])
        self.assertEqual(result.pages[0].word_recall(["invoice", "due", "absent", "missing"]), 0.5)

    def test_page_keeps_the_size_delivered_by_the_scanner_in_every_scan_mode(self):
        # The backend crops to the sheet; the worker neither crops to content nor loses the resolution
        # (Lineart pages once came out at 96 dpi, 656 x 928 mm).
        sparse = text_page(["INVOICE NUMBER 4711", "PAYMENT DUE TOMORROW", "THANK YOU"])
        for scan_mode in ("Auto", "Color", "Gray", "Lineart"):
            with self.subTest(scan_mode=scan_mode):
                result = self.run_worker([as_captured(sparse, scan_mode)], SCAN_MODE=scan_mode)
                self.assertPageSizeMm(result.pages[0], (210, 297))

    def test_gray_and_color_profiles_store_jpeg_in_their_page_mode(self):
        for mode, page_mode in (("Gray", "gray"), ("Color", "color")):
            with self.subTest(mode=mode):
                page = text_page(body_lines())
                result = self.run_worker([page], SCAN_MODE=mode)
                self.assertPageImage(result.pages[0], encoding="jpeg", page_mode=page_mode)

    def test_lineart_profile_stores_bilevel_page_losslessly(self):
        result = self.run_worker([as_captured(text_page(body_lines()), "Lineart")], SCAN_MODE="Lineart")
        self.assertPageImage(result.pages[0], page_mode="bw", lossless=True)

    def test_mixed_batch_reports_bytes_per_page(self):
        pages = [text_page(body_lines()), photo(text_page(body_lines(8)), (30, 120, 180, 250))]
        result = self.run_worker([as_captured(page, "Color") for page in pages], SCAN_MODE="Color")
        self.assertPageCount(result, 2)
        self.assertBytesPerPage(result, at_most=2_000_000)
        total = sum(page.image_bytes for page in result.pages)
        self.assertTrue(all(page.image_bytes for page in result.pages))
        self.assertLess(total, result.pdf.stat().st_size)


if __name__ == "__main__":
    unittest.main()
