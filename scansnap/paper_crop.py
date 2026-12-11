"""Paper crop and straightening: find the physical sheet on a raw page, rotate it straight and
trim the scanner background around it, so the page keeps the sheet's real size.

The sheet is found by its contrast with the darker scanner background. Without visible
background (for example after the scanner's own cropping) the page is returned unchanged.
"""
from __future__ import annotations

import math
from statistics import median

from PIL import Image, ImageFilter

from units import mm_to_px

DETECT_DPI = 100          # Resolution of the sample used to find the sheet edges
MIN_CONTRAST = 48         # Paper must be at least this much lighter than the scanner background
MIN_SHEET_MM = 25         # Smaller pages are not searched for a sheet
MAX_SKEW_DEGREES = 15     # Larger angles are treated as a failed detection
MIN_SKEW_DEGREES = 0.05   # Smaller angles are left alone
EDGE_TOLERANCE_PX = 2     # Sample pixels an edge point may be off its fitted line
MIN_EDGE_SHARE = 0.5      # Share of edge points that must lie on the line for a usable edge
INSET_MM = 0.5            # Trimmed inside each detected edge to drop its blurred border


def straighten_and_crop(image: Image.Image, resolution: int) -> Image.Image:
    """Return the sheet on the page, straightened and trimmed to its edges (Paper crop)."""
    if min(image.size) < mm_to_px(MIN_SHEET_MM, resolution):
        return image
    sample, scale = _sample(image, resolution)
    tones = _tones(sample)
    if tones is None:
        return image
    paper, background = tones
    edges = _edges(_paper_mask(sample, paper, background))
    angles = [edge.angle for edge in edges.values() if edge.angle is not None]
    if not angles:
        return image
    angle = median(angles)
    if abs(angle) > MAX_SKEW_DEGREES:
        return image
    if abs(angle) >= MIN_SKEW_DEGREES:
        fill = background if image.mode == "L" else (background,) * 3
        image = image.rotate(-angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=fill)
        sample, scale = _sample(image, resolution)
        edges = _edges(_paper_mask(sample, paper, background))
    return _crop(image, edges, scale, resolution)


class _Edge:
    """Edge points of one sheet side in sample pixels: (position along the side, distance from the
    frame). A fitted line gives the angle; the median gives the crop position."""

    def __init__(self, points, sign):
        self.points = points
        self.angle = None
        if len(points) < 10:
            return
        slope, offset = _fit(points)
        fitting = [(t, s) for t, s in points if abs(s - (slope * t + offset)) <= EDGE_TOLERANCE_PX]
        if len(fitting) < MIN_EDGE_SHARE * len(points):
            return
        slope, _ = _fit(fitting)
        self.points = fitting
        self.angle = sign * math.degrees(math.atan(slope))

    def position(self) -> float:
        """Typical distance of the straight edge from the frame. Where the sheet ran past the
        capture area, a thin wedge of background can remain at that corner."""
        return median(s for _, s in self.points)


def _fit(points):
    count = len(points)
    mean_t = sum(t for t, _ in points) / count
    mean_s = sum(s for _, s in points) / count
    spread = sum((t - mean_t) ** 2 for t, _ in points)
    if not spread:
        return 0.0, mean_s
    slope = sum((t - mean_t) * (s - mean_s) for t, s in points) / spread
    return slope, mean_s - slope * mean_t


def _sample(image: Image.Image, resolution: int):
    scale = min(1.0, DETECT_DPI / max(1, resolution))
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    return image.convert("L").resize(size, Image.Resampling.BOX), image.width / size[0]


def _tones(sample: Image.Image):
    """(paper, background) tones, or None without a clearly darker background at the frame."""
    histogram = sample.histogram()
    paper = _percentile(histogram, 0.9)
    width, height = sample.size
    ring = Image.new("L", (2 * (width + height), 2))
    ring.paste(sample.crop((0, 0, width, 2)), (0, 0))
    ring.paste(sample.crop((0, height - 2, width, height)), (width, 0))
    ring.paste(sample.crop((0, 0, 2, height)).transpose(Image.Transpose.ROTATE_90), (2 * width, 0))
    ring.paste(sample.crop((width - 2, 0, width, height)).transpose(Image.Transpose.ROTATE_90),
               (2 * width + height, 0))
    background = _percentile(ring.histogram(), 0.05)
    if paper - background < MIN_CONTRAST:
        return None
    return paper, background


def _percentile(histogram, share):
    target = share * sum(histogram)
    seen = 0
    for value, count in enumerate(histogram):
        seen += count
        if seen >= target:
            return value
    return 255


def _paper_mask(sample: Image.Image, paper: int, background: int) -> Image.Image:
    """Paper-toned pixels white; small specks of either tone removed."""
    middle = (paper + background) // 2
    mask = sample.point(lambda value: 255 if value > middle else 0)
    return mask.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))


def _edges(mask: Image.Image) -> dict[str, _Edge]:
    """First paper pixel seen from each frame side, per row or column, over the middle of the sheet.
    Points touching the frame are left out: the sheet runs past the frame there."""
    width, height = mask.size
    rows = [mask.crop((0, y, width, y + 1)).getbbox() for y in range(height)]
    columns = [mask.crop((x, 0, x + 1, height)).getbbox() for x in range(width)]
    sheet_rows = [y for y, box in enumerate(rows) if box]
    sheet_columns = [x for x, box in enumerate(columns) if box]
    if not sheet_rows or not sheet_columns:
        return {}

    def middle(indices):
        first, last = indices[0], indices[-1]
        margin = (last - first) * 0.2
        return [index for index in indices if first + margin <= index <= last - margin]

    left, right, top, bottom = [], [], [], []
    for y in middle(sheet_rows):
        x0, _, x1, _ = rows[y]
        if x0 > 0:
            left.append((y, x0))
        if x1 < width:
            right.append((y, width - x1))
    for x in middle(sheet_columns):
        _, y0, _, y1 = columns[x]
        if y0 > 0:
            top.append((x, y0))
        if y1 < height:
            bottom.append((x, height - y1))
    # A sheet turned counterclockwise has a left edge leaning right going down (positive slope).
    return {"left": _Edge(left, 1), "right": _Edge(right, -1), "top": _Edge(top, -1),
            "bottom": _Edge(bottom, 1)}


def _crop(image: Image.Image, edges: dict[str, _Edge], scale: float, resolution: int) -> Image.Image:
    inset = mm_to_px(INSET_MM, resolution)
    found = {side: edge.position() * scale + inset for side, edge in edges.items() if edge.angle is not None}
    if not found:
        return image
    left = round(found.get("left", 0))
    top = round(found.get("top", 0))
    right = image.width - round(found.get("right", 0))
    bottom = image.height - round(found.get("bottom", 0))
    if right - left < image.width / 4 or bottom - top < image.height / 4:
        return image
    return image.crop((left, top, right, bottom))
