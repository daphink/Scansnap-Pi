"""OCRmyPDF plugin that derives the OCR image of a page.

The OCR image is used only for text recognition and never stored in the PDF. OCRmyPDF overlays
the recognised text on the Page image as the invisible text layer, stretched to the page. The
OCR image gets a white border around the Page image's content, so the OCR engine below removes
that border from the recognised layout again: positions then match the Page image.

Tesseract binarises the OCR image adaptively (process.py passes --tesseract-thresholding).
"""
from __future__ import annotations

import re
from pathlib import Path

from ocrmypdf import hookimpl
from ocrmypdf.builtin_plugins import tesseract_ocr
from PIL import Image, ImageFilter, ImageOps

OCR_DPI = 300      # Tesseract works best at 300 dpi or more.
BORDER_PX = 10     # White margin added around the page for the OCR engine.
NOISE_RADIUS_PX = 0.5


def derive_ocr_image(image: Image.Image) -> Image.Image:
    """Grayscale, at least OCR_DPI, lightly smoothed against noise, with a white border of BORDER_PX
    added on every side (the page's own content is kept up to its edges)."""
    dpi_x, dpi_y = (float(value) for value in image.info.get("dpi", (OCR_DPI, OCR_DPI)))
    ocr = image.convert("L")
    scale = OCR_DPI / min(dpi_x, dpi_y)
    if scale > 1:
        ocr = ocr.resize((round(ocr.width * scale), round(ocr.height * scale)), Image.Resampling.LANCZOS)
        dpi_x, dpi_y = dpi_x * ocr.width / image.width, dpi_y * ocr.height / image.height
    # Soften grain and sensor noise. A 3 px median filter eroded small print in measurements.
    ocr = ocr.filter(ImageFilter.GaussianBlur(NOISE_RADIUS_PX))
    ocr = ImageOps.expand(ocr, BORDER_PX, fill=255)
    ocr.info["dpi"] = (dpi_x, dpi_y)
    return ocr


BBOX = re.compile(r"\bbbox (\d+) (\d+) (\d+) (\d+)")


def remove_border(hocr: str, width: int, height: int) -> str:
    """hOCR of a bordered OCR image as if recognised on the page without the border: every box
    moves by BORDER_PX and stays within the width x height page (the page box becomes the page)."""
    def shift(match: re.Match) -> str:
        left, top, right, bottom = (int(value) - BORDER_PX for value in match.groups())
        left, right = (min(max(value, 0), width) for value in (left, right))
        top, bottom = (min(max(value, 0), height) for value in (top, bottom))
        return f"bbox {left} {top} {right} {bottom}"
    return BBOX.sub(shift, hocr)


class BorderedTesseractOcrEngine(tesseract_ocr.TesseractOcrEngine):
    """Tesseract on the bordered OCR image, reporting positions on the page without the border."""

    @staticmethod
    def generate_hocr(input_file, output_hocr, output_text, options):
        tesseract_ocr.TesseractOcrEngine.generate_hocr(input_file, output_hocr, output_text, options)
        with Image.open(input_file) as image:
            width, height = image.width - 2 * BORDER_PX, image.height - 2 * BORDER_PX
        hocr = Path(output_hocr)
        hocr.write_text(remove_border(hocr.read_text(encoding="utf-8"), width, height), encoding="utf-8")

    @staticmethod
    def generate_pdf(input_file, output_pdf, output_text, options):
        raise NotImplementedError("The OCR image needs the hocr PDF renderer (--pdf-renderer hocr).")


@hookimpl
def get_ocr_engine():
    return BorderedTesseractOcrEngine()


@hookimpl
def filter_ocr_image(page, image: Image.Image) -> Image.Image:
    # This hook replaces the built-in one, which keeps images within Tesseract's size limits.
    return derive_ocr_image(tesseract_ocr.filter_ocr_image(page, image))
