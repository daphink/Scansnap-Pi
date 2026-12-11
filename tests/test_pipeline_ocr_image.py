"""Text recognition from a separate OCR image (#23), tested end to end through the worker.

Like test_pipeline.py, these tests need the image's OCR tools and skip without them.
"""
from __future__ import annotations

import re
import subprocess
import unittest

from pipeline import (PipelineTestCase, add_mark, as_captured, body_lines, shaded, skewed, text_line_boxes_mm,
                      text_page)


class OcrImageTest(PipelineTestCase):
    def test_uneven_background_light_skew_and_small_print_are_recognised(self):
        # 1.6.x (Tesseract's fast models on the Page image) recognised 96% of these words.
        lines = body_lines(30)
        page = as_captured(skewed(shaded(text_page(lines, text_mm=2.5), darkest=110), 1.0), "Gray")
        result = self.run_worker([page], SCAN_MODE="Gray")
        words = " ".join(lines).split()
        self.assertGreaterEqual(result.pages[0].word_recall(words), 0.99)

    def test_pdf_holds_only_the_page_image(self):
        # A colour page with a dark scan edge: the OCR image would be grayscale with a white border.
        page = add_mark(add_mark(text_page(body_lines(12)), (60, 200, 120, 230), (200, 30, 30)),
                        (0, 0, 210, 0.5), (20, 20, 20))
        result = self.run_worker([as_captured(page, "Color")], SCAN_MODE="Color")
        self.assertEqual(len(result.pages[0].images), 1)
        self.assertPageImage(result.pages[0], page_mode="color")
        self.assertMarkPresent(result.pages[0], (60, 200, 120, 230), color=(200, 30, 30))
        self.assertMarkPresent(result.pages[0], (20, 0, 190, 0.5), darker_than=120, min_fraction=0.3)

    def test_text_layer_lies_over_the_text_in_the_page_image(self):
        lines = body_lines(12)
        for dpi in (200, 300):
            with self.subTest(dpi=dpi):
                result = self.run_worker([as_captured(text_page(lines, dpi=dpi), "Gray")], SCAN_MODE="Gray")
                boxes = dict((word, box) for word, box in result.pages[0].word_boxes() if word.isdigit())
                for row, line_box in enumerate(text_line_boxes_mm(lines, dpi=dpi)):
                    number = f"{row + 1:02d}"
                    self.assertIn(number, boxes)
                    left, top, right, bottom = boxes[number]
                    centre = ((left + right) / 2, (top + bottom) / 2)
                    self.assertTrue(line_box[0] <= centre[0] <= line_box[2] and line_box[1] <= centre[1] <= line_box[3],
                                    f"Word {number} at {boxes[number]} mm is outside its line {line_box} mm")
                    self.assertAlmostEqual(right, line_box[2], delta=2.0)

    def test_tesseract_uses_the_best_deu_and_eng_models(self):
        self.requireTools("combine_tessdata")
        listing = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, check=True).stdout
        tessdata = re.search(r'"(.+?)/?"', listing).group(1)
        self.assertTrue({"deu", "eng"} <= set(listing.split()))
        for language in ("deu", "eng"):
            with self.subTest(language=language):
                components = subprocess.run(["combine_tessdata", "-d", f"{tessdata}/{language}.traineddata"],
                                            capture_output=True, text=True, check=True).stdout
                lstm_bytes = int(re.search(r"^\d+:lstm:size=(\d+)", components, re.M).group(1))
                # tessdata_best stores float networks of several MB; Debian's fast models are under 1 MB.
                self.assertGreater(lstm_bytes, 3_000_000)


if __name__ == "__main__":
    unittest.main()
