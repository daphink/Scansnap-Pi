"""Checks that the pipeline test helpers read PDFs correctly, using PDFs with known content."""
from __future__ import annotations

import io
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from pipeline import PdfPage, PipelineTestCase, add_mark, body_lines, skewed, text_page, textured


def unique_pdf(directory: Path) -> Path:
    handle, name = tempfile.mkstemp(".pdf", dir=directory)
    os.close(handle)
    return Path(name)


class PdfInspectionTest(PipelineTestCase):
    def setUp(self):
        self.directory = Path(tempfile.mkdtemp(prefix="scansnap-pi-test."))
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)

    def pdf_from(self, image: Image.Image, **save) -> PdfPage:
        import img2pdf
        buffer = io.BytesIO()
        image.save(buffer, **save)
        path = unique_pdf(self.directory)
        path.write_bytes(img2pdf.convert(buffer.getvalue()))
        return PdfPage(path, 1)

    def test_reads_jpeg_quality_and_page_mode(self):
        for mode, page_mode in (("L", "gray"), ("RGB", "color")):
            for quality in (55, 85):
                with self.subTest(mode=mode, quality=quality):
                    page = self.pdf_from(Image.new(mode, (300, 200), 128), format="JPEG", quality=quality,
                                         dpi=(100, 100))
                    self.assertPageImage(page, encoding="jpeg", page_mode=page_mode,
                                         jpeg_quality=(quality, quality), lossless=False)
                    self.assertPageSizeMm(page, (76.2, 50.8), tolerance_mm=0.1)

    def test_bilevel_png_is_lossless_black_and_white(self):
        page = self.pdf_from(Image.new("1", (100, 100), 1), format="PNG")
        self.assertPageImage(page, page_mode="bw", lossless=True)

    def test_jbig2_with_symbol_dictionary_counts_as_lossy(self):
        import pikepdf
        for with_globals in (False, True):
            with self.subTest(with_globals=with_globals):
                pdf = pikepdf.new()
                image = pdf.make_stream(b"\0", Type=pikepdf.Name.XObject, Subtype=pikepdf.Name.Image, Width=8, Height=8,
                             ColorSpace=pikepdf.Name.DeviceGray, BitsPerComponent=1,
                             Filter=pikepdf.Name.JBIG2Decode)
                if with_globals:
                    image.DecodeParms = pikepdf.Dictionary(JBIG2Globals=pdf.make_stream(b"\0"))
                page = pdf.add_blank_page()
                page.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=image))
                page.Contents = pdf.make_stream(b"q 8 0 0 8 0 0 cm /Im0 Do Q")
                path = self.directory / "jbig2.pdf"
                pdf.save(path)
                self.assertPageImage(PdfPage(path, 1), encoding="jbig2", page_mode="bw",
                                     jbig2_lossless=not with_globals, lossless=not with_globals)


class RenderedPageTest(PipelineTestCase):
    """Measurements on rendered pages, checked against raw pages with known properties."""

    def setUp(self):
        self.directory = Path(tempfile.mkdtemp(prefix="scansnap-pi-test."))
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)

    def pdf_of(self, raw) -> PdfPage:
        import img2pdf
        buffer = io.BytesIO()
        raw.image.save(buffer, format="PNG", dpi=(raw.dpi, raw.dpi))
        path = unique_pdf(self.directory)
        path.write_bytes(img2pdf.convert(buffer.getvalue()))
        return PdfPage(path, 1)

    def test_background_uniformity_separates_plain_from_textured_paper(self):
        plain = self.pdf_of(text_page(body_lines(), dpi=150, paper=(250, 245, 200)))
        rough = self.pdf_of(textured(text_page(body_lines(), dpi=150), amplitude=30))
        self.assertBackgroundUniform(plain, max_stddev=1)
        self.assertPaperColor(plain, (250, 245, 200), tolerance=3)
        with self.assertRaises(AssertionError):
            self.assertBackgroundUniform(rough, max_stddev=4)

    def test_residual_skew_measures_rotated_text(self):
        for degrees in (0, 1.5, -3):
            with self.subTest(degrees=degrees):
                page = self.pdf_of(skewed(text_page(body_lines(30), dpi=150), degrees))
                self.assertAlmostEqual(page.measure_skew(), degrees, delta=0.3)
        self.assertSkewBelow(page, 3.3)
        with self.assertRaises(AssertionError):
            self.assertSkewBelow(page, 1)

    def test_marks_are_found_only_where_drawn(self):
        raw = add_mark(text_page(body_lines(3), dpi=150), (150, 250, 170, 260), (30, 60, 200))
        raw = add_mark(raw, (30, 250, 50, 252), (190, 190, 190))
        page = self.pdf_of(raw)
        self.assertMarkPresent(page, (145, 245, 175, 265), color=(30, 60, 200))
        self.assertMarkPresent(page, (25, 245, 55, 255), darker_than=220)
        self.assertMarkAbsent(page, (145, 200, 175, 230))
        with self.assertRaises(AssertionError):
            self.assertMarkPresent(page, (25, 245, 55, 255), color=(30, 60, 200))


if __name__ == "__main__":
    unittest.main()
