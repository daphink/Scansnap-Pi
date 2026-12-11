#!/usr/bin/env python3
"""Turn captured pages into searchable PDFs and optionally upload them to Nextcloud."""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import nullcontext
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote

import img2pdf
import requests
from PIL import Image, ImageChops, ImageStat

from paper_crop import straighten_and_crop

# Text is recognised from a separate OCR image (see ocr_image.py) that Tesseract binarises adaptively.
OCR_IMAGE_PLUGIN = Path(__file__).with_name("ocr_image.py")
OCR_THRESHOLDING = "sauvola"

MONTHS = {
    "januar": 1, "jan": 1, "februar": 2, "feb": 2, "märz": 3, "maerz": 3, "mär": 3,
    "april": 4, "apr": 4, "mai": 5, "juni": 6, "jun": 6, "juli": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "oktober": 10, "okt": 10,
    "november": 11, "nov": 11, "dezember": 12, "dez": 12,
}
DOC_TYPES = [
    "Rechnung", "Mahnung", "Kündigung", "Vertrag", "Bescheid", "Kontoauszug",
    "Lohnabrechnung", "Gehaltsabrechnung", "Versicherung", "Angebot", "Quittung",
    "Beleg", "Bestätigung", "Mitteilung", "Steuer", "Befund", "Rezept", "Zeugnis",
]
# Storage level -> JPEG quality of color and grayscale Page images. Resolution is the same in
# every level, and black-and-white pages are always stored as lossless JBIG2.
STORAGE_LEVELS = {"compact": 70, "balanced": 85, "maximum": 95}
STOP = re.compile(r"^(seite|page|tel|fax|e-?mail|www|iban|bic|ust|steuer-?nr|datum|\d)", re.I)


def env(name, default=None):
    v = os.environ.get(name, default)
    if v is None:
        sys.exit(f"Missing setting: {name}")
    return v


