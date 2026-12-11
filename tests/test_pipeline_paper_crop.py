"""Paper crop and straightening: every page keeps the sheet's real size, without scanner
background, and comes out straight (issue #22)."""
from __future__ import annotations

import math
import unittest

from pipeline import (PipelineTestCase, add_mark, as_captured, blank_sheet, body_lines, on_scanner_background,
                      punch_holes, RawPage, text_page)

A4 = (210, 297)
FRAME = (240, 330)  # Capture area large enough that the skewed sheet lies fully inside it


class PaperCropTest(PipelineTestCase):
    def assertNoScannerBorder(self, page, depth_mm=1.5):
        """No background-dark pixels in strips just inside each page edge (corners left out)."""
        width, height = page.size_mm
        strips = {"top": (5, 0, width - 5, depth_mm), "bottom": (5, height - depth_mm, width - 5, height),
                  "left": (0, 5, depth_mm, height - 5), "right": (width - depth_mm, 5, width, height - 5)}
        for side, box in strips.items():
            with self.subTest(edge=side):
                self.assertMarkAbsent(page, box, darker_than=128, max_fraction=0.01)

    def test_skewed_offset_sheet_becomes_a_straight_sheet_sized_page_in_every_scan_mode(self):
        sheet = on_scanner_background(text_page(body_lines(20)), degrees=2.5, offset_mm=(3, -4),
                                      frame_mm=FRAME)
        for scan_mode, page_mode in (("Color", "color"), ("Gray", "gray"), ("Lineart", "bw"), ("Auto", None)):
            with self.subTest(scan_mode=scan_mode):
                page = self.run_worker([as_captured(sheet, scan_mode)], SCAN_MODE=scan_mode).pages[0]
                self.assertPageSizeMm(page, A4, tolerance_mm=2)
                self.assertSkewBelow(page, 0.3)
                self.assertNoScannerBorder(page)
                if page_mode:
                    self.assertPageImage(page, page_mode=page_mode)

    def test_sheet_skewed_the_other_way_is_straightened(self):
        sheet = on_scanner_background(text_page(body_lines(20)), degrees=-4, offset_mm=(-5, 6), frame_mm=FRAME)
        page = self.run_worker([as_captured(sheet, "Gray")], SCAN_MODE="Gray").pages[0]
        self.assertPageSizeMm(page, A4, tolerance_mm=2)
        self.assertSkewBelow(page, 0.3)
        self.assertNoScannerBorder(page)

    def test_page_with_little_text_keeps_the_full_sheet_size(self):
        sparse = text_page(["INVOICE NUMBER 4711", "PAYMENT DUE TOMORROW", "THANK YOU"])
        for name, raw in (("on background", on_scanner_background(sparse, offset_mm=(2, 3))), ("sheet only", sparse)):
            for scan_mode in ("Auto", "Color"):
                with self.subTest(raw=name, scan_mode=scan_mode):
                    page = self.run_worker([as_captured(raw, scan_mode)], SCAN_MODE=scan_mode).pages[0]
                    self.assertPageSizeMm(page, A4, tolerance_mm=2)

    def test_dark_scanner_borders_are_removed_when_the_sheet_fills_the_capture(self):
        # The sheet fills the capture area except dark scanner borders along two sides.
        raw = add_mark(add_mark(text_page(body_lines(20)), (0, 0, 210, 2), (40, 40, 40)), (0, 0, 2.5, 297), (40, 40, 40))
        page = self.run_worker([as_captured(raw, "Gray")], SCAN_MODE="Gray").pages[0]
        self.assertPageSizeMm(page, (207.5, 295), tolerance_mm=1)
        self.assertNoScannerBorder(page)

    def test_punch_holes_and_content_at_the_sheet_edge_stay_visible(self):
        page_with_edge_rule = add_mark(text_page(body_lines(20)), (206, 40, 208, 260))  # 2 mm from the right edge
        holes = ((12, 108.5), (12, 188.5))
        sheet = on_scanner_background(punch_holes(page_with_edge_rule, holes), degrees=1.5, offset_mm=(2, -2),
                                      frame_mm=FRAME)
        for scan_mode in ("Gray", "Lineart"):
            with self.subTest(scan_mode=scan_mode):
                page = self.run_worker([as_captured(sheet, scan_mode)], SCAN_MODE=scan_mode).pages[0]
                self.assertPageSizeMm(page, A4, tolerance_mm=2)
                for x, y in holes:
                    self.assertMarkPresent(page, (x - 2, y - 2, x + 2, y + 2), darker_than=128, min_fraction=0.8)
                self.assertMarkPresent(page, (205, 60, 209, 240), darker_than=128, min_fraction=0.3)

    def test_blank_sheet_on_scanner_background_is_dropped(self):
        pages = [on_scanner_background(text_page(body_lines(20)), degrees=1, frame_mm=FRAME),
                 on_scanner_background(RawPage(blank_sheet()), degrees=-1, offset_mm=(4, 0), frame_mm=FRAME)]
        result = self.run_worker([as_captured(raw, "Gray") for raw in pages], SCAN_MODE="Gray")
        self.assertPageCount(result, 1)

    def test_sheet_cropped_to_its_bounding_box_by_the_scanner_is_straightened(self):
        # The fujitsu backend's --swcrop trims to the skewed sheet's bounding box: background stays in the corners.
        angle = math.radians(2)
        box = (210 * math.cos(angle) + 297 * math.sin(angle), 297 * math.cos(angle) + 210 * math.sin(angle))
        sheet = on_scanner_background(text_page(body_lines(20)), degrees=2, frame_mm=box)
        page = self.run_worker([as_captured(sheet, "Color")], SCAN_MODE="Color").pages[0]
        self.assertPageSizeMm(page, A4, tolerance_mm=2)
        self.assertSkewBelow(page, 0.3)
        self.assertNoScannerBorder(page)

if __name__ == "__main__":
    unittest.main()
