"""Page image preparation: Paper smoothing, Show-through removal, contrast and light sharpening.

The Page image keeps every visible mark of the sheet. Only paper-like areas change: uneven shading
and grain become one even paper tone (white for white paper), fold creases and the shading along
the sheet edges flatten into it (see line_shading.py), and faint, blurred Show-through from the
reverse side disappears. Ink is normalised to a solid dark tone and lightly sharpened. Color and
grayscale pages are never binarised.
"""
from __future__ import annotations

from statistics import median

from PIL import Image, ImageChops, ImageFilter, ImageMath

from blank_page import components
from line_shading import measure as measure_line_shading, thin_marks
from units import mm_to_px, px_to_mm

CELL_MM = 1.35          # Background is estimated from the brightest pixel per cell of about this size.
SMOOTH_RADIUS_MM = 4    # Paper shading is smoothed over about this distance;
FILL_RADIUS_MM = 15     # under ink and pictures it is filled in from paper this far away.
SHADE_RANGE = 60        # Cells this much darker than the page's paper tone are not paper.
WHITE_PAPER = 200       # Light paper (every channel at least this)
WHITE_SPREAD = 16       # with a channel spread up to this becomes white; other paper keeps its tone.
SNAP_FULL = 22          # Pixels this close to the paper tone become paper,
SNAP_NONE = 36          # pixels this far away are kept; in between they fade.
GRAIN_FULL = 8          # Near sharp marks only grain this close to the paper tone becomes paper.
GRAIN_NONE = 14
SHARP_SLOPE = 4         # Edges of sharp marks rise by at least this many levels per pixel (at 300 dpi)
SHARP_RATIO = 2.4       # and this many times as steeply as after blurring three times as much.
SHARP_REACH_MM = 0.3    # Sharp marks protect faint content up to this distance.
INK_CONTRAST = 90       # Ink is at least this much darker than paper;
INK_CORE = 0.2          # the darkest fifth of it becomes black,
MAX_BLACK = 110         # but no tone lighter than this (pencil-only pages stay pencil gray).
NEUTRAL_FULL = 24        # Pixels with a channel spread up to this are stretched fully,
NEUTRAL_NONE = 48        # from this on not at all.
SHARPEN_PERCENT = 60
PICTURE_DEPTH = 40      # Cells whose brightest pixel is this far below the paper hold no paper;
PICTURE_TINT = 5        # pictures of such cells grow into neighbours this far below the paper
PICTURE_GROWTH_MM = 40  # by up to this distance.
FILL_DEPTH = 8          # Areas of cells this far below the paper are a faint fill (highlighter, pale shading)
FILL_STEP = 6           # when at least half their outline steps up this much to the next cell
FILL_MIN_MM2 = 8        # and they cover at least this many mm² (Show-through of bold print covers less).
FILL_FULL = 4           # Inside fills only pixels whose 3x3 neighbourhood is this close to the paper
FILL_NONE = 8           # tone become paper (fading out up to this), so a fill keeps its tone and grain.
BAND_THIN_DEPTH = 10    # In crease and edge bands thin strokes this far below the paper on both sides stay.
MARGIN_MM = 1.5         # Overlap between strips for filters.
STRIP_ROWS = 128        # Full-resolution work is done in strips to limit memory on the Pi.


