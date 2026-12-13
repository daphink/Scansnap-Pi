"""Line shading: fold creases and the shading along the sheet edges, measured along their lines.

The iX500 scans a fold crease as an asymmetric shadow across the sheet: it darkens gradually over
2-10 mm by up to about 30 levels, then steps crisply back to paper (or near it) at the fold line,
sometimes followed by a second, shallower shadow. Along the sheet edges the backend crop leaves a
curl shadow band up to about 8 mm wide and a dark line right at the edge.

Such shading runs along a line across the sheet and changes only slowly along it; marks do not. So
it is measured for each distance across the line as the median along the line, over blocks of paper
pixels (no ink, thin strokes, protected fills or pictures), with crease profiles aligned at their
fold line (which is nearly straight). A pencil stroke along a crease is shorter than the median's
reach and a stroke crossing it covers a single block, so both keep their tone. Under fills and
pictures the shading is carried in from paper nearby only, and right at the sheet edge each column
keeps its own profile.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median

from PIL import Image, ImageChops, ImageFilter, ImageMath

from blank_page import components
from units import mm_to_px, px_to_mm

BLOCK_MM = 3            # Profiles across a line are averaged over blocks this long along it;
REACH_MM = 21           # their median is taken over blocks up to this far along the line either way,
WIDE_REACH_MM = 63      # or this far where paper is sparse,
MIN_BLOCKS = 5          # from at least this many blocks with paper.
COLUMN_MM = 1           # The gain follows the fold line in columns this long.
PAPER_SHARE = 0.4       # A block has paper when at least this share of its pixels are paper
STEP_SHARE = 0.1        # (this share suffices to find the fold line between words).
EDGE_MM = 12            # Edge shading is measured this far into the sheet from every edge;
EDGE_LINE_MM = 2        # this close to the edge, dark lines up to EDGE_INK levels are shading too.
INK = 60                # Pixels this much darker than the paper are ink (and INK_REACH_MM around them).
EDGE_INK = 100
INK_REACH_MM = 0.3
THIN_REACH_MM = 0.5     # Thin strokes (up to about 0.7 mm wide) are darker than the paper this far
THIN_DEPTH = 12         # away on both sides by at least this much (averaged over 3x3 pixels).
MAX_SHADE = 70          # Shading is corrected by at most this many levels.
DETECT_BLOCK_MM = 4     # Creases are found on blocks this long along the line and
DETECT_ROW_MM = 0.5     # this thin across it
DETECT_DEPTH = 5        # that are this much darker than the brightest paper within
DETECT_SIDE_MM = 15     # this distance on both sides,
DETECT_WANDER_MM = 1.5  # allowing the line to wander this much across,
CREASE_LENGTH = 0.8     # in at least this share of the blocks with paper (at least CREASE_PAPER of all)
CREASE_PAPER = 0.5
CREASE_WIDTH_MM = 16    # over rows at most this wide in all.
CREASE_BAND_MM = 12     # Creases are corrected this far beyond those rows.
STEP_MM = 0.15          # The fold line is the steepest brightening over this distance,
STEP_MIN = 8            # typically at least this many levels, found per column of COLUMN_MM;
STEP_TOLERANCE_MM = 0.1 # rows further than this from the fold's smooth course are stray,
STEP_NEAR_MM = 3        # the others are smoothed over this distance.
SOFT_MM = 0.35          # A crease darkens gradually on at least one side, unlike a printed band.
FILL_END_STEP = 9       # Fills in a band whose ends along the line step up less than this are shading.


@dataclass
class LineShading:
    """Gains that lift crease and edge shading to the surrounding paper, and where they apply."""
    size: tuple[int, int]
    column: int
    # Per direction (horizontal lines first): gain ("F") and band mask ("L"), at column resolution
    # along the lines and full resolution across them, or None.
    layers: list = field(default_factory=lambda: [None, None])

    def _parts(self, top: int, bottom: int, index: int, resample) -> Image.Image | None:
        width = self.size[0]
        found = None
        for horizontal, layer in zip((True, False), self.layers):
            if layer is None:
                continue
            image = layer[index]
            box = (0, top, width / self.column, bottom) if horizontal else (0, top / self.column, width, bottom / self.column)
            part = image.resize((width, bottom - top), resample, box=box)
            if found is None:
                found = part
            elif index == 0:
                found = ImageMath.lambda_eval(lambda args: args["a"] * args["b"], a=found, b=part)
            else:
                found = ImageChops.lighter(found, part)
        return found

    def gain(self, top: int, bottom: int) -> Image.Image | None:
        """Gain ("F", full width) for the rows top to bottom, or None."""
        return self._parts(top, bottom, 0, Image.Resampling.BILINEAR)

    def mask(self, top: int, bottom: int) -> Image.Image | None:
        """Mask ("L", full width) of crease and edge bands in the rows top to bottom, or None."""
        return self._parts(top, bottom, 1, Image.Resampling.NEAREST)


def thin_marks(luma: Image.Image, resolution: float, depth_needed=THIN_DEPTH) -> Image.Image:
    """Mask of thin strokes: pixels darker than the paper on both sides across them, in any
    direction. A crease steps back to paper on one side only, so its fold line is not a stroke."""
    soft = luma.filter(ImageFilter.BoxBlur(1))
    reach = max(1, round(mm_to_px(THIN_REACH_MM, resolution)))
    width, height = soft.size

    def shifted(dx: int, dy: int) -> Image.Image:
        canvas = Image.new("L", soft.size, 0)  # Beyond the sheet counts as dark: no stroke at its edge.
        canvas.paste(soft, (dx, dy))
        return canvas
    depth = None
    for first, second in (((reach, 0), (-reach, 0)), ((0, reach), (0, -reach))):
        sides = ImageChops.darker(shifted(*first), shifted(*second))
        found = ImageChops.subtract(sides, soft)
        depth = found if depth is None else ImageChops.lighter(depth, found)
    return depth.point(lambda value: 255 if value >= depth_needed else 0).filter(ImageFilter.MaxFilter(3))


def measure(luma: Image.Image, resolution: int, level: Image.Image, pictures: Image.Image, fills: Image.Image,
            brightest: Image.Image) -> tuple[LineShading, Image.Image]:
    """Line shading of a page, and the faint fills that remain content (not part of a crease or edge band).

    level ("F", per background cell) is the expected paper luminance; pictures, fills and brightest are
    per cell as well."""
    shading = LineShading(luma.size, max(1, round(mm_to_px(COLUMN_MM, resolution))))
    shading_fills = Image.new("L", fills.size)
    for index, horizontal in enumerate((True, False)):
        turn = (lambda image: image) if horizontal else (lambda image: image.transpose(Image.Transpose.TRANSPOSE))
        page = _Page(turn(luma), resolution, turn(level), turn(pictures), turn(fills), turn(brightest))
        # On a sheet shorter than two edge bands each band covers its half (a sliver has none).
        edge = min(max(1, round(mm_to_px(EDGE_MM, resolution))), page.height // 2)
        bands = page.crease_rows()
        if edge:
            bands += [(0, edge, -1, None), (page.height - edge, page.height, 1, None)]
        gain = Image.new("F", (page.columns, page.height), 1.0)
        mask = Image.new("L", (page.columns, page.height))
        used = False
        for top, bottom, side, core in bands:
            band_fills = page.shading_fills(top, bottom)
            factor = page.band_gain(top, bottom, side, ImageChops.subtract(page.fills, band_fills), core)
            if factor is None:
                continue
            used = True
            gain.paste(factor, (0, top))
            mask.paste(255, (0, top, page.columns, bottom))
            shading_fills = ImageChops.lighter(shading_fills, turn(band_fills))
        if used:
            shading.layers[index] = (turn(gain), turn(mask))
    return shading, ImageChops.subtract(fills, shading_fills)


class _Page:
    """One page turned so that the lines run horizontally."""

    def __init__(self, luma, resolution, level, pictures, fills, brightest):
        self.luma, self.resolution, self.level = luma, resolution, level
        self.pictures, self.fills, self.brightest = pictures, fills, brightest
        self.width, self.height = luma.size
        self.column = max(1, round(mm_to_px(COLUMN_MM, resolution)))
        self.block = self.column * max(1, round(BLOCK_MM / COLUMN_MM))
        self.blocks = -(-self.width // self.block)
        self.columns = -(-self.width // self.column)

    def _cells_rows(self, top: int, bottom: int) -> tuple[int, int]:
        scale = self.level.height / self.height
        return int(top * scale), min(self.level.height, int(bottom * scale) + 1)

    def crease_rows(self) -> list[tuple[int, int, int, tuple[int, int]]]:
        """Bands (top, bottom, 0, core) around fold creases: thin runs of rows (core, relative to top)
        that are darker than the paper on both sides across nearly the whole page."""
        box = max(1, round(self.resolution / 150))
        sample = self.luma.reduce(box)
        resolution = self.resolution / box
        level = self.level.resize(sample.size, Image.Resampling.BILINEAR)
        ink = _grow(ImageMath.lambda_eval(lambda args: (args["d"] < args["e"] - INK) * 255,
                                          d=sample.filter(ImageFilter.MinFilter(3)), e=level).convert("L"),
                    round(mm_to_px(INK_REACH_MM, resolution)))
        plain = ImageChops.invert(ImageChops.lighter(ink, self.pictures.resize(sample.size, Image.Resampling.NEAREST)))
        size = (max(1, round(mm_to_px(DETECT_BLOCK_MM, resolution))), max(1, round(mm_to_px(DETECT_ROW_MM, resolution))))
        values = _block_means(sample, plain, size)
        columns, rows = len(values[0]), len(values)
        row_mm = px_to_mm(size[1], resolution)
        side, wander = round(DETECT_SIDE_MM / row_mm), round(DETECT_WANDER_MM / row_mm)
        valid = [[value is not None for value in row] for row in values]
        dark = [[False] * columns for _ in range(rows)]
        for column in range(columns):
            line = [row[column] for row in values]
            for row, value in enumerate(line):
                if value is None:
                    continue
                above = [v for v in line[max(0, row - side):row] if v is not None]
                below = [v for v in line[row + 1:row + 1 + side] if v is not None]
                if above and below and min(max(above), max(below)) - value >= DETECT_DEPTH:
                    dark[row][column] = True
        edge = round(EDGE_MM / row_mm)
        crease = []
        for row in range(rows):
            near = range(max(0, row - wander), min(rows, row + wander + 1))
            paper = sum(any(valid[r][c] for r in near) for c in range(columns))
            shaded = sum(any(dark[r][c] for r in near) for c in range(columns))
            crease.append(edge <= row < rows - edge and paper >= CREASE_PAPER * columns
                          and shaded >= CREASE_LENGTH * paper)
        found, row = [], 0
        reach = mm_to_px(CREASE_BAND_MM, self.resolution)
        while row < rows:
            if not crease[row]:
                row += 1
                continue
            start = row
            while row < rows and crease[row]:
                row += 1
            if (row - start) * row_mm <= CREASE_WIDTH_MM:
                first, last = start * size[1] * box, row * size[1] * box
                top, bottom = max(0, round(first - reach)), min(self.height, round(last + reach))
                if found and top <= found[-1][1]:
                    top = found[-1][0]
                    first = min(first, top + found.pop()[3][0])
                found.append((top, bottom, 0, (first - top, last - top)))
        return found

    def shading_fills(self, top: int, bottom: int) -> Image.Image:
        """Mask of the fills that lie mostly within the band and whose ends along the line are
        gradual (the median step at their end cells): shading of the crease or edge, not
        highlighter, which ends abruptly. A cell is an end only where the fill does not continue
        diagonally either: where the shading's crisp side wanders across the cells, the fill just
        shifts by a row."""
        first, last = self._cells_rows(top, bottom)
        width, height = self.fills.size
        values, inside = list(self.brightest.getdata()), list(self.fills.getdata())
        excluded = list(self.pictures.getdata())
        found = [0] * len(values)
        for members in components(self.fills):
            if sum(first <= index // width < last for index in members) * 2 < len(members):
                continue
            steps = []
            for index in members:
                x, y = index % width, index // width
                for direction in (-1, 1):
                    if not 0 <= x + direction < width:
                        continue
                    beside = [index + direction + row * width for row in (-1, 0, 1) if 0 <= y + row < height]
                    if not any(inside[cell] for cell in beside) and not excluded[index + direction]:
                        steps.append(values[index + direction] - values[index])
            if not steps or median(steps) < FILL_END_STEP:
                for index in members:
                    found[index] = 255
        mask = Image.new("L", self.fills.size)
        mask.putdata(found)
        return mask

    def band_gain(self, top: int, bottom: int, side: int, fills: Image.Image, core) -> Image.Image | None:
        """Gain ("F", columns x rows) that lifts the shading in the rows top to bottom to the paper.
        side is 0 for a crease (with its darkest rows core), -1 or 1 for the band along the first or
        last row (a sheet edge)."""
        crop = self.luma.crop((0, top, self.width, bottom))
        height = bottom - top
        scale = self.level.height / self.height
        level = self.level.resize((self.width, height), Image.Resampling.BILINEAR,
                                  box=(0, top * scale, self.level.width, bottom * scale))
        darkest = crop.filter(ImageFilter.MinFilter(3))
        ink = ImageMath.lambda_eval(lambda args: (args["d"] < args["e"] - INK) * 255, d=darkest, e=level).convert("L")
        line = max(1, round(mm_to_px(EDGE_LINE_MM, self.resolution)))
        edge_rows = (0, 0, self.width, line) if side < 0 else (0, height - line, self.width, height)
        if side:
            edge_ink = ImageMath.lambda_eval(lambda args: (args["d"] < args["e"] - EDGE_INK) * 255,
                                             d=darkest, e=level).convert("L")
            ink.paste(edge_ink.crop(edge_rows), edge_rows[:2])
        thin = thin_marks(crop, self.resolution)
        # The fold line is found between the strokes of text too (antialiased edges barely matter).
        near_fold = ImageChops.invert(ImageChops.lighter(ink, thin))
        ink = _grow(ink, round(mm_to_px(INK_REACH_MM, self.resolution)))
        # Fills reach a little beyond their cells (the background is measured around them).
        content = ImageChops.lighter(self.pictures, fills).filter(ImageFilter.MaxFilter(5)).resize(
            (self.width, height), Image.Resampling.NEAREST, box=(0, top * scale, self.level.width, bottom * scale))
        protected = ImageChops.lighter(ink, content)
        excluded = ImageChops.lighter(protected, thin)
        if side:  # Right at the sheet edge thin dark lines and faint areas are shading, not marks.
            excluded.paste(ink.crop(edge_rows), edge_rows[:2])
        plain = ImageChops.invert(excluded)
        blocks = _block_means(crop, plain, (self.block, 1))
        columns = _block_means(crop, plain if side else near_fold, (self.column, 1), STEP_SHARE)
        per = self.block // self.column
        if side:
            steps = [0.0] * self.columns
        else:
            steps = self._fold_rows(columns, core)
            if steps is None:
                return None
        block_steps = [round(median(steps[index * per:(index + 1) * per])) for index in range(self.blocks)]
        if not side and not _gradual(_aligned(blocks, block_steps, 0), self.resolution):
            return None  # No gradual side: a printed band, not a fold.
        reach = max(1, round(REACH_MM / BLOCK_MM))
        wide = max(reach, round(WIDE_REACH_MM / BLOCK_MM))
        estimates = [_aligned(blocks, block_steps, index, reach, wide) for index in range(self.blocks)]
        # Under fills and pictures the shading is not measured; it is carried in from paper nearby
        # only, never from further away along the line, where it may be deeper (a highlighter
        # over a crease must not be lifted to paper).
        local, covered = estimates, None
        if content.getbbox():
            local = [_aligned(blocks, block_steps, index, reach, reach) for index in range(self.blocks)]
            covered = list(content.reduce((self.column, 1)).getdata())
        expected = list(level.reduce((self.column, 1)).getdata())
        # Right at the sheet edge the dark line varies in width along the edge: each column keeps its
        # own profile there (ink is still left out of it).
        own = range(0) if not side else range(0, line) if side < 0 else range(height - line, height)
        factors = [1.0] * (self.columns * height)
        for column in range(self.columns):
            # Blend the two nearest blocks' profiles, aligned at this column's fold line.
            position = (column + 0.5) / per - 0.5
            first = min(self.blocks - 1, max(0, int(position)))
            second = min(self.blocks - 1, first + 1)
            weight = min(1.0, max(0.0, position - first))
            for row in range(height):
                estimate = columns[row][column] if row in own else None
                if estimate is None:
                    known = []
                    found = local if covered and covered[row * self.columns + column] >= 128 else estimates
                    for index, share in ((first, 1 - weight), (second, weight)):
                        source = round(row - steps[column] + block_steps[index])
                        if share and 0 <= source < height and found[index][source] is not None:
                            known.append((found[index][source], share))
                    if known:
                        estimate = sum(value * share for value, share in known) / sum(share for _, share in known)
                if estimate is not None:
                    paper = expected[row * self.columns + column]
                    factors[row * self.columns + column] = paper / max(1.0, estimate, paper - MAX_SHADE)
        gain = Image.new("F", (self.columns, height))
        gain.putdata(factors)
        return gain

    def _fold_rows(self, columns: list[list], core: tuple[int, int]) -> list[float] | None:
        """Row of the fold line in each column, or None when there is none.

        The fold line is the steepest brightening near the darkest rows, in the direction in which
        the columns find most of it. A fold is nearly straight: text over it, or a stroke along it,
        gives stray rows, so only rows close to a smooth course fitted through all columns count,
        and columns without one follow that course."""
        height = len(columns)
        step = max(1, round(mm_to_px(STEP_MM, self.resolution)))
        wander = mm_to_px(DETECT_WANDER_MM, self.resolution)
        first, last = max(step, round(core[0] - wander)), min(height - step, round(core[1] + wander))
        found = {1: [], -1: []}
        for column in range(self.columns):
            line = [row[column] for row in columns]
            for sign in (1, -1):
                jumps = [(sign * (line[row + step] - line[row - step]), row) for row in range(first, last)
                         if line[row + step] is not None and line[row - step] is not None]
                jump, row = max(jumps) if jumps else (0, None)
                found[sign].append((jump, row) if jump >= STEP_MIN else None)
        best = max(found.values(), key=lambda entries: sum(entry[0] for entry in entries if entry))
        rows = [entry[1] if entry else None for entry in best]
        known = [row for row in rows if row is not None]
        if len(known) < MIN_BLOCKS:
            return [float(core[0] + core[1]) / 2] * self.columns
        center = median(known)
        rows = [row if row is not None and abs(row - center) <= wander else None for row in rows]
        tolerance = mm_to_px(STEP_TOLERANCE_MM, self.resolution)
        course = _fold_course(rows, (wander, 4 * tolerance, 2 * tolerance, tolerance))
        rows = [row if row is not None and abs(row - trend) <= tolerance else None for row, trend in zip(rows, course)]
        smoothed = _running_median(rows, round(STEP_NEAR_MM / COLUMN_MM))
        return [trend if row is None else row for row, trend in zip(smoothed, course)]


def _aligned(profiles: list[list], steps: list[int], index: int, reach: int | None = None,
             wide: int | None = None) -> list:
    """Profile of block index (rows of its own): for each row the median of all blocks' values
    (within reach blocks, or wide where there are too few) at the same distance from their fold line."""
    height, count = len(profiles), len(steps)
    nearby = (reach, wide) if reach is not None else (count,)
    found = []
    for row in range(height):
        estimate = None
        for distance in nearby:
            values = []
            for other in range(max(0, index - distance), min(count, index + distance + 1)):
                source = row + steps[other] - steps[index]
                if 0 <= source < height and profiles[source][other] is not None:
                    values.append(profiles[source][other])
            if len(values) >= MIN_BLOCKS:
                estimate = median(values)
                break
        found.append(estimate)
    return found


def _fold_course(rows: list, limits) -> list[float]:
    """Smooth course (a parabola) through the known rows, fitted repeatedly to the rows within
    each of the shrinking limits of the previous fit."""
    count = len(rows)
    known = [(index, row) for index, row in enumerate(rows) if row is not None]
    used = known
    curve = [median(row for _, row in known)] * count
    for limit in limits:
        if len(used) < 3:
            break
        coefficients = _parabola([(2 * index / max(1, count - 1) - 1, row) for index, row in used])
        if coefficients is None:
            break
        a, b, c = coefficients
        curve = [a + b * t + c * t * t for t in (2 * index / max(1, count - 1) - 1 for index in range(count))]
        used = [(index, row) for index, row in known if abs(row - curve[index]) <= limit]
    return curve


def _parabola(points: list[tuple[float, float]]) -> tuple[float, float, float] | None:
    """Least-squares parabola a + b t + c t² through the points (t, value), or None."""
    sums = [sum(t ** power for t, _ in points) for power in range(5)]
    targets = [sum(value * t ** power for t, value in points) for power in range(3)]
    matrix = [[sums[row + column] for column in range(3)] + [targets[row]] for row in range(3)]
    for pivot in range(3):
        best = max(range(pivot, 3), key=lambda row: abs(matrix[row][pivot]))
        if abs(matrix[best][pivot]) < 1e-9:
            return None
        matrix[pivot], matrix[best] = matrix[best], matrix[pivot]
        for row in range(3):
            if row != pivot:
                factor = matrix[row][pivot] / matrix[pivot][pivot]
                matrix[row] = [value - factor * base for value, base in zip(matrix[row], matrix[pivot])]
    return tuple(matrix[row][3] / matrix[row][row] for row in range(3))


def _running_median(values: list, reach: int) -> list:
    """Median of the known values (not None) up to reach positions either way, or None."""
    found = []
    for index in range(len(values)):
        near = [value for value in values[max(0, index - reach):index + reach + 1] if value is not None]
        found.append(median(near) if near else None)
    return found


def _gradual(profile: list, resolution: int) -> bool:
    """Whether the profile's darkest part is reached gradually from at least one side."""
    known = [value for value in profile if value is not None]
    if not known:
        return False
    paper, darkest = max(known), min(known)
    depth = paper - darkest
    if depth < DETECT_DEPTH:
        return False
    center = profile.index(darkest)
    for direction in (1, -1):
        deep = shallow = None
        row = center
        while 0 <= row < len(profile):
            value = profile[row]
            if value is not None:
                if deep is None and paper - value <= 0.75 * depth:
                    deep = row
                if paper - value <= 0.25 * depth:
                    shallow = row
                    break
            row += direction
        if deep is not None and shallow is not None and px_to_mm(abs(shallow - deep), resolution) >= SOFT_MM:
            return True
    return False


def _block_means(image: Image.Image, plain: Image.Image, size: tuple[int, int], share=PAPER_SHARE) -> list[list]:
    """Mean of the plain pixels per block of size (width, height), as rows of values (None where a
    block has too little paper)."""
    measured = ImageMath.lambda_eval(lambda args: args["v"] * args["p"] / 255, v=image, p=plain)
    totals = measured.reduce(size)
    shares = plain.convert("F").reduce(size)
    width = totals.width
    data, counts = list(totals.getdata()), list(shares.getdata())
    return [[data[index] * 255 / counts[index] if counts[index] >= share * 255 else None
             for index in range(row * width, (row + 1) * width)] for row in range(totals.height)]


def _grow(mask: Image.Image, pixels: int) -> Image.Image:
    """Grow mask by about pixels in every direction."""
    if pixels < 1:
        return mask
    return mask.filter(ImageFilter.BoxBlur(pixels)).point(lambda value: 255 if value else 0)
