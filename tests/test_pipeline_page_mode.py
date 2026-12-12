"""Page mode selection in Auto and the adaptive black-and-white threshold.

Worker tests on synthetic raw pages (seam 1). They run in the built image through
tests/docker-smoke.sh and skip locally without the OCR tools.
"""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

from pipeline import (FOLDS_MM, MM_PER_INCH, PipelineTestCase, RawPage, add_mark, as_captured, body_lines,
                      folded_in_thirds, photo, text_page, textured)


def table_grid(raw: RawPage, box_mm, cells=(4, 6), gray=(165, 165, 165), rule_mm=0.15) -> RawPage:
    """A table drawn with thin neutral gray rules."""
    left, top, right, bottom = box_mm
    for column in range(cells[0] + 1):
        x = left + (right - left) * column / cells[0]
        raw = add_mark(raw, (x, top, x + rule_mm, bottom), gray)
    for row in range(cells[1] + 1):
        y = top + (bottom - top) * row / cells[1]
        raw = add_mark(raw, (left, y, right, y + rule_mm), gray)
    return raw


def graphite(raw: RawPage, box_mm, tone=200) -> RawPage:
    """A faint pencil note: short grainy strokes of light graphite."""
    left, top, right, bottom = box_mm
    for stroke in range(4):
        x = left + stroke * (right - left) / 4
        raw = add_mark(raw, (x, top, x + (right - left) / 6, top + 0.4), (tone, tone, tone))
        raw = add_mark(raw, (x, top, x + 0.4, bottom), (tone, tone, tone))
    return raw


def signature(raw: RawPage, origin_mm, color=(25, 45, 140), pen_mm=0.4) -> RawPage:
    """A ballpoint signature: a few thin slanted strokes."""
    x, y = origin_mm
    image = raw.image.copy()
    draw = ImageDraw.Draw(image)
    px = raw.dpi / MM_PER_INCH
    points = [(x + step * 3, y + (4 if step % 2 else 0) + step * 0.3) for step in range(12)]
    draw.line([(a * px, b * px) for a, b in points], fill=color, width=max(1, round(pen_mm * px)))
    return RawPage(image, raw.dpi)


def misregistered(raw: RawPage, pixels=1) -> RawPage:
    """Red and blue sampled a little apart, like a contact image sensor: colored fringes at ink edges."""
    red, green, blue = raw.image.convert("RGB").split()
    return RawPage(Image.merge("RGB", (ImageChops.offset(red, 0, pixels), green,
                                       ImageChops.offset(blue, 0, -pixels))), raw.dpi)


class AutoPageModeTest(PipelineTestCase):
    def test_printed_black_text_page_becomes_lossless_black_and_white(self):
        self.requireTools("jbig2")
        for name, page in (("white paper", text_page(body_lines(24))),
                           ("grained paper", textured(text_page(body_lines(24), paper=(240, 238, 232)), 4))):
            with self.subTest(name):
                result = self.run_worker([as_captured(page, "Auto")], SCAN_MODE="Auto")
                self.assertPageImage(result.pages[0], encoding="jbig2", page_mode="bw", jbig2_lossless=True)
                self.assertTextContains(result.pages[0], body_lines(1)[0].split())

    def test_folded_letter_with_black_text_becomes_lossless_black_and_white_without_creases(self):
        self.requireTools("jbig2")
        letter = textured(folded_in_thirds(text_page(body_lines(24), paper=(240, 238, 232))), 4)
        result = self.run_worker([as_captured(letter, "Auto")], SCAN_MODE="Auto")
        page = result.pages[0]
        self.assertPageImage(page, encoding="jbig2", page_mode="bw", jbig2_lossless=True)
        self.assertTextContains(page, body_lines(1)[0].split())
        for fold in FOLDS_MM:
            for margin in ((3, fold - 6, 22, fold + 6), (192, fold - 6, 207, fold + 6)):
                self.assertMarkAbsent(page, margin, darker_than=128)
        for edge in ((0, 40, 20, 260), (20, 282, 210, 297)):  # Left edge line, bottom curl shadow
            self.assertMarkAbsent(page, edge, darker_than=128)

    def test_neutral_midtone_content_stays_grayscale(self):
        text = text_page(body_lines(10))
        cases = (("gray table grid", table_grid(text, (25, 130, 185, 250))),
                 ("faint graphite", graphite(text, (40, 150, 80, 160))),
                 ("grayscale photo", photo(text, (30, 130, 120, 220), color=False)))
        for name, page in cases:
            with self.subTest(name):
                page = textured(page, 3)
                result = self.run_worker([as_captured(page, "Auto")], SCAN_MODE="Auto")
                self.assertPageImage(result.pages[0], encoding="jpeg", page_mode="gray")

    def test_small_or_pale_colored_details_keep_the_page_in_color(self):
        text = text_page(body_lines(10))
        cases = (("small red stamp", add_mark(text, (150, 250, 156, 256), (200, 40, 40))),
                 ("blue signature", signature(text, (120, 240))),
                 ("pale highlighter", add_mark(text, (25, 34, 90, 38), (255, 250, 170))),
                 ("light blue pencil tick", add_mark(text, (150, 120, 152, 121), (175, 200, 235))),
                 ("colored paper", text_page(body_lines(10), paper=(250, 236, 205))))
        for name, page in cases:
            with self.subTest(name):
                page = textured(page, 3)
                result = self.run_worker([as_captured(page, "Auto")], SCAN_MODE="Auto")
                self.assertPageImage(result.pages[0], encoding="jpeg", page_mode="color")

    def test_colored_fringes_at_black_text_edges_are_scanner_noise(self):
        self.requireTools("jbig2")
        page = misregistered(textured(text_page(body_lines(24)), 3))
        result = self.run_worker([as_captured(page, "Auto")], SCAN_MODE="Auto")
        self.assertPageImage(result.pages[0], encoding="jbig2", page_mode="bw", jbig2_lossless=True)

    def test_mixed_batch_keeps_each_page_mode_in_one_pdf(self):
        self.requireTools("jbig2")
        text = text_page(body_lines(12))
        pages = [text, signature(text, (120, 240)), table_grid(text, (25, 130, 185, 250)), text]
        result = self.run_worker([as_captured(textured(page, 3), "Auto") for page in pages], SCAN_MODE="Auto")
        self.assertPageCount(result, 4)
        for page, page_mode in zip(result.pages, ("bw", "color", "gray", "bw")):
            if page_mode == "bw":
                self.assertPageImage(page, encoding="jbig2", page_mode="bw", jbig2_lossless=True)
            else:
                self.assertPageImage(page, encoding="jpeg", page_mode=page_mode)
            self.assertTextContains(page, body_lines(1)[0].split())


