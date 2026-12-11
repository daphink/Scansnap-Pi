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
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote

import img2pdf
import requests
from PIL import Image, ImageChops, ImageStat

from page_image import prepare_page_image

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
    img = Image.open(path).convert("L").resize((200, 280))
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


def build_pdf(pages, out: Path):
    raw = out.with_suffix(".raw.pdf")
    raw.write_bytes(img2pdf.convert([str(p) for p in pages]))
    scan_mode = os.environ.get("SCAN_MODE", "Color")
    image_compression = "jpeg" if scan_mode in {"Gray", "Color", "Auto"} else "lossless"
    subprocess.run(
        ["ocrmypdf", "-l", env("OCR_LANG", "deu+eng"), "--deskew", "--rotate-pages",
         "--rotate-pages-threshold", "8",
         "--optimize", "2", "--output-type", "pdfa-2", "--pdfa-image-compression", image_compression,
         "--jpeg-quality", "82", str(raw), str(out)],
        check=True,
    )
    raw.unlink()


def classify_auto_page(path: Path) -> str:
    with Image.open(path) as source:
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


def crop_to_content(image: Image.Image, resolution: int, margin_mm: float = 6) -> Image.Image:
    gray = image.convert("L")
    scale = min(1.0, 800 / max(gray.size))
    sample_size = (max(1, round(gray.width * scale)), max(1, round(gray.height * scale)))
    sample = gray.resize(sample_size)
    bounds = sample.point(lambda value: 255 if value < 225 else 0).getbbox()
    if not bounds:
        return image

    scale_x = image.width / sample.width
    scale_y = image.height / sample.height
    margin = max(1, round(resolution * margin_mm / 25.4))
    left = max(0, round(bounds[0] * scale_x) - margin)
    top = max(0, round(bounds[1] * scale_y) - margin)
    right = min(image.width, round(bounds[2] * scale_x) + margin)
    bottom = min(image.height, round(bounds[3] * scale_y) + margin)
    if left == 0 and top == 0 and right == image.width and bottom == image.height:
        return image
    return image.crop((left, top, right, bottom))


def prepare_pages(pages: list[Path], output_dir: Path) -> list[Path]:
    mode = os.environ.get("SCAN_MODE", "Color")
    if mode not in {"Auto", "Color", "Gray"}:
        return pages
    output_dir.mkdir(parents=True, exist_ok=True)
    resolution = int(os.environ.get("SCAN_RESOLUTION", "300"))
    prepared_pages = []
    for index, page in enumerate(pages, start=1):
        profile = classify_auto_page(page) if mode == "Auto" else mode
        with Image.open(page) as source:
            prepared = source.convert("RGB" if profile == "Color" else "L")
            if profile == "Lineart":
                prepared = prepared.point(lambda value: 255 if value >= 180 else 0, mode="1")
            else:
                prepared = prepare_page_image(prepared, resolution)
            if mode == "Auto":
                prepared = crop_to_content(prepared, resolution)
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
