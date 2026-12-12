"""Test seam for the page processing worker: synthetic raw pages in, PDF facts out.

Tests build raw pages (as scanimage would write them), run the worker through its no-upload
path with given scan settings, and assert only on the produced PDF. See test_pipeline.py.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageStat

REQUIRED_TOOLS = ("tesseract", "ocrmypdf", "pdfinfo", "pdftotext", "pdftoppm")
MM_PER_INCH = 25.4
RENDER_DPI = 100  # Resolution for rendered-page measurements; boxes are given in mm.


def worker_path() -> Path:
    """The worker script: SCANSNAP_WORKER, else this checkout, else the image's copy."""
    if os.environ.get("SCANSNAP_WORKER"):
        return Path(os.environ["SCANSNAP_WORKER"])
    checkout = Path(__file__).resolve().parents[1] / "scansnap" / "process.py"
    return checkout if checkout.exists() else Path("/opt/scansnap/process.py")


def missing_requirements(tools=REQUIRED_TOOLS) -> list[str]:
    missing = [tool for tool in tools if shutil.which(tool) is None]
    for module in ("img2pdf", "requests", "pikepdf"):
        try:
            __import__(module)
        except ImportError:
            missing.append(module)
    return missing


def skip_or_fail(missing: list[str]):
    """Skip locally; fail where SCANSNAP_PIPELINE_REQUIRED=1 (the Docker smoke test)."""
    message = "Missing pipeline test requirements: " + ", ".join(missing)
    if os.environ.get("SCANSNAP_PIPELINE_REQUIRED") == "1":
        raise AssertionError(message)
    raise unittest.SkipTest(message)


# Synthetic raw pages ---------------------------------------------------------------------

@dataclass
class RawPage:
    """A raw page as captured by the scanner. PNM carries no resolution; dpi is the scan's."""
    image: Image.Image
    dpi: int = 300


def blank_sheet(size_mm=(210, 297), dpi=300, paper=(255, 255, 255), mode="RGB") -> Image.Image:
    size = tuple(round(mm * dpi / MM_PER_INCH) for mm in size_mm)
    color = paper if mode == "RGB" else round(sum(paper) / 3)
    return Image.new(mode, size, color)


def font(size_px: int):
    return ImageFont.load_default(size=size_px)


SAMPLE_WORDS = ("INVOICE ACCOUNT PAYMENT AMOUNT CUSTOMER NUMBER ORDER DATE TOTAL ADDRESS "
                "BANK TRANSFER CONTRACT LETTER OFFICE REFERENCE").split()


def body_lines(count=20, words_per_line=6, first=0) -> list[str]:
    """Deterministic document-like text lines made of distinct dictionary words."""
    return [" ".join(SAMPLE_WORDS[(first + row * words_per_line + column) % len(SAMPLE_WORDS)]
                     for column in range(words_per_line)) + f" {first + row + 1:02d}"
            for row in range(count)]


def text_page(lines, size_mm=(210, 297), dpi=300, paper=(255, 255, 255), ink=(0, 0, 0),
              text_mm=4.5, mode="RGB") -> RawPage:
    """Black (or given ink) text lines on paper, starting 25 mm from the top-left corner."""
    image = blank_sheet(size_mm, dpi, paper, mode)
    draw = ImageDraw.Draw(image)
    px = dpi / MM_PER_INCH
    fill = ink if mode == "RGB" else round(sum(ink) / 3)
    for row, line in enumerate(lines):
        draw.text((25 * px, (25 + row * text_mm * 2) * px), line, font=font(round(text_mm * px)), fill=fill)
    return RawPage(image, dpi)


def text_at(raw: RawPage, position_mm, text: str, text_mm=3.0, ink=(0, 0, 0)) -> RawPage:
    """One line of text with its top-left corner at position_mm (x, y), e.g. a page number."""
    image = raw.image.copy()
    px = raw.dpi / MM_PER_INCH
    fill = ink if image.mode == "RGB" else round(sum(ink) / 3)
    ImageDraw.Draw(image).text(tuple(value * px for value in position_mm), text, font=font(round(text_mm * px)),
                               fill=fill)
    return RawPage(image, raw.dpi)