class AdaptiveThresholdTest(PipelineTestCase):
    def test_lineart_keeps_faint_marks_that_a_fixed_threshold_dropped(self):
        self.requireTools("jbig2")
        page = text_page(body_lines(10))
        page = add_mark(page, (30, 150, 150, 150.6), (205, 205, 205))     # faint rule
        page = graphite(page, (40, 170, 80, 180), tone=200)                 # pencil note
        for side in ((120, 200, 135, 201), (120, 214, 135, 215), (120, 200, 121, 215), (134, 200, 135, 215)):
            page = add_mark(page, side, (240, 165, 165))                     # pale red stamp frame (gray ~187)
        page = textured(page, 4)
        result = self.run_worker([as_captured(page, "Lineart")], SCAN_MODE="Lineart")
        bw = result.pages[0]
        self.assertPageImage(bw, encoding="jbig2", page_mode="bw", jbig2_lossless=True)
        self.assertTextContains(bw, body_lines(1)[0].split())
        self.assertMarkPresent(bw, (30, 149.5, 150, 151.1), min_fraction=0.2)
        self.assertMarkPresent(bw, (40, 170, 80, 180), min_fraction=0.03)
        self.assertMarkPresent(bw, (120, 200, 135, 201), min_fraction=0.9)
        # Grain on paper does not turn into specks.
        self.assertMarkAbsent(bw, (25, 230, 185, 280))

    def test_already_queued_bilevel_pages_are_kept_as_they_are(self):
        # Raw pages captured as bilevel by earlier versions: neither smoothed nor binarised again, in any
        # Scan mode. A one-pixel halftone patch would not survive either step.
        page = text_page(body_lines(12)).image.convert("L").point(lambda value: 255 if value >= 128 else 0)
        dots = Image.new("L", (300, 300), 255)
        dots.putdata([0 if (x + y) % 2 else 255 for y in range(300) for x in range(300)])
        page.paste(dots, (600, 2000))
        page = page.convert("1", dither=Image.Dither.NONE)
        for scan_mode in ("Lineart", "Gray", "Auto"):
            with self.subTest(scan_mode=scan_mode):
                result = self.run_worker([RawPage(page, 300)], SCAN_MODE=scan_mode)
                stored = result.pages[0]
                self.assertPageImage(stored, encoding="jbig2", page_mode="bw", jbig2_lossless=True)
                self.assertPageSizeMm(stored, (210, 297))
                with tempfile.TemporaryDirectory(prefix="scansnap-pi-test.") as directory:
                    subprocess.run(["pdfimages", "-png", str(stored.pdf), f"{directory}/image"], check=True)
                    with Image.open(next(Path(directory).glob("image-*.png"))) as image:
                        self.assertEqual(image.convert("1").tobytes(), page.tobytes())


if __name__ == "__main__":
    unittest.main()