def is_blank(path: Path) -> bool:
    threshold = float(os.environ.get("BLANK_STDDEV", "6"))
    if threshold <= 0:
        return False
    resolution = int(os.environ.get("SCAN_RESOLUTION", "300"))
    with Image.open(path) as source:
        # Judge only the sheet, not the scanner background around it (on a reduced copy for speed).
        factor = max(1, resolution // 100)
        reduced = source.convert("L").reduce(factor)
        sheet = straighten_and_crop(reduced, resolution // factor)
        img = (source.convert("L") if sheet is reduced else sheet).resize((200, 280))
    if ImageStat.Stat(img).stddev[0] < threshold:
        return True
    histogram = img.histogram()
    dark_ink_ratio = sum(histogram[:176]) / (img.width * img.height)
    if dark_ink_ratio < 0.015:
        try:
            result = subprocess.run(
                ["tesseract", str(path), "stdout", "-l", os.environ.get("OCR_LANG", "deu+eng"), "--psm", "6"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            result = None
        if result is not None and result.returncode == 0 and not result.stdout.strip():
            return True
    return dark_ink_ratio < 0.0005


def storage_level() -> str:
    level = os.environ.get("SCAN_STORAGE_LEVEL", "balanced")
    if level not in STORAGE_LEVELS:
        print(f"Unknown storage level {level!r}. Using balanced.", file=sys.stderr)
        return "balanced"
    return level


def encode_page_images(pdf_path: Path, quality: int, subsampling: str) -> None:
    """Store every color and grayscale image as JPEG once, at the given quality.

    OCRmyPDF keeps images lossless (and bilevel images as lossless JBIG2), so this is the
    only lossy step. Bilevel, indexed and masked images are left unchanged.
    """
    import io
    import pikepdf

    with pikepdf.Pdf.open(pdf_path, allow_overwriting_input=True) as pdf:
        for page in pdf.pages:
            for _, image in page.images.items():
                if image.get("/SMask") is not None or image.get("/Mask") is not None:
                    continue
                picture = pikepdf.PdfImage(image)
                if picture.bits_per_component != 8 or picture.indexed or picture.mode not in {"L", "RGB"}:
                    continue
                if picture.filters != ["/FlateDecode"]:
                    continue
                buffer = io.BytesIO()
                picture.as_pil_image().save(buffer, format="JPEG", quality=quality,
                                            subsampling=subsampling, optimize=True)
                image.write(buffer.getvalue(), filter=pikepdf.Name.DCTDecode)
                if "/DecodeParms" in image:
                    del image["/DecodeParms"]
        pdf.save(pdf_path)


def build_pdf(pages, out: Path):
    raw = out.with_suffix(".raw.pdf")
    raw.write_bytes(img2pdf.convert([str(p) for p in pages]))
    level = storage_level()
    # Keep images lossless through OCRmyPDF; Ghostscript would otherwise pick its own JPEG quality.
    subprocess.run(
        ["ocrmypdf", "-l", env("OCR_LANG", "deu+eng"), "--rotate-pages",
         "--rotate-pages-threshold", "8", "--plugin", str(OCR_IMAGE_PLUGIN),
         "--tesseract-thresholding", OCR_THRESHOLDING,
         "--optimize", "1", "--output-type", "pdfa-2", "--pdfa-image-compression", "lossless",
         str(raw), str(out)],
        check=True,
    )
    raw.unlink()
    encode_page_images(out, STORAGE_LEVELS[level], "4:4:4" if level == "maximum" else "4:2:0")
    print(f"Storage level: {level}")


def classify_auto_page(page: Path | Image.Image) -> str:
    with nullcontext(page) if isinstance(page, Image.Image) else Image.open(page) as source:
        color_sample = source.convert("RGB")
        color_sample.thumbnail((512, 512))
        total = color_sample.width * color_sample.height
        red, green, blue = color_sample.split()
        lightest = ImageChops.lighter(ImageChops.lighter(red, green), blue)
        darkest = ImageChops.darker(ImageChops.darker(red, green), blue)
        chroma = ImageChops.subtract(lightest, darkest).point(lambda spread: 255 if spread >= 28 else 0)
        # With a spread of at least 28 the channel sum is at most 737 (mean < 246).
        # Only the lower brightness bound remains. Clipping the sum at 255 preserves it.
        channel_sum = color_sample.convert("L", (1, 1, 1, 0))
        bright = channel_sum.point(lambda value: 255 if value >= 90 else 0)
        color_pixels = ImageChops.darker(chroma, bright).histogram()[255]
        if total and color_pixels / total >= 0.001:
            return "Color"

        gray_sample = source.convert("L")
        gray_sample.thumbnail((512, 512))
        histogram = gray_sample.histogram()
        total = sum(histogram)
        if not total:
            return "Gray"
        dark_ratio = sum(histogram[:32]) / total
        light_ratio = sum(histogram[240:]) / total
        midtone_ratio = sum(histogram[32:240]) / total
        if dark_ratio >= 0.002 and light_ratio >= 0.65 and midtone_ratio <= 0.025:
            return "Lineart"
        return "Gray"


def whiten_paper(image: Image.Image) -> Image.Image:
    """Lift light, nearly neutral paper to white on RGB and grayscale pages."""
    scale = min(1.0, 256 / max(image.size))
    sample = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))),
                          Image.Resampling.NEAREST)
    if image.mode == "L":
        paper = sorted(value for value in sample.getdata() if value >= 210)
    else:
        paper = sorted(min(rgb) for rgb in sample.getdata() if min(rgb) >= 210 and max(rgb) - min(rgb) <= 14)
    if len(paper) < sample.width * sample.height / 5:
        return image

    # Allow for grain below the median paper tone. Fade the correction at ink edges.
    white_point = max(210, paper[len(paper) // 2] - 10)
    brightness_mask = [max(0, min(255, (v - white_point + 16) * 255 // 16)) for v in range(256)]
    if image.mode == "L":
        tones = [value + round((255 - value) * weight / 255) for value, weight in enumerate(brightness_mask)]
        return image.point(tones)
    neutral_mask = [max(0, min(255, (22 - v) * 255 // 8)) for v in range(256)]
    # Limit temporary channels and masks to a strip, especially for 600 dpi scans.
    for top in range(0, image.height, 128):
        box = (0, top, image.width, min(top + 128, image.height))
        red, green, blue = image.crop(box).split()
        low = ImageChops.darker(red, ImageChops.darker(green, blue))
        high = ImageChops.lighter(red, ImageChops.lighter(green, blue))
        spread = ImageChops.subtract(high, low)
        mask = ImageChops.multiply(low.point(brightness_mask), spread.point(neutral_mask))
        image.paste((255, 255, 255), box, mask)
    return image


def binarise_lineart(image: Image.Image, threshold: int) -> Image.Image:
    """Fixed-threshold black and white page. Placeholder until the adaptive threshold (#19)."""
    return image.convert("L").point(lambda value: 255 if value >= threshold else 0, mode="1")


def prepare_pages(pages: list[Path], output_dir: Path) -> list[Path]:
    mode = os.environ.get("SCAN_MODE", "Auto")
    output_dir.mkdir(parents=True, exist_ok=True)
    resolution = int(os.environ.get("SCAN_RESOLUTION", "300"))
    prepared_pages = []
    for index, page in enumerate(pages, start=1):
        with Image.open(page) as source:
            sheet = straighten_and_crop(source, resolution)  # Paper crop in every Scan mode
            profile = classify_auto_page(sheet) if mode == "Auto" else mode
            prepared = sheet.convert("RGB" if profile == "Color" else "L")
            if profile == "Lineart":
                # Fixed Lineart captures grayscale; 150 matches the former scanner threshold.
                prepared = binarise_lineart(prepared, 180 if mode == "Auto" else 150)
            else:
                prepared = whiten_paper(prepared)
            output = output_dir / f"page-{index:04d}.png"
            prepared.save(output, format="PNG", dpi=(resolution, resolution))
            prepared_pages.append(output)
        if mode == "Auto":
            print(f"Automatic profile: page {index} -> {profile}")
    return prepared_pages


def pdf_text(pdf: Path) -> str:
    return subprocess.run(["pdftotext", "-layout", str(pdf), "-"], capture_output=True, text=True).stdout


def find_date(text: str) -> date:
    today = date.today()
    cands = []
    for d, m, y in re.findall(r"\b(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4}|\d{2})\b", text):
        cands.append((int(y), int(m), int(d)))
    for y, m, d in re.findall(r"\b(\d{4})-(\d{2})-(\d{2})\b", text):
        cands.append((int(y), int(m), int(d)))
    for d, mon, y in re.findall(r"\b(\d{1,2})\.?\s+([A-Za-zäöüÄÖÜ]{3,9})\.?\s+(\d{4})\b", text):
        if mon.lower() in MONTHS:
            cands.append((int(y), MONTHS[mon.lower()], int(d)))
    for y, m, d in cands:
        y += 2000 if y < 100 else 0
        try:
            c = date(y, m, d)
        except ValueError:
            continue
        if today - timedelta(days=365 * 30) <= c <= today + timedelta(days=1):
            return c
    return today


def llm_title(text: str):
    url = os.environ.get("LLM_URL")  # OpenAI-compatible API, e.g. https://api.openai.com/v1
    if not url:
        return None
    try:
        r = requests.post(
            url.rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {os.environ.get('LLM_API_KEY', '')}"},
            json={
                "model": env("LLM_MODEL", "gpt-4o-mini"),
                "messages": [
                    {"role": "system", "content": "Antworte nur mit einem kurzen deutschen Dokumenttitel "
                     "(max. 6 Wörter, Format: 'Absender Dokumentart', keine Sonderzeichen)."},
                    {"role": "user", "content": text[:4000]},
                ],
            },
            timeout=60,
        )
        return r.json()["choices"][0]["message"]["content"].strip().strip('"')
    except Exception as e:
        print(f"LLM request failed. Using the filename heuristic: {e}", file=sys.stderr)
        return None


def heuristic_title(text: str) -> str:
    lines = [l.strip() for l in text.splitlines() if len(l.strip()) > 2]
    doc = next((t for t in DOC_TYPES if re.search(t, text, re.I)), "")
    sender = next((l for l in lines[:15] if re.search(r"[A-Za-zÄÖÜäöü]{3}", l) and not STOP.match(l)), "")
    sender = " ".join(sender.split()[:4])
    return f"{sender} {doc}".strip() or "Scan"


def safe(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\n\r\t]+', " ", name)
    return re.sub(r"\s+", " ", name).strip()[:80] or "Scan"


def upload(pdf: Path, name: str):
    base = env("NEXTCLOUD_URL").rstrip("/")
    user = env("NEXTCLOUD_USER")
    auth = (user, env("NEXTCLOUD_APP_PASSWORD"))
    folder = env("NEXTCLOUD_FOLDER", "Scans").strip("/")
    root = f"{base}/remote.php/dav/files/{quote(user)}"
    path = ""
    for part in folder.split("/"):
        path += "/" + quote(part)
        requests.request("MKCOL", root + path, auth=auth, timeout=30)  # HTTP 405 indicates that the collection already exists.
    target, n = name, 1
    while requests.head(f"{root}{path}/{quote(target)}", auth=auth, timeout=30).status_code == 200:
        n += 1
        target = name.replace(".pdf", f" ({n}).pdf")
    with pdf.open("rb") as f:
        r = requests.put(f"{root}{path}/{quote(target)}", data=f, auth=auth, timeout=300)
    r.raise_for_status()
    return target


def main(scan_dir: str, no_upload: bool = False, output: Path | None = None):
    pages = sorted(p for p in Path(scan_dir).iterdir() if p.suffix in (".pnm", ".png", ".jpg", ".tif"))
    pages = [p for p in pages if not is_blank(p)]
    if not pages:
        sys.exit("No pages found.")
    with tempfile.TemporaryDirectory(prefix="scansnap-pi-scan.") as tmp:
        pages = prepare_pages(pages, Path(tmp) / "pages")
        pdf = Path(tmp) / "scan.pdf"
        build_pdf(pages, pdf)
        if no_upload:
            if output is None:
                raise ValueError("--output is required when uploading is disabled.")
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(pdf, output)
            print(f"Test scan created: {output.name}")
        else:
            text = pdf_text(pdf)
            title = safe(llm_title(text) or heuristic_title(text))
            name = f"{find_date(text).isoformat()}_{title}.pdf"
            final = upload(pdf, name)
            print(f"Uploaded: {final}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("scan_dir")
    parser.add_argument("--no-upload", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    main(args.scan_dir, no_upload=args.no_upload, output=args.output)
