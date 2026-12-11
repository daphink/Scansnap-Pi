"""OCRmyPDF plugin that derives the OCR image of a page.

The OCR image is used only for text recognition and never stored in the PDF. OCRmyPDF overlays
the recognised text on the Page image as the invisible text layer, so the OCR image must keep
the Page image's aspect ratio and report a DPI that matches its pixel size.

Tesseract binarises the OCR image adaptively (process.py passes --tesseract-thresholding).
"""
from __future__ import annotations

from ocrmypdf import hookimpl
from ocrmypdf.builtin_plugins import tesseract_ocr
from PIL import Image, ImageFilter, ImageOps

OCR_DPI = 300      # Tesseract works best at 300 dpi or more.
BORDER_PX = 10     # White margin around the text, also covering dark scan edges.
NOISE_RADIUS_PX = 0.5


def derive_ocr_image(image: Image.Image) -> Image.Image:
    """Grayscale, at least OCR_DPI, lightly smoothed against noise, with a white border of BORDER_PX."""
    dpi_x, dpi_y = (float(value) for value in image.info.get("dpi", (OCR_DPI, OCR_DPI)))
    ocr = image.convert("L")
    scale = OCR_DPI / min(dpi_x, dpi_y)
    if scale > 1:
        ocr = ocr.resize((round(ocr.width * scale), round(ocr.height * scale)), Image.Resampling.LANCZOS)
        dpi_x, dpi_y = dpi_x * ocr.width / image.width, dpi_y * ocr.height / image.height
    # Soften grain and sensor noise. A 3 px median filter eroded small print in measurements.
    ocr = ocr.filter(ImageFilter.GaussianBlur(NOISE_RADIUS_PX))
    if ocr.width > 2 * BORDER_PX and ocr.height > 2 * BORDER_PX:
        inner = ocr.crop((BORDER_PX, BORDER_PX, ocr.width - BORDER_PX, ocr.height - BORDER_PX))
        ocr = ImageOps.expand(inner, BORDER_PX, fill=255)
    ocr.info["dpi"] = (dpi_x, dpi_y)
    return ocr


@hookimpl
def filter_ocr_image(page, image: Image.Image) -> Image.Image:
    # This hook replaces the built-in one, which keeps images within Tesseract's size limits.
    return derive_ocr_image(tesseract_ocr.filter_ocr_image(page, image))
