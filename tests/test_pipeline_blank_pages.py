"""Blank page detection: drop only pages where nothing remains, and log every drop (#24)."""
from __future__ import annotations

import re
import shutil
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageChops

from pipeline import (FOLDS_MM, PipelineTestCase, RawPage, add_mark, as_captured, as_delivered, blank_sheet, body_lines,
                      folded_in_thirds, punch_holes, run_worker, sheet_edges, show_through, text_at, text_page,
                      textured)

WARM_PAPER = (240, 238, 232)


def back_side(*, reverse_lines=0, depth=24, marks=(), folded=False) -> RawPage:
    """The reverse of a duplex sheet: grained, slightly shaded paper, optionally with marks (box in mm,
    color) on it, mirrored, blurred show-through of the front's text and the creases of a letter
    folded in thirds."""
    raw = RawPage(blank_sheet(paper=WARM_PAPER))
    for box_mm, color in marks:
        raw = add_mark(raw, box_mm, color)
    if reverse_lines:
        raw = show_through(raw, body_lines(reverse_lines), depth=depth)
    if folded:
        raw = folded_in_thirds(raw)
    return textured(soft_shadow(raw, darkest=232), amplitude=4)


def soft_shadow(raw: RawPage, darkest: int) -> RawPage:
    """A smooth shadow towards the bottom-right corner. (shaded() has a hard step where its rotated
    gradient ends, which crosses the show-through as a crisp edge.)"""
    down = Image.linear_gradient("L")
    shadow = ImageChops.add(down, down.transpose(Image.Transpose.ROTATE_90), scale=2)
    shadow = shadow.resize(raw.image.size, Image.Resampling.BILINEAR)
    shadow = shadow.point(lambda value: 255 - (255 - darkest) * value // 255)
    return RawPage(ImageChops.multiply(raw.image, Image.merge("RGB", (shadow,) * 3)), raw.dpi)


def front(first=0, folded=False) -> RawPage:
    raw = text_page(body_lines(20, first=first), paper=WARM_PAPER)
    return textured(folded_in_thirds(raw) if folded else raw, amplitude=4)


def faint_fraction(page, box_mm, below_paper=8) -> float:
    """Share of pixels in the box at least below_paper levels darker than white paper, rendered at 300 dpi."""
    luma = page.region(box_mm, dpi=300).convert("L")
    return sum(luma.histogram()[:256 - below_paper]) / (luma.width * luma.height)


def dropped_pages(log: str) -> list[int]:
    return [int(number) for number in re.findall(r"^Dropped blank page (\d+)\b", log, re.MULTILINE)]


class BlankPageTest(PipelineTestCase):
    def test_empty_back_side_and_back_side_with_only_show_through_are_dropped_and_logged(self):
        sheets = [front(), back_side(), front(first=40), back_side(reverse_lines=20)]
        for scan_mode in ("Auto", "Gray"):
            with self.subTest(scan_mode=scan_mode):
                result = self.run_worker([as_captured(as_delivered(raw), scan_mode) for raw in sheets],
                                         SCAN_MODE=scan_mode)
                self.assertPageCount(result, 2)
                self.assertEqual(dropped_pages(result.log), [2, 4], result.log)
                self.assertTextContains(result.pages[1], body_lines(20, first=40)[0].split())

    def test_back_side_of_a_folded_letter_with_only_show_through_and_creases_is_dropped(self):
        sheets = [front(folded=True), back_side(reverse_lines=20, folded=True), back_side(folded=True)]
        for scan_mode in ("Auto", "Gray"):
            with self.subTest(scan_mode=scan_mode):
                result = self.run_worker([as_captured(as_delivered(raw), scan_mode) for raw in sheets],
                                         SCAN_MODE=scan_mode)
                self.assertEqual(dropped_pages(result.log), [2, 3], result.log)
                self.assertPageCount(result, 1)

    def test_faint_marks_on_and_across_a_crease_are_kept(self):
        # Originals are shredded: crisp pencil strokes 20-25 levels below the paper stay even where they
        # run along a crease (at its fold line or inside its shadow) or cross it, and so do a highlighter
        # and a small stamp over a crease.
        along = (60, FOLDS_MM[1] - 0.15, 72, FOLDS_MM[1] + 0.15)
        inside = (100, FOLDS_MM[1] + 1.5, 115, FOLDS_MM[1] + 1.8)
        across = (140, FOLDS_MM[0] - 6, 140.3, FOLDS_MM[0] + 6)
        highlighter = (40, FOLDS_MM[0] - 6, 120, FOLDS_MM[0] + 6)
        stamp = (150, FOLDS_MM[1] - 3, 160, FOLDS_MM[1] + 3)
        sheets = [front(folded=True),
                  back_side(reverse_lines=20, folded=True, marks=[(along, (WARM_PAPER[0] - 20,) * 3)]),
                  back_side(reverse_lines=20, folded=True, marks=[(across, (WARM_PAPER[0] - 20,) * 3)]),
                  back_side(reverse_lines=20, folded=True, marks=[(inside, (WARM_PAPER[0] - 25,) * 3)]),
                  back_side(reverse_lines=20, folded=True, marks=[(highlighter, (240, 233, 137))]),
                  back_side(reverse_lines=20, folded=True, marks=[(stamp, (200, 40, 40))])]
        for scan_mode in ("Auto", "Gray"):
            with self.subTest(scan_mode=scan_mode):
                result = self.run_worker([as_captured(as_delivered(raw), scan_mode) for raw in sheets],
                                         SCAN_MODE=scan_mode)
                self.assertEqual(dropped_pages(result.log), [], result.log)
                self.assertPageCount(result, 6)
                self.assertGreater(faint_fraction(result.pages[1], (61, FOLDS_MM[1] - 1, 71, FOLDS_MM[1] + 1)), 0.05)
                self.assertGreater(faint_fraction(result.pages[2], (139, FOLDS_MM[0] - 5, 141.3, FOLDS_MM[0] + 5)),
                                   0.05)
                self.assertGreater(faint_fraction(result.pages[3], (101, FOLDS_MM[1] + 0.5, 114, FOLDS_MM[1] + 2.8)),
                                   0.05)
                self.assertGreater(faint_fraction(result.pages[4], (42, FOLDS_MM[0] - 5, 118, FOLDS_MM[0] + 5)), 0.9)
                self.assertMarkPresent(result.pages[5], (151, FOLDS_MM[1] - 2, 159, FOLDS_MM[1] + 2),
                                       darker_than=160, min_fraction=0.9)

    def test_text_near_the_shaded_sheet_edges_of_a_folded_letter_is_kept(self):
        # A short line of text, and a page number 4-8 mm from the bottom edge inside its curl shadow.
        short_line = textured(sheet_edges(text_page(["Seite 2"], paper=WARM_PAPER)), amplitude=4)
        page_number = textured(sheet_edges(text_at(RawPage(blank_sheet(paper=WARM_PAPER)), (100, 288), "Seite 2 von 3",
                                                   text_mm=3.5)),
                               amplitude=4)
        gray_line = textured(sheet_edges(text_at(RawPage(blank_sheet(paper=WARM_PAPER)), (30, 290), "Vertraulich",
                                                 ink=(120, 120, 120))), amplitude=4)
        sheets = [front(folded=True), short_line, page_number, gray_line]
        for scan_mode in ("Auto", "Gray"):
            with self.subTest(scan_mode=scan_mode):
                result = self.run_worker([as_captured(as_delivered(raw), scan_mode) for raw in sheets],
                                         SCAN_MODE=scan_mode)
                self.assertEqual(dropped_pages(result.log), [], result.log)
                self.assertPageCount(result, 4)
                self.assertMarkPresent(result.pages[2], (99, 288, 125, 293), darker_than=128, min_fraction=0.05)
                self.assertMarkPresent(result.pages[3], (29, 289, 46, 294), darker_than=200, min_fraction=0.07)

    def test_back_side_with_one_faint_pencil_note_or_a_small_stamp_is_kept(self):
        # Pencil as in the Page image tests (200 on warm paper), one 8 mm stroke 0.3 mm wide.
        pencil = add_mark(back_side(reverse_lines=20), (60, 120, 68, 120.3), (200, 200, 200))
        stamp = add_mark(back_side(), (150, 40, 160, 46), (200, 40, 40))  # 10 x 6 mm, red
        short_line = textured(text_page(["Seite 2"], paper=WARM_PAPER), amplitude=4)
        sheets = [front(), pencil, stamp, short_line]
        for scan_mode in ("Auto", "Gray"):
            with self.subTest(scan_mode=scan_mode):
                result = self.run_worker([as_captured(as_delivered(raw), scan_mode) for raw in sheets],
                                         SCAN_MODE=scan_mode)
                self.assertEqual(dropped_pages(result.log), [], result.log)
                self.assertPageCount(result, 4)
                self.assertMarkPresent(result.pages[1], (59, 118, 69, 122), darker_than=225, min_fraction=0.01)

    def test_back_side_with_only_a_very_faint_pencil_note_is_kept(self):
        # Crisp pencil strokes only 20 and 25 levels below the warm paper, on backs with blurred show-through
        # as deep as the strokes: the strokes are content, the show-through is not.
        stroke = (60, 120, 68, 120.3)
        sheets = [front()] + [back_side(reverse_lines=20, marks=[(stroke, (tone,) * 3)])
                              for tone in (WARM_PAPER[0] - 20, WARM_PAPER[0] - 25)]
        for scan_mode in ("Auto", "Gray"):
            with self.subTest(scan_mode=scan_mode):
                result = self.run_worker([as_captured(as_delivered(raw), scan_mode) for raw in sheets],
                                         SCAN_MODE=scan_mode)
                self.assertEqual(dropped_pages(result.log), [], result.log)
                self.assertPageCount(result, 3)
                for page in result.pages[1:]:
                    # At 300 dpi the 0.3 mm stroke covers about 6 % of the box; paper around it is plain.
                    self.assertGreater(faint_fraction(page, (59, 118, 69, 122)), 0.03)
                    self.assertLess(faint_fraction(page, (100, 118, 110, 122)), 0.001)

    def test_back_side_with_only_a_yellow_highlight_is_kept(self):
        # Highlighter on the warm paper; in Gray mode it is only about 14 levels darker than the paper.
        highlight = back_side(reverse_lines=20, marks=[((40, 150, 120, 155), (240, 233, 137))])
        for scan_mode in ("Auto", "Gray"):
            with self.subTest(scan_mode=scan_mode):
                result = self.run_worker([as_captured(as_delivered(raw), scan_mode) for raw in (front(), highlight)],
                                         SCAN_MODE=scan_mode)
                self.assertEqual(dropped_pages(result.log), [], result.log)
                self.assertPageCount(result, 2)
                self.assertGreater(faint_fraction(result.pages[1], (42, 151, 118, 154)), 0.95)

    def test_back_side_of_a_punched_sheet_is_dropped(self):
        holes = ((12, 108.5), (12, 188.5))
        sheets = [punch_holes(front(), holes), punch_holes(back_side(reverse_lines=20), holes)]
        result = self.run_worker([as_captured(as_delivered(raw), "Gray") for raw in sheets], SCAN_MODE="Gray")
        self.assertPageCount(result, 1)
        self.assertEqual(dropped_pages(result.log), [2], result.log)

    def test_a_batch_of_blank_pages_fails_with_no_pages_found(self):
        directory = Path(tempfile.mkdtemp(prefix="scansnap-pi-test."))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        sheets = [back_side(), back_side(reverse_lines=20)]
        with self.assertRaises(AssertionError) as failure:
            run_worker([as_captured(as_delivered(raw), "Auto") for raw in sheets], directory, SCAN_MODE="Auto")
        self.assertIn("No pages found.", str(failure.exception))
        self.assertEqual(dropped_pages(str(failure.exception)), [1, 2])

    def test_blank_page_removal_can_be_switched_off(self):
        result = self.run_worker([as_captured(as_delivered(raw), "Gray") for raw in (front(), back_side())],
                                 SCAN_MODE="Gray", BLANK_STDDEV="0")
        self.assertPageCount(result, 2)
        self.assertEqual(dropped_pages(result.log), [])


if __name__ == "__main__":
    unittest.main()