def _max_pool(image: Image.Image) -> Image.Image:
    """Halve the size, keeping the brightest pixel of each 2x2 block (and its neighbours)."""
    pooled = image.filter(ImageFilter.MaxFilter(3))
    return pooled.resize((max(1, image.width // 2), max(1, image.height // 2)), Image.Resampling.NEAREST)


def _brightest_cells(luma: Image.Image, resolution: int) -> tuple[Image.Image, int]:
    """Brightest luminance per cell (paper between ink), and the cell size in pixels."""
    box = max(1, round(resolution / 150))
    brightest = luma.reduce(box)  # Averaging first keeps single grain pixels from dominating.
    cell = box
    while px_to_mm(cell, resolution) < CELL_MM:
        brightest = _max_pool(brightest)
        cell *= 2
    return brightest, cell


def _fill_background(brightest: Image.Image, paper: int, cell_mm: float, radii=(SMOOTH_RADIUS_MM, FILL_RADIUS_MM),
                     excluded: Image.Image | None = None) -> list[float]:
    """Smooth background luminance per cell, measured on paper cells (not excluded ones). Under
    content it blends smoothly into wider estimates, and far from any paper into the page's
    paper tone, so the correction has no steps."""
    values = list(brightest.getdata())
    excluded = excluded.getdata() if excluded is not None else [0] * len(values)
    weights = [255 if value >= paper - SHADE_RANGE and not out else 0 for value, out in zip(values, excluded)]
    weighted = Image.new("L", brightest.size)
    weighted.putdata([value if weight else 0 for value, weight in zip(values, weights)])
    mask = Image.new("L", brightest.size)
    mask.putdata(weights)
    background = [float(paper)] * len(values)
    for radius_mm in reversed(radii):  # Widest first, each narrower one refines where it has paper.
        blur = ImageFilter.GaussianBlur(radius_mm / cell_mm)
        totals, counts = weighted.filter(blur).getdata(), mask.filter(blur).getdata()
        for index, (total, count) in enumerate(zip(totals, counts)):
            if count:
                share = min(1.0, count / 64)
                background[index] = share * total * 255 / count + (1 - share) * background[index]
    return background


def _fill_holes(mask: Image.Image) -> Image.Image:
    """Set every cell that is enclosed by the mask (not reachable from the border)."""
    width, height = mask.size
    inside = [bool(value) for value in mask.getdata()]
    outside = [False] * len(inside)
    stack = [index for index in range(len(inside))
             if not inside[index] and (index < width or index >= len(inside) - width
                                       or index % width in (0, width - 1))]
    for index in stack:
        outside[index] = True
    while stack:
        index = stack.pop()
        x, y = index % width, index // width
        for neighbour, valid in ((index - 1, x > 0), (index + 1, x < width - 1),
                                 (index - width, y > 0), (index + width, y < height - 1)):
            if valid and not inside[neighbour] and not outside[neighbour]:
                outside[neighbour] = True
                stack.append(neighbour)
    filled = Image.new("L", mask.size)
    filled.putdata([0 if out else 255 for out in outside])
    return filled


def _picture_cells(brightest: Image.Image, paper: int, cell_mm: float) -> Image.Image:
    """Mask of pictures (photos, large fills): areas without paper over several cells, grown into
    neighbouring cells that are not plain paper, so their light parts are included too.
    Thick strokes of print are too narrow to count."""
    values = list(brightest.getdata())
    # Content is judged against the paper's large-scale shading, measured around the cores.
    background = _fill_background(brightest, paper, cell_mm, (FILL_RADIUS_MM,))
    core = Image.new("L", brightest.size)
    core.putdata([255 if value < level - PICTURE_DEPTH else 0 for value, level in zip(values, background)])
    core = core.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))
    if not core.getbbox():
        return core
    background = _fill_background(brightest, paper, cell_mm, (FILL_RADIUS_MM,), core.filter(ImageFilter.MaxFilter(3)))
    tinted = Image.new("L", brightest.size)
    tinted.putdata([255 if value < level - PICTURE_TINT else 0 for value, level in zip(values, background)])
    mask = core
    for _ in range(max(1, round(PICTURE_GROWTH_MM / cell_mm))):
        grown = ImageChops.lighter(core, ImageChops.darker(mask.filter(ImageFilter.MaxFilter(3)), tinted))
        if grown.tobytes() == mask.tobytes():
            break
        mask = grown
    return _fill_holes(mask.filter(ImageFilter.MaxFilter(3)))


def _faint_fills(brightest: Image.Image, paper: int, cell_mm: float, pictures: Image.Image) -> Image.Image:
    """Mask of cells covered by faint fills: highlighter (in grayscale only a little darker than the
    paper) or pale shading. Like shading they darken whole cells, but they end abruptly, while
    shading changes gradually. Show-through of text leaves paper in most cells."""
    values = list(brightest.getdata())
    excluded = list(pictures.getdata())
    background = _fill_background(brightest, paper, cell_mm, (FILL_RADIUS_MM,), pictures)
    candidates = Image.new("L", brightest.size)
    candidates.putdata([255 if value <= level - FILL_DEPTH and not out else 0
                        for value, level, out in zip(values, background, excluded)])
    width, height = brightest.size
    fills = [0] * len(values)
    for members in components(candidates):
        inside = set(members)
        outline = steps = 0
        for index in members:
            x, y = index % width, index // width
            for neighbour, valid in ((index - 1, x > 0), (index + 1, x < width - 1),
                                     (index - width, y > 0), (index + width, y < height - 1)):
                if valid and neighbour not in inside and not excluded[neighbour]:
                    outline += 1
                    steps += values[neighbour] - values[index] >= FILL_STEP
        if outline and steps * 2 >= outline and len(members) * cell_mm * cell_mm >= FILL_MIN_MM2:
            for index in members:
                fills[index] = 255
    mask = Image.new("L", brightest.size)
    mask.putdata(fills)
    return mask


def _paper_color(image: Image.Image, cell: int, brightest: Image.Image, paper: int) -> tuple[int, ...]:
    """Median colour of cells that are entirely paper."""
    sample = image.reduce(cell)
    if sample.size != brightest.size:
        sample = sample.resize(brightest.size, Image.Resampling.BOX)
    luma = sample.convert("L").getdata() if sample.mode != "L" else sample.getdata()
    pixels = [pixel for pixel, value in zip(sample.getdata(), luma) if value >= paper - 8]
    if not pixels:
        pixels = list(sample.getdata())
    if sample.mode == "L":
        return (round(median(pixels)),)
    return tuple(round(median(pixel[channel] for pixel in pixels)) for channel in range(3))


def prepare_page_image(image: Image.Image, resolution: int) -> Image.Image:
    """Return the Page image of a grayscale ("L") or color ("RGB") page."""
    if image.mode not in {"L", "RGB"}:
        raise ValueError(f"Unsupported page image mode: {image.mode}")
    luma = image if image.mode == "L" else image.convert("L")
    brightest, cell = _brightest_cells(luma, resolution)
    # Paper under full light: shading and shadows only darken it.
    ordered = sorted(brightest.getdata())
    paper_luma = ordered[len(ordered) * 9 // 10]
    paper = _paper_color(image, cell, brightest, paper_luma)
    paper_level = sum(paper) / len(paper) if image.mode == "RGB" else paper[0]
    if min(paper) >= WHITE_PAPER and max(paper) - min(paper) <= WHITE_SPREAD:
        target = (255,) * len(paper)
    else:
        target = paper
    # The brightest pixel of a cell lies above the mean paper tone because of grain.
    bias = paper_level / paper_luma if paper_luma else 1.0

    black = _ink_level(luma, paper_luma) * 255 / max(1, paper_luma)
    cell_mm = px_to_mm(cell, resolution)
    pictures = _picture_cells(brightest, paper_luma, cell_mm)
    # Faint fills are content: the paper's shading is estimated around them, not on them.
    fills = _faint_fills(brightest, paper_luma, cell_mm, pictures)
    background = _fill_background(brightest, paper_luma, cell_mm, excluded=ImageChops.lighter(pictures, fills))
    # Fold creases and the shading along the sheet edges are paper, but narrower than the cells the
    # background is measured on: they are measured along their lines.
    expected = Image.new("F", brightest.size)
    # Expected paper luminance: the background follows the mean of the channels, luminance weighs them.
    luma_scale = (0.299 * paper[0] + 0.587 * paper[1] + 0.114 * paper[2]) / paper_level if image.mode == "RGB" else 1.0
    expected.putdata([value * bias * luma_scale for value in background])
    lines, fills = measure_line_shading(luma, resolution, expected, pictures, fills, brightest)
    pictures = pictures.filter(ImageFilter.GaussianBlur(1))
    # Cells at the edge of a fill are only partly covered (their brightest pixel is paper).
    fills = fills.filter(ImageFilter.MaxFilter(3))
    gain_maps = []
    for channel, tone in enumerate(target):
        # Shading is assumed neutral: each channel's paper tone follows the luminance background.
        channel_paper = paper[channel] / paper_level if paper_level else 1.0
        gain = Image.new("F", brightest.size)
        gain.putdata([tone / max(1.0, value * bias * channel_paper) for value in background])
        gain_maps.append(gain)

    result = Image.new(image.mode, image.size)
    width, height = image.size
    margin = max(4, round(mm_to_px(MARGIN_MM, resolution)))
    for top in range(0, height, STRIP_ROWS):
        bottom = min(height, top + STRIP_ROWS)
        # Filters need neighbouring rows: work on an overlapping strip, keep its middle.
        upper, lower = max(0, top - margin), min(height, bottom + margin)
        bands = image.crop((0, upper, width, lower)).split()
        line_gain, line_bands = lines.gain(upper, lower), lines.mask(upper, lower)
        flat = []
        for band, gain in zip(bands, gain_maps):
            scaled = gain.resize((width, lower - upper), Image.Resampling.BILINEAR,
                                 box=(0, upper * gain.height / height, gain.width, lower * gain.height / height))
            if line_gain is not None:
                scaled = ImageMath.lambda_eval(lambda args: args["g"] * args["c"], g=scaled, c=line_gain)
            flat.append(ImageMath.lambda_eval(lambda args: args["v"] * args["g"], v=band, g=scaled)
                        .convert("L"))
        flattened = flat[0] if len(flat) == 1 else Image.merge("RGB", flat)

        def part(mask: Image.Image) -> Image.Image:
            return mask.resize((width, lower - upper), Image.Resampling.BILINEAR,
                               box=(0, upper * mask.height / height, mask.width, lower * mask.height / height))
        prepared = _snap_to_paper(flattened, _sharpen(_normalise(flattened, black, target), resolution),
                                  target, resolution, part(fills), line_bands)
        # Pictures keep their tones: only the even illumination applies to them.
        prepared = Image.composite(flattened, prepared, part(pictures))
        result.paste(prepared.crop((0, top - upper, width, bottom - upper)), (0, top))
    return result


def _deviation(image: Image.Image, target: tuple[int, ...]) -> Image.Image:
    """Largest per-channel distance from the paper tone."""
    deviation = None
    for band, tone in zip(image.split(), target):
        distance = band.point([abs(value - tone) for value in range(256)])
        deviation = distance if deviation is None else ImageChops.lighter(deviation, distance)
    return deviation


def _fade(full: int, none: int) -> list[int]:
    """Paper weight per deviation: 255 up to full, 0 from none, linear in between."""
    return [255 if value <= full else 0 if value >= none else round(255 * (none - value) / (none - full))
            for value in range(256)]


def _sharp_detail(deviation: Image.Image, resolution: int) -> Image.Image:
    """Mask of sharp marks and their surroundings. Show-through is blurred by the paper; pen and
    pencil strokes, rules and print have crisp edges even when they are faint.

    A crisp edge is much steeper when the image is blurred a little than when it is blurred
    three times as much; a blurred edge is about as steep in both. This holds however faint the
    mark is, so a faint pencil stroke counts while deeper, blurred Show-through does not."""
    scale = resolution / 300
    fine, coarse = (_slope(deviation.filter(ImageFilter.GaussianBlur(radius * scale))) for radius in (1, 3))
    fine = fine.filter(ImageFilter.BoxBlur(max(1, round(scale))))  # Steadier against grain.
    needed = ImageChops.lighter(coarse.point(lambda value: min(255, round(SHARP_RATIO * value))),
                                Image.new("L", deviation.size, min(255, round(8 * SHARP_SLOPE / scale))))
    edges = ImageChops.subtract(needed, fine).point(lambda value: 0 if value else 255)
    # Keep edges that continue over neighbouring pixels; single grain pixels do not.
    edges = edges.filter(ImageFilter.BoxBlur(1)).point(lambda value: 255 if value >= 80 else 0)
    reach = max(1, round(mm_to_px(SHARP_REACH_MM, resolution)))
    return edges.filter(ImageFilter.BoxBlur(reach)).point(lambda value: 255 if value else 0)


def _slope(image: Image.Image) -> Image.Image:
    """Steepest Sobel gradient: eight times the slope in levels per pixel (up to 255)."""
    slope = None
    for kernel in ((-1, 0, 1, -2, 0, 2, -1, 0, 1), (-1, -2, -1, 0, 0, 0, 1, 2, 1)):
        for sign in (1, -1):
            gradient = image.filter(ImageFilter.Kernel((3, 3), [sign * value for value in kernel], scale=1))
            slope = gradient if slope is None else ImageChops.lighter(slope, gradient)
    return slope


def _ink_level(luma: Image.Image, paper: int) -> float:
    """Tone of the core of the darkest ink strokes, or 0 when the page has no clear ink."""
    histogram = luma.histogram()
    limit = max(0, paper - INK_CONTRAST)
    ink = sum(histogram[:limit])
    if ink < sum(histogram) * 0.0005:
        return 0.0
    count = 0
    for value, pixels in enumerate(histogram[:limit]):
        count += pixels
        if count >= ink * INK_CORE:
            return float(min(value, MAX_BLACK))
    return 0.0


def _normalise(image: Image.Image, black: float, target: tuple[int, ...]) -> Image.Image:
    """Stretch tones so the ink core becomes black while the paper tone stays where it is.
    Coloured pixels keep their colour; only near-neutral ones (ink, pencil) are stretched."""
    if black < 1:
        return image
    tables = []
    for tone in target:
        span = max(1.0, tone - black)
        tables += [max(0, min(255, round((value - black) * tone / span))) if value < tone else value
                   for value in range(256)]
    stretched = image.point(tables)
    if image.mode != "RGB":
        return stretched
    red, green, blue = image.split()
    spread = ImageChops.subtract(ImageChops.lighter(red, ImageChops.lighter(green, blue)),
                                 ImageChops.darker(red, ImageChops.darker(green, blue)))
    return Image.composite(stretched, image, spread.point(_fade(NEUTRAL_FULL, NEUTRAL_NONE)))


def _sharpen(image: Image.Image, resolution: int) -> Image.Image:
    """Light unsharp masking; grain on paper is replaced afterwards, so it is not amplified."""
    return image.filter(ImageFilter.UnsharpMask(radius=resolution / 300, percent=SHARPEN_PERCENT, threshold=2))


def _snap_to_paper(image: Image.Image, finished: Image.Image, target: tuple[int, ...],
                   resolution: int, fills: Image.Image, line_bands: Image.Image | None) -> Image.Image:
    """Turn paper-like pixels of image into exactly the paper tone and keep finished elsewhere.
    Faint, blurred content (grain, shading residue, Show-through) becomes paper; near sharp marks
    and in faint fills only grain does, so faint marks stay. In crease and edge bands the crisp
    fold line and sheet edge are not marks: there only thin strokes and ink count."""
    deviation = _deviation(image, target)
    faint = deviation.point(_fade(SNAP_FULL, SNAP_NONE))
    grain = deviation.point(_fade(GRAIN_FULL, GRAIN_NONE))
    sharp = _sharp_detail(deviation, resolution)
    if line_bands is not None:
        reach = max(1, round(mm_to_px(SHARP_REACH_MM, resolution)))
        ink = deviation.point(lambda value: 255 if value >= SHADE_RANGE else 0).filter(ImageFilter.BoxBlur(reach))
        marks = ImageChops.lighter(thin_marks(ImageChops.invert(deviation), resolution, BAND_THIN_DEPTH),
                                   ink.point(lambda value: 255 if value else 0))
        sharp = Image.composite(marks, sharp, line_bands)
    mask = Image.composite(grain, faint, sharp)
    filled = deviation.filter(ImageFilter.BoxBlur(1)).point(_fade(FILL_FULL, FILL_NONE))
    mask = Image.composite(filled, mask, fills)
    paper = Image.new(image.mode, image.size, target if image.mode == "RGB" else target[0])
    return Image.composite(paper, finished, mask)
