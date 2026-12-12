"""Page image preparation: Paper smoothing, Show-through removal, contrast and sharpening (#18)."""
from __future__ import annotations

import unittest

from PIL import Image, ImageFilter

from pipeline import (FOLDS_MM, PipelineTestCase, RawPage, add_mark, as_captured, body_lines, folded_in_thirds,
                      highlight, photo, shaded, show_through, mm_box, text_page, textured)

WARM_PAPER = (240, 238, 232)


class PaperSmoothingTest(PipelineTestCase):
    def test_shaded_and_textured_white_paper_becomes_plain_white_in_every_page_mode(self):
        raw = textured(shaded(text_page(body_lines(12), paper=WARM_PAPER), darkest=223), amplitude=5)
        for scan_mode in ("Gray", "Color", "Auto"):
            with self.subTest(scan_mode=scan_mode):
                page = self.run_worker([as_captured(raw, scan_mode)], SCAN_MODE=scan_mode).pages[0]
                boxes = (None,) if scan_mode == "Auto" else ((10, 10, 60, 20), (150, 270, 200, 287))
                for box in boxes:
                    self.assertPaperColor(page, (255, 255, 255), tolerance=3, box_mm=box)
                    self.assertBackgroundUniform(page, 1.0, box_mm=box)

    def test_fold_creases_become_plain_paper(self):
        raw = textured(folded_in_thirds(text_page(body_lines(24), paper=WARM_PAPER)), amplitude=4)
        for scan_mode in ("Gray", "Color"):
            with self.subTest(scan_mode=scan_mode):
                page = self.run_worker([as_captured(raw, scan_mode)], SCAN_MODE=scan_mode).pages[0]
                for fold in FOLDS_MM:
                    for margin in ((3, fold - 6, 22, fold + 6), (192, fold - 6, 207, fold + 6)):
                        self.assertMarkAbsent(page, margin, darker_than=245)
                        self.assertPaperColor(page, (255, 255, 255), tolerance=3, box_mm=margin)
                        self.assertBackgroundUniform(page, 1.0, box_mm=margin)
                for edge in ((0, 40, 20, 260), (20, 282, 210, 297)):  # Left edge line, bottom curl shadow
                    self.assertMarkAbsent(page, edge, darker_than=245)
                    self.assertPaperColor(page, (255, 255, 255), tolerance=3, box_mm=edge)
                self.assertTextContains(page, body_lines(24)[8].split())

    def test_colored_paper_keeps_its_tone_but_becomes_even(self):
        yellow = (250, 225, 160)
        raw = textured(shaded(text_page(body_lines(12), paper=yellow), darkest=235), amplitude=5)
        for scan_mode in ("Color", "Auto"):
            with self.subTest(scan_mode=scan_mode):
                page = self.run_worker([as_captured(raw, scan_mode)], SCAN_MODE=scan_mode).pages[0]
                self.assertPageImage(page, page_mode="color")
                boxes = (None,) if scan_mode == "Auto" else ((10, 10, 60, 20), (150, 270, 200, 287))
                for box in boxes:
                    self.assertPaperColor(page, yellow, tolerance=8, box_mm=box)
                    # A whole cropped page includes JPEG ringing around text on coloured paper.
                    self.assertBackgroundUniform(page, 1.5 if box is None else 1.0, box_mm=box)

    def test_yellow_highlight_stays_visible_as_gray_in_gray_mode(self):
        # Gray mode captures luminance only: the highlighter is just 15 levels below the paper.
        band = (30, 200, 150, 206)
        raw = highlight(text_page(body_lines(6)), band, HIGHLIGHTER)
        raw = textured(highlight(raw, (23, 34, 160, 39.5), HIGHLIGHTER), amplitude=4)  # over the second line
        page = self.run_worker([as_captured(raw, "Gray")], SCAN_MODE="Gray").pages[0]
        inner = (32, 201, 148, 205)
        self.assertMarkPresent(page, inner, darker_than=249, min_fraction=0.95)
        self.assertMarkAbsent(page, inner, darker_than=225)
        self.assertPaperColor(page, (255, 255, 255), tolerance=3, box_mm=(30, 220, 150, 240))
        self.assertTextContains(page, body_lines(6)[1].split())


HIGHLIGHTER = (255, 250, 150)  # Yellow highlighter on white paper, luminance about 240.


class ShowThroughTest(PipelineTestCase):
    def test_reverse_side_show_through_is_removed(self):
        # Front text ends near 85 mm; the reverse side's mirrored text covers the page down to 250 mm.
        front = text_page(body_lines(6), paper=WARM_PAPER)
        raw = textured(show_through(front, body_lines(25, first=40), depth=24), amplitude=4)
        empty_front = (20, 100, 190, 245)
        for scan_mode in ("Gray", "Color"):
            with self.subTest(scan_mode=scan_mode):
                page = self.run_worker([as_captured(raw, scan_mode)], SCAN_MODE=scan_mode).pages[0]
                self.assertMarkAbsent(page, empty_front, darker_than=240)
                self.assertBackgroundUniform(page, 1.0, box_mm=empty_front)
                self.assertTextContains(page, body_lines(6)[0].split())


PALE_RULE = (25, 100, 185, 100.5)
PENCIL = [(30 + 6 * index, 108, 30.3 + 6 * index, 140) for index in range(4)]
STAMP = (150, 150, 175, 162)
COLOR_PHOTO = (25, 170, 100, 240)
GRAY_PHOTO = (110, 170, 185, 240)
EMPTY = (100, 106, 190, 144)


