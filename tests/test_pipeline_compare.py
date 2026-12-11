"""The comparison script on a synthetic reference set (see tests/compare.py).

Needs the same OCR tools as the other pipeline tests; runs in the built image through
tests/docker-smoke.sh and skips locally without them.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from pipeline import PipelineTestCase, add_mark, blank_sheet, body_lines, photo, text_page

COMPARE = Path(__file__).resolve().with_name("compare.py")


class ComparisonScriptTest(PipelineTestCase):
    def setUp(self):
        directory = Path(tempfile.mkdtemp(prefix="scansnap-pi-test."))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        self.reference = directory / "raw"
        self.output = directory / "comparison"
        letter = self.reference / "letter"
        letter.mkdir(parents=True)
        lines = body_lines(12)
        text_page(lines).image.save(letter / "p0001.pnm", "PPM")
        (letter / "p0001.txt").write_text("\n".join(lines) + "\n")
        blank_sheet().save(letter / "p0002.pnm", "PPM")  # A blank back side.
        stamp = self.reference / "stamp"
        stamp.mkdir()
        page = add_mark(photo(text_page(body_lines(6)), (30, 120, 180, 200)), (140, 220, 180, 240), (200, 30, 30))
        page.image.save(stamp / "p0001.pnm", "PPM")
        # Two corrected words that are not on the page lower the word accuracy.
        (stamp / "p0001.txt").write_text("\n".join(body_lines(6)) + "\nMISSING ABSENT\n")
        (stamp / "settings.json").write_text(json.dumps({"SCAN_MODE": "Color", "SCAN_RESOLUTION": "300"}))

    def compare(self, *variants: list[str]) -> dict:
        arguments = [sys.executable, str(COMPARE), str(self.reference), "--output", str(self.output)]
        for variant in variants:
            arguments += ["--variant", *variant]
        process = subprocess.run(arguments, capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertIn("| variant |", process.stdout)
        return json.loads((self.output / "report.json").read_text())

    def test_reports_each_variant_on_each_raw_page(self):
        report = self.compare(["gray", "SCAN_MODE=Gray"], ["color", "SCAN_MODE=Color"])
        rows = {(row["variant"], row["sheet"], row["page"]): row for row in report["pages"]}
        self.assertEqual(sorted(rows), sorted((variant, sheet, page) for variant in ("gray", "color")
                         for sheet, page in (("letter", "p0001"), ("letter", "p0002"), ("stamp", "p0001"))))
        for variant, page_mode in (("gray", "gray"), ("color", "color")):
            letter = rows[(variant, "letter", "p0001")]
            self.assertEqual(letter["status"], "ok")
            self.assertEqual(letter["page_mode"], page_mode)
            self.assertGreater(letter["bytes"], 10_000)
            self.assertGreater(letter["seconds"], 0)
            self.assertGreaterEqual(letter["word_accuracy"], 0.95)
            stamp = rows[(variant, "stamp", "p0001")]
            self.assertTrue(0.8 <= stamp["word_accuracy"] <= 42 / 44 + 1e-9, stamp)
            blank = rows[(variant, "letter", "p0002")]
            self.assertEqual(blank["status"], "dropped")
            self.assertIsNone(blank["word_accuracy"])
            self.assertTrue((self.output / letter["pdf"]).read_bytes().startswith(b"%PDF-"))

    def test_writes_side_by_side_view_per_page(self):
        report = self.compare(["before"], ["after", "SCAN_MODE=Gray"])
        self.assertEqual(sorted(report["views"]), ["letter/p0001", "letter/p0002", "stamp/p0001"])
        from PIL import Image
        for view in report["views"].values():
            with Image.open(self.output / view) as image:
                # Raw page, before and after: three portrait A4 panes side by side.
                self.assertGreater(image.width, 1.8 * image.height)


if __name__ == "__main__":
    unittest.main()
