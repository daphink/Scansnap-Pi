"""Baseline: record what the worker currently produces for typical synthetic pages.

This documents behaviour; it asserts no quality targets. It prints one row per page for each
Scan mode, and writes JSON to SCANSNAP_BASELINE_OUT when set, so a change can be compared with
the numbers recorded before it.
"""
from __future__ import annotations

import json
import os
import sys
import unittest

from pipeline import (PipelineTestCase, add_mark, as_captured, body_lines, photo, skewed, text_page,
                      textured)

PAPER = (240, 238, 232)  # Slightly warm office paper with grain


def baseline_pages():
    """(name, raw page, words on it) for a text, gray, color and mixed page."""
    text_lines = body_lines(24)
    text = textured(skewed(text_page(text_lines, paper=PAPER), 1.5), amplitude=4)
    gray_lines = body_lines(10, first=3)
    gray = photo(text_page(gray_lines, paper=PAPER), (25, 130, 185, 250), color=False)
    gray = textured(add_mark(gray, (25, 260, 185, 260.6), (150, 150, 150)), amplitude=4)
    color_lines = body_lines(10, first=7)
    color = photo(text_page(color_lines, paper=PAPER), (25, 130, 185, 250))
    color = textured(add_mark(color, (150, 260, 185, 280), (200, 30, 40)), amplitude=4)
    mixed_lines = body_lines(18, first=11)
    mixed = add_mark(text_page(mixed_lines, paper=PAPER), (140, 240, 180, 250), (30, 60, 190))
    mixed = textured(add_mark(mixed, (25, 230, 185, 230.4), (120, 120, 120)), amplitude=4)
    return [("text", text, text_lines), ("gray", gray, gray_lines), ("color", color, color_lines),
            ("mixed", mixed, mixed_lines)]


def words_of(lines) -> list[str]:
    return sorted({word for line in lines for word in line.split()})


class PipelineBaselineTest(PipelineTestCase):
    def test_record_current_output(self):
        pages = baseline_pages()
        rows = []
        for scan_mode in ("Auto", "Color", "Gray", "Lineart"):
            result = self.run_worker([as_captured(raw, scan_mode) for _, raw, _ in pages], SCAN_MODE=scan_mode)
            self.assertGreaterEqual(len(result.pages), 1)
            for (name, _, lines), page in zip(pages, result.pages):
                image = page.page_image
                paper, stddev = page.paper_stats()
                rows.append({
                    "scan_mode": scan_mode, "page": name, "page_mode": image.page_mode,
                    "encoding": image.encoding, "jpeg_quality": image.jpeg_quality,
                    "size_mm": [round(value) for value in page.size_mm],
                    "pixels": [image.width, image.height], "image_kb": round(page.image_bytes / 1024),
                    "file_kb_per_page": round(result.bytes_per_page / 1024),
                    "paper": [round(value) for value in paper], "paper_stddev": round(stddev, 2),
                    "skew": page.measure_skew(), "word_recall": round(page.word_recall(words_of(lines)), 2),
                    "seconds_per_page": round(result.seconds / len(result.pages), 1),
                    "pages_in_pdf": len(result.pages),
                })
        print("\n" + format_table(rows), file=sys.stderr)
        if os.environ.get("SCANSNAP_BASELINE_OUT"):
            with open(os.environ["SCANSNAP_BASELINE_OUT"], "w", encoding="utf-8") as output:
                json.dump(rows, output, indent=1)


def format_table(rows) -> str:
    columns = list(rows[0])
    cells = [[str(row[column]) for column in columns] for row in rows]
    widths = [max(len(column), *(len(line[index]) for line in cells)) for index, column in enumerate(columns)]
    lines = [" ".join(text.ljust(width) for text, width in zip(columns, widths))]
    lines += [" ".join(text.ljust(width) for text, width in zip(line, widths)) for line in cells]
    return "\n".join(lines)


if __name__ == "__main__":
    unittest.main()
