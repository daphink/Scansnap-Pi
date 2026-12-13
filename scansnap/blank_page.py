"""Blank page detection on the prepared Page image.

Originals are shredded after scanning, so a page counts as blank only when practically nothing remains
after Paper smoothing and Show-through removal: no mark larger than a speck of dust. Faint
pencil notes, small stamps and single handwritten marks keep a page. Punch holes and a thin band along
the sheet edges (scanner background remnants) are not content.
"""
from __future__ import annotations

from PIL import Image, ImageChops, ImageFilter

from units import mm_to_px, px_to_mm

# A pixel is a mark when one channel differs from the paper tone by at least this many levels, averaged
# over its 3x3 neighbourhood. Paper smoothing snaps paper and blurred show-through to the paper tone, so
# the remaining deviation is content, down to faint pencil.
MARK_LEVELS = 16
# Wide faint marks (highlighter in grayscale) are fainter still but cover whole areas: cells of
# FAINT_CELL_MM that differ by FAINT_LEVELS on average, in blocks of at least 3x3 cells.
FAINT_LEVELS = 8
FAINT_CELL_MM = 0.5
# Specks narrower than this are dust or noise, not content (morphological opening).
SPECK_MM = 0.25
# Ignore this band along the sheet edges: remnants of the scanner background and the sheet's edge shadow.
EDGE_BAND_MM = 2.0
# Grid on which marks are grouped into connected components.
CELL_MM = 0.5
# Punch holes: roughly round, filled components of this diameter near a sheet edge.
HOLE_DIAMETER_MM = (4.0, 9.0)
HOLE_EDGE_DISTANCE_MM = 30.0
HOLE_FILL = (0.55, 0.95)
# A page narrower or shorter than this is no sheet: the backend's crop (--swcrop) leaves slivers of a
# few pixels where it finds no sheet edge, on blank back sides. The smallest documents (receipts,
# tickets) are several times larger.
MIN_SHEET_MM = 10.0
# BLANK_STDDEV (the profile's blank page threshold, 0 = off) -> largest total mark area in mm² of a
# blank page: the default 6 allows 0.5 mm², the maximum 30 allows 2.5 mm².
MM2_PER_THRESHOLD_STEP = 1 / 12


def paper_tone(image: Image.Image) -> tuple[int, ...]:
    """Most frequent level per channel: Paper smoothing snaps the paper to one tone."""
    return tuple(max(range(256), key=band.histogram().__getitem__) for band in image.split())


def mark_mask(image: Image.Image, resolution: int) -> Image.Image:
    """Mode "L" mask (255 = mark) of pixels that differ clearly from the paper, without specks and edge band."""
    if image.mode not in {"L", "RGB"}:
        image = image.convert("L")
    deviation = None
    for band, tone in zip(image.split(), paper_tone(image)):
        band_deviation = band.point(lambda value, tone=tone: abs(value - tone))
        deviation = band_deviation if deviation is None else ImageChops.lighter(deviation, band_deviation)
    mask = deviation.filter(ImageFilter.BoxBlur(1)).point(lambda value: 255 if value >= MARK_LEVELS else 0)
    size = max(3, round(mm_to_px(SPECK_MM, resolution)) | 1)
    mask = mask.filter(ImageFilter.MinFilter(size)).filter(ImageFilter.MaxFilter(size))
    factor = max(1, round(mm_to_px(FAINT_CELL_MM, resolution)))
    faint = deviation.reduce(factor).point(lambda value: 255 if value >= FAINT_LEVELS else 0)
    faint = faint.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))
    mask = ImageChops.lighter(mask, faint.resize(mask.size, Image.Resampling.NEAREST,
                                                 box=(0, 0, mask.width / factor, mask.height / factor)))
    band = round(mm_to_px(EDGE_BAND_MM, resolution))
    clean = Image.new("L", mask.size, 0)
    if mask.width > 2 * band and mask.height > 2 * band:
        clean.paste(mask.crop((band, band, mask.width - band, mask.height - band)), (band, band))
    return clean


def components(cells: Image.Image) -> list[list[int]]:
    """4-connected components of non-zero cells, as lists of cell indexes."""
    width, height = cells.size
    values = list(cells.getdata())
    seen = bytearray(len(values))
    found = []
    for start, value in enumerate(values):
        if not value or seen[start]:
            continue
        seen[start] = 1
        stack, members = [start], []
        while stack:
            index = stack.pop()
            members.append(index)
            x, y = index % width, index // width
            for neighbour, inside in ((index - 1, x > 0), (index + 1, x < width - 1),
                                      (index - width, y > 0), (index + width, y < height - 1)):
                if inside and values[neighbour] and not seen[neighbour]:
                    seen[neighbour] = 1
                    stack.append(neighbour)
        found.append(members)
    return found


def is_punch_hole(members: list[int], width: int, height: int, cell_mm: float) -> bool:
    xs = [index % width for index in members]
    ys = [index // width for index in members]
    box_w = (max(xs) - min(xs) + 1) * cell_mm
    box_h = (max(ys) - min(ys) + 1) * cell_mm
    low, high = HOLE_DIAMETER_MM
    if not (low <= box_w <= high and low <= box_h <= high and max(box_w, box_h) <= 1.3 * min(box_w, box_h)):
        return False
    fill = len(members) * cell_mm * cell_mm / (box_w * box_h)
    if not HOLE_FILL[0] <= fill <= HOLE_FILL[1]:
        return False
    edge_distance = min(min(xs), min(ys), width - 1 - max(xs), height - 1 - max(ys)) * cell_mm
    return edge_distance <= HOLE_EDGE_DISTANCE_MM


def mark_area_mm2(image: Image.Image, resolution: int) -> float:
    """Total area of the marks on a prepared Page image in mm², punch holes not counted."""
    mask = mark_mask(image, resolution)
    pixel_mm2 = px_to_mm(1, resolution) ** 2
    if not mask.getbbox():
        return 0.0
    factor = max(1, round(mm_to_px(CELL_MM, resolution)))
    cells = mask.reduce(factor)  # Mean per cell: the share of mark pixels in it.
    cell_mm = px_to_mm(factor, resolution)
    values = cells.getdata()
    area = 0.0
    for members in components(cells):
        if not is_punch_hole(members, cells.width, cells.height, cell_mm):
            area += sum(values[index] for index in members) / 255 * factor * factor * pixel_mm2
    return area


def is_sliver(size: tuple[int, int], resolution: int) -> bool:
    """Whether a captured page of this size (pixels) is too small to be a sheet; such a page is blank."""
    return px_to_mm(min(size), resolution) < MIN_SHEET_MM


def is_blank(image: Image.Image, resolution: int, threshold: float) -> bool:
    """Whether a prepared Page image is blank. threshold is BLANK_STDDEV; 0 or less keeps every page."""
    if threshold <= 0:
        return False
    return mark_area_mm2(image, resolution) <= threshold * MM2_PER_THRESHOLD_STEP
