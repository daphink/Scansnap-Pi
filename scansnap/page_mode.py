"""Page mode selection for automatic Scan mode, and black-and-white conversion.

Both work on the prepared Page image (see page_image.py): paper is already plain, Show-through
is gone and ink is normalised, so what remains is page content. Uncertainty resolves towards
more information: black and white only for clearly printed, high-contrast pages.
"""
from __future__ import annotations

from PIL import Image, ImageChops, ImageFilter, ImageMath, ImageStat

from page_image import WHITE_SPREAD

MM_PER_INCH = 25.4

ANALYSIS_DPI = 300      # Pages are judged at about this resolution.
DARK = 64               # Ink core: darker than this.
MIDTONE_LIGHT = 240     # Visible neutral tones (midtones and faint marks) lie between DARK and this.
EDGE_REACH_MM = 0.25    # Midtones this close to ink are its antialiased or blurred edge.
GRAY_AREA_MM2 = 1.0     # This much midtone area away from ink makes a grayscale page.
CHROMA = 20             # Colored: channel spread at least this,
NEAR_BLACK = 30         # and not so dark that the spread is noise.
CHANNEL_SHIFT_MM = 0.1  # Color channels may be misaligned by about this much.
COLOR_AREA_MM2 = 0.2    # This much colored area (or colored paper) makes a color page.
THRESHOLD_WINDOW_MM = 2.0  # Black and white: each pixel is compared with its surroundings this wide,
SAUVOLA_K = 0.1            # with this sensitivity (lower keeps fainter marks);
ALWAYS_BLACK = 150         # tones darker than this are always black (the former fixed threshold).


def _area_mm2(mask: Image.Image, resolution: float) -> float:
    """Area of the set pixels of mask, without isolated single pixels (noise)."""
    neighbours = mask.filter(ImageFilter.BoxBlur(1)).point(lambda value: 255 if value >= 85 else 0)
    pixels = ImageChops.darker(mask, neighbours).histogram()[255]
    return pixels * (MM_PER_INCH / resolution) ** 2


def _grow(mask: Image.Image, pixels: int) -> Image.Image:
    """Grow mask by pixels in every direction (repeated 3x3 steps are faster than one large filter)."""
    for _ in range(max(1, pixels)):
        mask = mask.filter(ImageFilter.MaxFilter(3))
    return mask


def _has_midtones(luma: Image.Image, resolution: float) -> bool:
    """Whether the page holds neutral midtones that are not just the edges of ink."""
    near_ink = _grow(luma.point(lambda value: 255 if value < DARK else 0),
                     round(EDGE_REACH_MM * resolution / MM_PER_INCH))
    # Averaged over 3x3 pixels, so grain and specks of Show-through left on the paper do not count.
    midtones = luma.filter(ImageFilter.BoxBlur(1)).point(lambda value: 255 if DARK <= value < MIDTONE_LIGHT else 0)
    return _area_mm2(ImageChops.subtract(midtones, near_ink), resolution) >= GRAY_AREA_MM2


def _paper_is_colored(sample: Image.Image) -> bool:
    """Whether the paper (most of the page) kept a tint in the Page image."""
    paper = ImageStat.Stat(sample).median
    return max(paper) - min(paper) > WHITE_SPREAD


def _has_color(sample: Image.Image, resolution: float) -> bool:
    """Whether the page holds colored content or colored paper.

    Color channels sampled slightly apart give black ink colored fringes. A pixel counts as
    colored only when no neutral tone fits every channel within its neighbourhood, so fringes,
    and sensor noise, do not count while strokes wider than the neighbourhood do."""
    if _paper_is_colored(sample):
        return True
    size = 2 * max(1, round(CHANNEL_SHIFT_MM * resolution / MM_PER_INCH)) + 1
    bands = sample.split()
    lows = [band.filter(ImageFilter.MinFilter(size)) for band in bands]
    highs = [band.filter(ImageFilter.MaxFilter(size)) for band in bands]
    # Distance between the highest channel minimum and the lowest channel maximum.
    chroma = ImageChops.subtract(ImageChops.lighter(ImageChops.lighter(lows[0], lows[1]), lows[2]),
                                 ImageChops.darker(ImageChops.darker(highs[0], highs[1]), highs[2]))
    colored = ImageChops.darker(chroma.point(lambda value: 255 if value >= CHROMA else 0),
                                sample.convert("L").point(lambda value: 255 if value >= NEAR_BLACK else 0))
    return _area_mm2(colored, resolution) >= COLOR_AREA_MM2


def choose_page_mode(page_image: Image.Image, resolution: int) -> str:
    """Page mode ("Color", "Gray" or "Lineart") for a prepared color Page image."""
    # Judged at about 300 dpi: 600 dpi pages are averaged down, which also lowers sensor noise.
    factor = max(1, round(resolution / ANALYSIS_DPI))
    sample = page_image.reduce(factor) if factor > 1 else page_image
    if _has_color(sample, resolution / factor):
        return "Color"
    if _has_midtones(sample.convert("L"), resolution / factor):
        return "Gray"
    return "Lineart"


def binarise(page_image: Image.Image, resolution: int) -> Image.Image:
    """Black-and-white page from a prepared Page image, with an adaptive (Sauvola) threshold.

    A pixel is black when it is darker than its surroundings by enough contrast, so faint pencil
    marks and pale rules on plain paper stay; tones that a fixed threshold made black stay black."""
    luma = page_image.convert("L")
    radius = max(1, round(THRESHOLD_WINDOW_MM / 2 * resolution / MM_PER_INCH))
    mean = luma.filter(ImageFilter.BoxBlur(radius))
    # Mean absolute deviation from the local mean, an 8-bit stand-in for the standard deviation.
    deviation = ImageChops.difference(luma, mean).filter(ImageFilter.BoxBlur(radius))
    threshold = ImageMath.lambda_eval(
        lambda args: args["m"] * (1 + SAUVOLA_K * (args["d"] * 1.25 / 128 - 1)), m=mean.convert("F"), d=deviation.convert("F")
    ).convert("L")
    threshold = ImageChops.lighter(threshold, Image.new("L", luma.size, ALWAYS_BLACK))
    # Black (0) where the pixel is darker than its threshold, white elsewhere.
    return ImageChops.subtract(threshold, luma).point(lambda value: 0 if value else 255, mode="1")