def text_line_boxes_mm(lines, dpi=300, text_mm=4.5) -> list[tuple[float, float, float, float]]:
    """Where text_page draws each line: (left, top, right, bottom) in mm of its inked glyphs."""
    px = dpi / MM_PER_INCH
    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    return [tuple(value / px for value in draw.textbbox((25 * px, (25 + row * text_mm * 2) * px), line,
                                                         font=font(round(text_mm * px))))
            for row, line in enumerate(lines)]


def mm_box(box_mm, dpi) -> tuple[int, int, int, int]:
    return tuple(round(value * dpi / MM_PER_INCH) for value in box_mm)


def add_mark(raw: RawPage, box_mm, color=(0, 0, 0)) -> RawPage:
    """A filled rectangle (left, top, right, bottom in mm), e.g. a stamp, pencil stroke or rule."""
    image = raw.image.copy()
    fill = color if image.mode == "RGB" else round(sum(color) / 3)
    ImageDraw.Draw(image).rectangle(mm_box(box_mm, raw.dpi), fill=fill)
    return RawPage(image, raw.dpi)


def highlight(raw: RawPage, box_mm, color=(255, 250, 150)) -> RawPage:
    """Highlighter over a rectangle: multiplies the page, so text under it stays."""
    layer = Image.new(raw.image.mode, raw.image.size, "white")
    fill = color if raw.image.mode == "RGB" else round(sum(color) / 3)
    ImageDraw.Draw(layer).rectangle(mm_box(box_mm, raw.dpi), fill=fill)
    return RawPage(ImageChops.multiply(raw.image, layer), raw.dpi)


def skewed(raw: RawPage, degrees: float, paper=None) -> RawPage:
    """The page content rotated counterclockwise by degrees, as when a sheet is fed askew."""
    if paper is None:
        paper = raw.image.getpixel((0, 0))
    rotated = raw.image.rotate(degrees, resample=Image.Resampling.BICUBIC, fillcolor=paper)
    return RawPage(rotated, raw.dpi)


def textured(raw: RawPage, amplitude=12) -> RawPage:
    """Gaussian grain with the given standard deviation, like paper texture and sensor noise.
    The grain is random per call; assert on statistics, not on exact pixels."""
    noise = Image.effect_noise(raw.image.size, amplitude)
    if raw.image.mode == "RGB":
        noise = Image.merge("RGB", (noise, noise, noise))
    return RawPage(ImageChops.subtract(raw.image, noise, 1.0, 128), raw.dpi)


