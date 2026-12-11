"""Page image preparation: Paper smoothing, Show-through removal, contrast and light sharpening.

The Page image keeps every visible mark of the sheet. Only paper-like areas change: uneven shading
and grain become one even paper tone (white for white paper), and faint, blurred Show-through
from the reverse side disappears. Ink is normalised to a solid dark tone and lightly sharpened.
Color and grayscale pages are never binarised.
"""
from __future__ import annotations

from statistics import median

from PIL import Image, ImageChops, ImageFilter, ImageMath

CELL_MM = 1.35          # Background is estimated from the brightest pixel per cell of about this size.
SMOOTH_RADIUS_MM = 4    # Paper shading is smoothed over about this distance;
FILL_RADIUS_MM = 15     # under ink and pictures it is filled in from paper this far away.
SHADE_RANGE = 60        # Cells this much darker than the page's paper tone are not paper.
WHITE_PAPER = 200       # Light paper (every channel at least this)
WHITE_SPREAD = 16       # with a channel spread up to this becomes white; other paper keeps its tone.
SNAP_FULL = 22          # Pixels this close to the paper tone become paper,
SNAP_NONE = 36          # pixels this far away are kept; in between they fade.
GRAIN_FULL = 12         # Near sharp marks only grain this close to the paper tone becomes paper.
GRAIN_NONE = 20
SHARP_EDGE = 16         # Edge strength (Laplacian of the lightly blurred deviation) of a sharp mark,
SHARP_REACH_MM = 0.3    # which protects faint content up to this distance.
INK_CONTRAST = 90       # Ink is at least this much darker than paper;
INK_CORE = 0.2          # the darkest fifth of it becomes black,
MAX_BLACK = 110         # but no tone lighter than this (pencil-only pages stay pencil gray).
NEUTRAL_FULL = 24        # Pixels with a channel spread up to this are stretched fully,
NEUTRAL_NONE = 48        # from this on not at all.
SHARPEN_PERCENT = 60
PICTURE_DEPTH = 40      # Cells whose brightest pixel is this far below the paper hold no paper;
PICTURE_TINT = 5        # pictures of such cells grow into neighbours this far below the paper
PICTURE_GROWTH_MM = 40  # by up to this distance.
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
    while cell * 25.4 / resolution < CELL_MM:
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
    cell_mm = cell * 25.4 / resolution
    pictures = _picture_cells(brightest, paper_luma, cell_mm)
    background = _fill_background(brightest, paper_luma, cell_mm, excluded=pictures)
    pictures = pictures.filter(ImageFilter.GaussianBlur(1))
    gain_maps = []
    for channel, tone in enumerate(target):
        # Shading is assumed neutral: each channel's paper tone follows the luminance background.
        channel_paper = paper[channel] / paper_level if paper_level else 1.0
        gain = Image.new("F", brightest.size)
        gain.putdata([tone / max(1.0, value * bias * channel_paper) for value in background])
        gain_maps.append(gain)

    result = Image.new(image.mode, image.size)
    width, height = image.size
    margin = max(4, round(MARGIN_MM * resolution / 25.4))
    for top in range(0, height, STRIP_ROWS):
        bottom = min(height, top + STRIP_ROWS)
        # Filters need neighbouring rows: work on an overlapping strip, keep its middle.
        upper, lower = max(0, top - margin), min(height, bottom + margin)
        bands = image.crop((0, upper, width, lower)).split()
        flat = []
        for band, gain in zip(bands, gain_maps):
            scaled = gain.resize((width, lower - upper), Image.Resampling.BILINEAR,
                                 box=(0, upper * gain.height / height, gain.width, lower * gain.height / height))
            flat.append(ImageMath.lambda_eval(lambda args: args["v"] * args["g"], v=band, g=scaled)
                        .convert("L"))
        flattened = flat[0] if len(flat) == 1 else Image.merge("RGB", flat)
        prepared = _snap_to_paper(flattened, _sharpen(_normalise(flattened, black, target), resolution),
                                  target, resolution)
        # Pictures keep their tones: only the even illumination applies to them.
        picture = pictures.resize((width, lower - upper), Image.Resampling.BILINEAR,
                                  box=(0, upper * pictures.height / height, pictures.width,
                                       lower * pictures.height / height))
        prepared = Image.composite(flattened, prepared, picture)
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
    pencil strokes, rules and print have crisp edges even when they are faint."""
    scale = resolution / 300
    edges = deviation.filter(ImageFilter.GaussianBlur(scale)).filter(ImageFilter.FIND_EDGES)
    edges = edges.point(lambda value: 255 if value >= SHARP_EDGE else 0)
    # Keep edges that continue over neighbouring pixels; single grain pixels do not.
    edges = edges.filter(ImageFilter.BoxBlur(1)).point(lambda value: 255 if value >= 80 else 0)
    reach = max(1, round(SHARP_REACH_MM * resolution / 25.4))
    return edges.filter(ImageFilter.BoxBlur(reach)).point(lambda value: 255 if value else 0)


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
                   resolution: int) -> Image.Image:
    """Turn paper-like pixels of image into exactly the paper tone and keep finished elsewhere.
    Faint, blurred content (grain, shading residue, Show-through) becomes paper; near sharp marks
    only grain does, so faint marks stay."""
    deviation = _deviation(image, target)
    faint = deviation.point(_fade(SNAP_FULL, SNAP_NONE))
    grain = deviation.point(_fade(GRAIN_FULL, GRAIN_NONE))
    mask = Image.composite(grain, faint, _sharp_detail(deviation, resolution))
    paper = Image.new(image.mode, image.size, target if image.mode == "RGB" else target[0])
    return Image.composite(paper, finished, mask)
