"""Text recognition from a separate OCR image (#23), tested end to end through the worker.

Like test_pipeline.py, these tests need the image's OCR tools and skip without them.
"""
from __future__ import annotations

import re
import subprocess
import unittest

from PIL import ImageDraw

from pipeline import (MM_PER_INCH, PipelineTestCase, add_mark, as_captured, body_lines, font, shaded, skewed,
                      text_line_boxes_mm, text_page)


class OcrImageTest(PipelineTestCase):
    def test_uneven_background_light_skew_and_small_print_are_recognised(self):
        # 1.6.x (Tesseract's fast models on the Page image) recognised 96% of these words.
        lines = body_lines(30)
        page = as_captured(skewed(shaded(text_page(lines, text_mm=2.5), darkest=110), 1.0), "Gray")
        result = self.run_worker([page], SCAN_MODE="Gray")
        words = " ".join(lines).split()
        self.assertGreaterEqual(result.pages[0].word_recall(words), 0.99)

    def test_pdf_holds_only_the_page_image(self):
        # The OCR image is grayscale; the colour Page image with its red stamp must be the only image.
        page = add_mark(text_page(body_lines(12)), (60, 200, 120, 230), (200, 30, 30))
        result = self.run_worker([as_captured(page, "Color")], SCAN_MODE="Color")
        self.assertEqual(len(result.pages[0].images), 1)
        self.assertPageImage(result.pages[0], page_mode="color")
        self.assertMarkPresent(result.pages[0], (60, 200, 120, 230), color=(200, 30, 30))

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

    def test_text_within_ten_pixels_of_the_edge_is_recognised_where_it_is(self):
        # Words 3 px from the left edge and 4 px from the top edge (300 dpi); a frame painted over
        # the OCR image's outer 10 px erased them.
        raw = text_page(body_lines(8))
        draw = ImageDraw.Draw(raw.image)
        size = font(round(4.5 * 300 / MM_PER_INCH))
        placed = {"RECEIPT": (3, 4), "SIGNATURE": (3, 1500), "MEMBER": (1200, 4)}
        expected = {}
        for word, origin in placed.items():
            left, top, right, bottom = draw.textbbox(origin, word, font=size)
            draw.text(origin, word, font=size, fill=(0, 0, 0))
            expected[word] = tuple(value * MM_PER_INCH / 300 for value in (max(0, left), max(0, top), right, bottom))
        result = self.run_worker([as_captured(raw, "Gray")], SCAN_MODE="Gray")
        boxes = {word: box for word, box in result.pages[0].word_boxes() if word in placed}
        for word, box in expected.items():
            with self.subTest(word=word):
                self.assertIn(word, boxes)
                for found, drawn in zip(boxes[word][:3], box[:3]):  # The bottom includes the font's descent.
                    self.assertAlmostEqual(found, drawn, delta=0.5, msg=f"{word}: {boxes[word]} vs {box} mm")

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