def shaded(raw: RawPage, darkest=110) -> RawPage:
    """Uneven background: a shadow that darkens paper and ink towards the bottom-right corner
    (darkest is the factor there, 255 = no shadow), as from a fold or a curled sheet."""
    width, height = raw.image.size
    shadow = Image.linear_gradient("L").rotate(45, expand=True).resize((width, height))
    shadow = shadow.point(lambda value: 255 - (255 - darkest) * value // 255)
    if raw.image.mode == "RGB":
        shadow = Image.merge("RGB", (shadow, shadow, shadow))
    return RawPage(ImageChops.multiply(raw.image, shadow), raw.dpi)


def _varying(t: float, low: float, high: float, seed: float) -> float:
    """A value between low and high that changes irregularly but smoothly with t (0..1 along a line)."""
    import math
    wave = (0.6 * math.sin(2 * math.pi * (1.7 * t + 0.37 * seed)) + 0.4 * math.sin(2 * math.pi * (4.3 * t + 0.61 * seed)))
    return low + (high - low) * (0.5 + 0.5 * wave)


def _darken(raw: RawPage, shade: Image.Image, box) -> RawPage:
    """Multiply the page in box (left, top) by the shading layer (levels of darkening on white)."""
    image = raw.image.copy()
    factor = ImageChops.invert(shade)
    if image.mode == "RGB":
        factor = Image.merge("RGB", (factor,) * 3)
    area = (box[0], box[1], box[0] + shade.width, box[1] + shade.height)
    image.paste(ImageChops.multiply(image.crop(area), factor), area)
    return RawPage(image, raw.dpi)


def crease(raw: RawPage, y_mm: float, depth=32, ramp_mm=(2.0, 10.0), ramp_above=True, slant_mm=1.5,
           seed=0) -> RawPage:
    """A horizontal fold crease across the full sheet width, as the iX500 scans it (measured on real
    letters): an asymmetric shadow that darkens gradually over a ramp of ramp_mm (2-10 mm) by up to
    depth levels, then steps crisply back to paper (or near it) at the fold line. On the other side a
    second, shallower shadow of 0-15 levels follows for several mm. Depth, ramp width and shape vary
    along the line. The fold line is straight but slants by slant_mm over the width (the sheet was
    fed slightly askew to the fold), with waves of at most 0.05 mm."""
    import math
    width, height = raw.image.size
    px = raw.dpi / MM_PER_INCH
    reach = math.ceil((ramp_mm[1] + slant_mm + 14) * px)
    top, bottom = max(0, round(y_mm * px) - reach), min(height, round(y_mm * px) + reach)
    columns = math.ceil(width / px)  # One profile per mm, interpolated in between.
    shade = Image.new("L", (columns, bottom - top))
    for column in range(columns):
        t = column / max(1, columns - 1)
        center = (y_mm + slant_mm * (t - 0.5) + 0.05 * math.sin(2 * math.pi * 3.3 * t + seed)) * px - top
        darkest = depth * _varying(t, 0.4, 1.0, seed)
        ramp = _varying(t, *ramp_mm, seed + 1)
        shape = _varying(t, 0.4, 1.6, seed + 2)          # Below 1 the shadow deepens early (a plateau).
        rest = _varying(t, 0.0, 7.0, seed + 3)           # Left over just past the step,
        second = _varying(t, 0.0, 15.0, seed + 4)        # then a second, shallower shadow
        start, length = _varying(t, 1.0, 4.0, seed + 5), _varying(t, 3.0, 8.0, seed + 6)  # this far on.
        for row in range(bottom - top):
            before = (center - row) / px if ramp_above else (row - center) / px  # mm on the ramp side
            if before >= 0:
                level = darkest * max(0.0, 1 - before / ramp) ** shape
            else:
                after = -before
                level = rest * math.exp(-after / 0.4)
                if start <= after <= start + length:
                    level += second * (0.5 - 0.5 * math.cos(2 * math.pi * (after - start) / length))
            shade.putpixel((column, row), round(level))
    shade = shade.resize((width, bottom - top), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(0.6))
    return _darken(raw, shade, (0, top))


def sheet_edges(raw: RawPage, seed=0) -> RawPage:
    """Shading along the sheet edges as the iX500 delivers them after its crop (measured on real
    sheets): along the bottom edge a curl shadow band up to about 8 mm wide, 8-25 levels deep,
    in places with a darker 1 mm line at the edge; along the left edge a dark line 0.5-1.5 mm wide,
    40-60 levels deep, over a long stretch."""
    import math
    width, height = raw.image.size
    px = raw.dpi / MM_PER_INCH
    reach = math.ceil(12 * px)
    columns = math.ceil(width / px)
    bottom = Image.new("L", (columns, reach))
    for column in range(columns):
        t = column / max(1, columns - 1)
        band, level = _varying(t, 1.0, 8.0, seed), _varying(t, 8.0, 25.0, seed + 1)
        line = _varying(t, -40.0, 45.0, seed + 2)        # A darker line at the edge where positive.
        for row in range(reach):
            inward = (reach - 1 - row) / px
            shade = level if inward < band / 2 else level / 2 if inward < band else \
                level / 5 * math.exp(-(inward - band))
            if line > 0 and inward < 1:
                shade = max(shade, line)
            bottom.putpixel((column, row), round(shade))
    raw = _darken(raw, bottom.resize((width, reach), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(0.6)),
                  (0, height - reach))
    rows = math.ceil(height / px)
    left = Image.new("L", (reach, rows))
    for row in range(rows):
        t = row / max(1, rows - 1)
        if not 0.15 <= t <= 0.85:
            continue
        line, level = _varying(t, 0.5, 1.5, seed + 3), _varying(t, 42.0, 61.0, seed + 4)
        for column in range(reach):
            inward = column / px
            left.putpixel((column, row), round(level if inward < line else 8 * math.exp(-(inward - line) / 0.5)))
    return _darken(raw, left.resize((reach, height), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(0.6)),
                   (0, 0))


FOLDS_MM = (99, 198)  # Creases of an A4 letter folded in thirds for a DL envelope


def folded_in_thirds(raw: RawPage, depths=(25, 32)) -> RawPage:
    """Both creases of a letter mailed folded in thirds (one folded each way, so their shadows face
    opposite directions), with the sheet edge shading of a real scan."""
    for seed, (y_mm, depth) in enumerate(zip(FOLDS_MM, depths)):
        raw = crease(raw, y_mm, depth=depth, ramp_above=bool(seed % 2 == 0), seed=seed)
    return sheet_edges(raw)


def show_through(raw: RawPage, reverse_lines, depth=24, blur_mm=0.3, text_mm=4.5) -> RawPage:
    """Mirrored, blurred text from the reverse side, darkening the page by up to depth levels."""
    reverse = text_page(reverse_lines, size_mm=tuple(round(v * MM_PER_INCH / raw.dpi, 3) for v in raw.image.size),
                        dpi=raw.dpi, text_mm=text_mm, mode="L").image
    reverse = ImageChops.invert(reverse).transpose(Image.Transpose.FLIP_LEFT_RIGHT).resize(raw.image.size)
    reverse = reverse.filter(ImageFilter.GaussianBlur(blur_mm * raw.dpi / MM_PER_INCH))
    reverse = reverse.point(lambda value: round(value * depth / 255))
    if raw.image.mode == "RGB":
        reverse = Image.merge("RGB", (reverse, reverse, reverse))
    return RawPage(ImageChops.subtract(raw.image, reverse), raw.dpi)


def photo(raw: RawPage, box_mm, color=True) -> RawPage:
    """A smooth photo-like patch with gradients (colour or neutral) that must not be posterised."""
    image = raw.image.copy()
    left, top, right, bottom = mm_box(box_mm, raw.dpi)
    width, height = right - left, bottom - top
    across = Image.linear_gradient("L").rotate(90).resize((width, height))
    down = Image.linear_gradient("L").resize((width, height))
    if image.mode == "RGB":
        patch = Image.merge("RGB", (across, down, ImageChops.invert(across))) if color else across.convert("RGB")
    else:
        patch = across
    image.paste(patch, (left, top))
    return RawPage(image, raw.dpi)


def punch_holes(raw: RawPage, centers_mm, diameter_mm=6.0) -> RawPage:
    """Holes through the sheet (transparent in the returned RGBA page), as from a hole punch.
    as_delivered shows the scanner background through them."""
    image = raw.image.convert("RGBA")
    alpha = image.getchannel("A")
    draw = ImageDraw.Draw(alpha)
    radius = diameter_mm / 2
    for x, y in centers_mm:
        draw.ellipse(mm_box((x - radius, y - radius, x + radius, y + radius), raw.dpi), fill=0)
    image.putalpha(alpha)
    return RawPage(image, raw.dpi)


def as_delivered(raw: RawPage, background=(255, 255, 255)) -> RawPage:
    """The sheet as the fujitsu backend delivers it: cropped to the sheet and straightened
    (--swcrop --swdeskew), with the iX500's white background showing only through holes."""
    sheet = raw.image.convert("RGBA")
    frame = Image.new("RGB", sheet.size, background)
    frame.paste(sheet.convert("RGB"), (0, 0), sheet.getchannel("A"))
    return RawPage(frame, raw.dpi)


def as_captured(raw: RawPage, scan_mode: str) -> RawPage:
    """The raw page as the scanner delivers it for a Scan mode: RGB for Color and Auto,
    grayscale for Gray and Lineart (the worker binarises Lineart pages)."""
    if scan_mode in {"Color", "Auto"}:
        return RawPage(raw.image.convert("RGB"), raw.dpi)
    return RawPage(raw.image.convert("L"), raw.dpi)


# Inspecting the PDF ----------------------------------------------------------------------

ENCODINGS = {"/DCTDecode": "jpeg", "/JBIG2Decode": "jbig2", "/CCITTFaxDecode": "ccitt",
             "/JPXDecode": "jpx", "/FlateDecode": "flate", "/LZWDecode": "lzw", "/RunLengthDecode": "runlength"}
# Standard JPEG luminance table (Annex K); its sum gives the libjpeg quality scale.
STANDARD_LUMINANCE_SUM = sum([
    16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55, 14, 13, 16, 24, 40, 57, 69, 56,
    14, 17, 22, 29, 51, 87, 80, 62, 18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113, 92,
    49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99])


@dataclass
class PageImage:
    """One image XObject drawn on a page, described as stored in the PDF."""
    encoding: str            # Last filter: jpeg, jbig2, ccitt, flate, jpx, ...
    page_mode: str           # color, gray or bw (bilevel), from colour space and bit depth
    width: int
    height: int
    bytes: int               # Stored stream length
    jpeg_quality: int | None = None    # Estimated libjpeg quality for JPEG images
    jbig2_lossless: bool | None = None  # JBIG2 only: generic coding (no symbol dictionary)

    @property
    def lossless(self) -> bool:
        return self.encoding not in {"jpeg", "jpx"} and self.jbig2_lossless is not False


def _components(space) -> int:
    import pikepdf
    if isinstance(space, pikepdf.Array):
        kind = str(space[0])
        if kind == "/ICCBased":
            return int(space[1].get("/N"))
        if kind in {"/Indexed", "/I"}:
            return _components(space[1])
        if kind == "/DeviceN":
            return len(space[1])
        return _components(space[2]) if kind == "/Separation" else 3
    return {"/DeviceGray": 1, "/G": 1, "/CalGray": 1, "/DeviceCMYK": 4}.get(str(space), 3)


def _page_mode(image) -> str:
    import pikepdf
    if image.get("/ImageMask", False) or int(image.get("/BitsPerComponent", 1)) == 1:
        return "bw"
    space = image.get("/ColorSpace")
    if isinstance(space, pikepdf.Array) and str(space[0]) in {"/Indexed", "/I"}:
        base = _components(space[1])
        lookup = space[3]
        table = bytes(lookup.read_bytes() if isinstance(lookup, pikepdf.Stream) else lookup)
        entries = [tuple(table[i:i + base]) for i in range(0, len(table) - base + 1, base)]
        if base == 3 and any(max(entry) - min(entry) > 2 for entry in entries):
            return "color"
        levels = {entry[0] for entry in entries}
        return "bw" if levels <= {0, 255} else "gray"
    return "gray" if _components(space) == 1 else "color"


def _jpeg_quality(image, filters) -> int | None:
    import io
    import zlib
    data = image.read_raw_bytes()
    for name in reversed(filters[:-1]):  # Undo Flate wrapping around the JPEG stream.
        if str(name) != "/FlateDecode":
            return None
        data = zlib.decompress(data)
    with Image.open(io.BytesIO(data)) as jpeg:
        table = jpeg.quantization.get(0) if hasattr(jpeg, "quantization") else None
    if not table:
        return None
    scale = sum(table) * 100 / STANDARD_LUMINANCE_SUM
    return round((200 - scale) / 2 if scale <= 100 else 5000 / scale)


def _describe(image) -> PageImage:
    import pikepdf
    filters = image.get("/Filter")
    filters = list(filters) if isinstance(filters, pikepdf.Array) else [filters] if filters else []
    encoding = ENCODINGS.get(str(filters[-1]), str(filters[-1])) if filters else "raw"
    jbig2_lossless = None
    if encoding == "jbig2":
        # ocrmypdf writes lossy JBIG2 in symbol mode with a shared /JBIG2Globals dictionary.
        parms = image.get("/DecodeParms")
        parms = list(parms) if isinstance(parms, pikepdf.Array) else [parms]
        jbig2_lossless = not any(p is not None and "/JBIG2Globals" in p for p in parms)
    return PageImage(encoding, _page_mode(image), int(image.Width), int(image.Height),
                     len(image.read_raw_bytes()), _jpeg_quality(image, filters) if encoding == "jpeg" else None,
                     jbig2_lossless)


# Running the worker ----------------------------------------------------------------------

@dataclass(eq=False)
class PdfPage:
    pdf: Path
    number: int
    _renders: dict = field(default_factory=dict, repr=False)

    @property
    def size_mm(self) -> tuple[float, float]:
        """Visible page size in mm (CropBox, else MediaBox), rotation applied."""
        import pikepdf
        with pikepdf.open(self.pdf) as document:
            page = document.pages[self.number - 1]
            box = [float(value) for value in page.obj.get("/CropBox", page.mediabox)]
            rotate = int(page.obj.get("/Rotate", 0))
        width, height = ((box[2] - box[0]) * MM_PER_INCH / 72, (box[3] - box[1]) * MM_PER_INCH / 72)
        return (height, width) if rotate % 180 else (width, height)

    @property
    def images(self) -> list[PageImage]:
        import pikepdf
        with pikepdf.open(self.pdf) as document:
            return [_describe(image) for image in document.pages[self.number - 1].images.values()]

    @property
    def image_bytes(self) -> int:
        """Stored bytes of all images on the page (excludes fonts, text layer and PDF/A overhead)."""
        return sum(image.bytes for image in self.images)

    @property
    def page_image(self) -> PageImage:
        """The largest image on the page: the Page image."""
        return max(self.images, key=lambda image: image.width * image.height)

    def render(self, dpi=RENDER_DPI) -> Image.Image:
        """The page as a reader sees it, rendered by Poppler as RGB."""
        if dpi not in self._renders:
            with tempfile.TemporaryDirectory(prefix="scansnap-pi-test.") as directory:
                target = Path(directory) / "page"
                subprocess.run(["pdftoppm", "-r", str(dpi), "-f", str(self.number), "-l", str(self.number),
                                "-singlefile", "-png", str(self.pdf), str(target)], check=True)
                with Image.open(target.with_suffix(".png")) as rendered:
                    self._renders[dpi] = rendered.convert("RGB")
        return self._renders[dpi]

    def region(self, box_mm=None, dpi=RENDER_DPI) -> Image.Image:
        image = self.render(dpi)
        return image if box_mm is None else image.crop(mm_box(box_mm, dpi))

    def paper_stats(self, box_mm=None) -> tuple[tuple[float, float, float], float]:
        """Mean RGB and luminance standard deviation of paper: pixels at least 3 px away from ink,
        where ink is anything 24 levels darker than the median tone of the region."""
        image = self.region(box_mm)
        luma = image.convert("L")
        ink_level = ImageStat.Stat(luma).median[0] - 24
        mask = luma.filter(ImageFilter.MinFilter(7)).point(lambda value: 255 if value > ink_level else 0)
        if not mask.getbbox():
            raise AssertionError(f"No paper found on page {self.number} in {box_mm}")
        mean = tuple(ImageStat.Stat(image, mask).mean)
        return mean, ImageStat.Stat(luma, mask).stddev[0]

    def mark_fraction(self, box_mm, color=None, darker_than=200, tolerance=40) -> float:
        """Share of pixels in the box close to color, or (without color) darker than darker_than."""
        image = self.region(box_mm)
        if color is not None:
            channels = [band.point(lambda value, target=target: 255 if abs(value - target) <= tolerance else 0)
                        for band, target in zip(image.split(), color)]
            mask = ImageChops.darker(ImageChops.darker(channels[0], channels[1]), channels[2])
        else:
            mask = image.convert("L").point(lambda value: 255 if value < darker_than else 0)
        return mask.histogram()[255] / (image.width * image.height)

    def measure_skew(self, limit=10.0) -> float:
        """Angle in degrees (counterclockwise) of text lines, by projection profile."""
        ink = self.render().convert("L").point(lambda value: 255 if value < 128 else 0)

        def sharpness(angle):
            rows = ink.rotate(-angle, resample=Image.Resampling.BILINEAR).resize((1, ink.height), Image.Resampling.BOX)
            return sum(value * value for value in rows.getdata())

        best = max((step / 2 for step in range(round(-limit * 2), round(limit * 2) + 1)), key=sharpness)
        return max((best + step / 20 for step in range(-10, 11)), key=sharpness)

    @property
    def text(self) -> str:
        return subprocess.run(["pdftotext", "-f", str(self.number), "-l", str(self.number), "-layout",
                               str(self.pdf), "-"], capture_output=True, text=True, check=True).stdout


    def word_boxes(self) -> list[tuple[str, tuple[float, float, float, float]]]:
        """Words of the text layer with their boxes (left, top, right, bottom) in mm."""
        html = subprocess.run(["pdftotext", "-f", str(self.number), "-l", str(self.number), "-bbox",
                               str(self.pdf), "-"], capture_output=True, text=True, check=True).stdout
        return [(word, tuple(float(value) * MM_PER_INCH / 72 for value in box))
                for *box, word in re.findall(r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" '
                                             r'yMax="([\d.]+)">([^<]*)</word>', html)]

    def word_recall(self, words) -> float:
        """Share of the given words found as whole words in the page's text layer."""
        found = set(re.findall(r"\w+", self.text.upper()))
        words = [word.upper() for word in words]
        return sum(word in found for word in words) / len(words) if words else 1.0


@dataclass
class WorkerResult:
    pdf: Path
    log: str                 # Worker stdout and stderr
    pages: list[PdfPage] = field(default_factory=list)
    seconds: float = 0.0     # Wall-clock processing time

    @property
    def bytes_per_page(self) -> float:
        """Whole file size divided by page count."""
        return self.pdf.stat().st_size / max(1, len(self.pages))


def run_worker(raw_pages: list[RawPage], directory: Path, **settings: str) -> WorkerResult:
    """Write raw pages as p0001.pnm... and run the worker's no-upload path on them."""
    scan_dir = directory / "scan"
    scan_dir.mkdir(parents=True)
    for index, page in enumerate(raw_pages, start=1):
        page.image.save(scan_dir / f"p{index:04d}.pnm", "PPM")
    resolutions = {page.dpi for page in raw_pages}
    # Only the given settings count: drop scan, OCR, LLM and upload settings from the environment.
    inherited = {key: value for key, value in os.environ.items()
                 if not key.startswith(("SCAN_", "BLANK_", "OCR_", "LLM_", "NEXTCLOUD_"))}
    env = {**inherited, "SCAN_RESOLUTION": str(max(resolutions, default=300)), **settings}
    output = directory / "result.pdf"
    started = time.monotonic()
    process = subprocess.run([sys.executable, str(worker_path()), str(scan_dir), "--no-upload",
                              "--output", str(output)], env=env, capture_output=True, text=True)
    if process.returncode:
        raise AssertionError(f"Worker failed ({process.returncode}):\n{process.stdout}{process.stderr}")
    count = int(next(line.split()[1] for line in subprocess.run(
        ["pdfinfo", str(output)], capture_output=True, text=True, check=True).stdout.splitlines()
        if line.startswith("Pages:")))
    return WorkerResult(output, process.stdout + process.stderr,
                        [PdfPage(output, number) for number in range(1, count + 1)], time.monotonic() - started)


class PipelineTestCase(unittest.TestCase):
    """Base class for worker tests: skips without OCR tools and offers PDF assertions."""

    @classmethod
    def setUpClass(cls):
        missing = missing_requirements()
        if missing:
            skip_or_fail(missing)

    def requireTools(self, *tools: str):
        """For tests that need more than the base tools, e.g. self.requireTools("jbig2")."""
        missing = missing_requirements(tools)
        if missing:
            skip_or_fail(missing)

    def run_worker(self, raw_pages: list[RawPage], **settings: str) -> WorkerResult:
        directory = Path(tempfile.mkdtemp(prefix="scansnap-pi-test."))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        return run_worker(raw_pages, directory, **settings)

    def assertPageCount(self, result: WorkerResult, expected: int):
        self.assertEqual(len(result.pages), expected, f"Page count of {result.pdf.name}")

    def assertPageSizeMm(self, page: PdfPage, expected_mm, tolerance_mm=1.0):
        width, height = page.size_mm
        self.assertTrue(abs(width - expected_mm[0]) <= tolerance_mm and abs(height - expected_mm[1]) <= tolerance_mm,
                        f"Page {page.number} is {width:.1f} x {height:.1f} mm, expected "
                        f"{expected_mm[0]} x {expected_mm[1]} mm (±{tolerance_mm})")

    def assertPageImage(self, page: PdfPage, encoding=None, page_mode=None, jpeg_quality=None,
                        lossless=None, jbig2_lossless=None):
        """Check the Page image. jpeg_quality is an inclusive (low, high) range."""
        image = page.page_image
        where = f"Page {page.number} image {image}"
        if encoding is not None:
            self.assertEqual(image.encoding, encoding, where)
        if page_mode is not None:
            self.assertEqual(image.page_mode, page_mode, where)
        if jpeg_quality is not None:
            self.assertIsNotNone(image.jpeg_quality, where)
            self.assertTrue(jpeg_quality[0] <= image.jpeg_quality <= jpeg_quality[1], where)
        if lossless is not None:
            self.assertEqual(image.lossless, lossless, where)
        if jbig2_lossless is not None:
            self.assertEqual(image.jbig2_lossless, jbig2_lossless, where)

    def assertBackgroundUniform(self, page: PdfPage, max_stddev: float, box_mm=None):
        """Paper (away from ink) varies by at most max_stddev luminance levels."""
        mean, stddev = page.paper_stats(box_mm)
        self.assertLessEqual(stddev, max_stddev, f"Paper on page {page.number} in {box_mm}: mean "
                             f"{tuple(round(v) for v in mean)}, stddev {stddev:.2f}")

    def assertPaperColor(self, page: PdfPage, rgb, tolerance=6, box_mm=None):
        mean, _ = page.paper_stats(box_mm)
        self.assertTrue(all(abs(a - b) <= tolerance for a, b in zip(mean, rgb)),
                        f"Paper on page {page.number} is {tuple(round(v) for v in mean)}, expected {rgb}")

    def assertSkewBelow(self, page: PdfPage, max_degrees: float):
        angle = page.measure_skew()
        self.assertLessEqual(abs(angle), max_degrees, f"Page {page.number} text skew is {angle:.2f}°")

    def assertMarkPresent(self, page: PdfPage, box_mm, color=None, darker_than=200, tolerance=40,
                          min_fraction=0.02):
        """At least min_fraction of the box is the mark's colour (or darker than darker_than)."""
        fraction = page.mark_fraction(box_mm, color, darker_than, tolerance)
        self.assertGreaterEqual(fraction, min_fraction, f"Mark {color or f'< {darker_than}'} covers "
                                f"{fraction:.4f} of {box_mm} mm on page {page.number}")

    def assertMarkAbsent(self, page: PdfPage, box_mm, color=None, darker_than=200, tolerance=40,
                         max_fraction=0.001):
        fraction = page.mark_fraction(box_mm, color, darker_than, tolerance)
        self.assertLessEqual(fraction, max_fraction, f"Mark {color or f'< {darker_than}'} covers "
                             f"{fraction:.4f} of {box_mm} mm on page {page.number}")

    def assertBytesPerPage(self, result: WorkerResult, at_most: float):
        self.assertLessEqual(result.bytes_per_page, at_most,
                             f"{result.pdf.name}: {result.bytes_per_page:.0f} bytes per page")

    def assertTextContains(self, page: PdfPage, words):
        text = " ".join(page.text.upper().split())
        missing = [word for word in words if word.upper() not in text]
        self.assertFalse(missing, f"Words missing from page {page.number} text layer: {missing}\n{text}")