def marked_page():
    """Faint marks, a stamp and photos on textured paper with Show-through from the reverse side."""
    raw = text_page(body_lines(6), paper=WARM_PAPER)
    raw = add_mark(raw, PALE_RULE, (210, 210, 210))
    for stroke in PENCIL:
        raw = add_mark(raw, stroke, (200, 200, 200))
    raw = add_mark(raw, STAMP, (200, 40, 50))
    raw = photo(photo(raw, COLOR_PHOTO), GRAY_PHOTO, color=False)
    return textured(show_through(raw, body_lines(25, first=40), depth=24), amplitude=4)


def raw_tones(raw, box_mm, dpi=100) -> int:
    """Distinct luminance tones of a raw region at the rendering resolution."""
    region = raw.image.crop(mm_box(box_mm, raw.dpi))
    region = region.resize((round(region.width * dpi / raw.dpi), round(region.height * dpi / raw.dpi)),
                           Image.Resampling.BOX)
    return len(set(region.convert("L").getdata()))


class VisibleContentTest(PipelineTestCase):
    def assertPhotoGradientIntact(self, page, raw, box_mm):
        """The neutral photo runs from black to white left to right: its column means must rise
        steadily, without a step or a flat black plateau, and turn white no earlier than the
        raw photo lifted to white paper does (tones lighter than the paper become white)."""
        def columns(image, dpi):
            left, top, right, bottom = box_mm
            region = image.convert("L").crop(mm_box((left + 1, top + 1, right - 1, bottom - 1), dpi))
            region = region.resize((round(region.width * 100 / dpi), 1), resample=Image.Resampling.BOX)
            return list(region.getdata())

        result = columns(page.render(), 100)
        lifted = columns(raw.image.convert("L").point(lambda value: min(255, round(value * 255 / 240))), raw.dpi)
        steps = [later - earlier for earlier, later in zip(result, result[1:])]
        self.assertLess(max(steps), 12, f"Step in photo gradient: {result}")
        white = sum(value >= 254 for value in result) / len(result)
        lifted_white = sum(value >= 254 for value in lifted) / len(lifted)
        # Allowance: highlights within a few levels of the paper where they meet it count as paper
        # (5 levels plus grain; measured 1.6-3.8 points above the lifted photo with random grain).
        self.assertLess(white, lifted_white + 0.05, f"Photo highlights flattened to white: {result}")
        shadows = sum(value <= 1 for value in result) / len(result)
        self.assertLess(shadows, 0.03, f"Photo shadows crushed to black: {result}")

    def test_faint_marks_stamps_and_photos_remain_without_binarising(self):
        raw = marked_page()
        for scan_mode in ("Gray", "Color"):
            with self.subTest(scan_mode=scan_mode):
                page = self.run_worker([as_captured(raw, scan_mode)], SCAN_MODE=scan_mode).pages[0]
                self.assertPageImage(page, page_mode=scan_mode.lower())
                self.assertMarkPresent(page, PALE_RULE, darker_than=230, min_fraction=0.5)
                self.assertMarkAbsent(page, PALE_RULE, darker_than=150)
                for stroke in PENCIL:
                    self.assertMarkPresent(page, stroke, darker_than=235, min_fraction=0.5)
                    self.assertMarkAbsent(page, stroke, darker_than=120)
                if scan_mode == "Color":
                    self.assertMarkPresent(page, STAMP, color=(200, 40, 50), min_fraction=0.9)
                for box in (COLOR_PHOTO, GRAY_PHOTO):
                    tones = len(set(page.region(box).convert("L").getdata()))
                    self.assertGreaterEqual(tones, 0.9 * raw_tones(raw, box), f"Photo {box} has only {tones} tones")
                self.assertPhotoGradientIntact(page, raw, GRAY_PHOTO)
                self.assertMarkAbsent(page, EMPTY, darker_than=240)
                self.assertBackgroundUniform(page, 1.0, box_mm=EMPTY)


TEXT_BOX = (25, 25, 185, 95)


def tone_shares(image, box_mm, dpi=300) -> tuple[float, float]:
    """Share of solid ink (< 60) and of soft edge tones (60-200) in a text box."""
    histogram = image.convert("L").crop(mm_box(box_mm, dpi)).histogram()
    total = sum(histogram)
    return sum(histogram[:60]) / total, sum(histogram[60:200]) / total


class ContrastTest(PipelineTestCase):
    def test_gray_soft_text_becomes_solid_and_sharper(self):
        lines = body_lines(8)
        soft = text_page(lines, paper=WARM_PAPER, ink=(95, 95, 95))
        raw = textured(RawPage(soft.image.filter(ImageFilter.GaussianBlur(1.2)), soft.dpi), amplitude=4)
        self.assertEqual(tone_shares(raw.image, TEXT_BOX)[0], 0)
        # Reference without sharpening: only the ink tone stretched to black and paper to white.
        levels = raw.image.point(lambda value: max(0, min(255, round((value - 95) * 255 / (240 - 95)))))
        level_solid, level_soft = tone_shares(levels, TEXT_BOX)
        for scan_mode in ("Gray", "Color"):
            with self.subTest(scan_mode=scan_mode):
                page = self.run_worker([as_captured(raw, scan_mode)], SCAN_MODE=scan_mode).pages[0]
                solid, soft_edges = tone_shares(page.region(TEXT_BOX, dpi=300), (0, 0, 160, 70))
                self.assertGreater(solid, 0.5 * level_solid, f"Solid ink {solid:.4f}, levels {level_solid:.4f}")
                self.assertLess(soft_edges / (solid + soft_edges), level_soft / (level_solid + level_soft),
                                f"Soft edges {soft_edges:.4f} vs solid ink {solid:.4f}; levels only: "
                                f"{level_soft:.4f} vs {level_solid:.4f}")
                self.assertTextContains(page, lines[0].split())

if __name__ == "__main__":
    unittest.main()
