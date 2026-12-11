#!/usr/bin/env python3
"""Compare page processing variants on a set of raw scans.

Each variant is a page processing worker (process.py) plus scan settings. The script runs every
variant on every raw page through the worker's no-upload path, one page per run so that bytes,
time and the Page mode belong to exactly one page, and reports per page:

- bytes of the single-page PDF and of its images, the Page mode and image encoding,
- OCR word accuracy: the share of words of the corrected ground-truth text (pNNNN.txt next to
  pNNNN.pnm) found in the PDF's text layer, counting repeated words,
- processing time of the worker run,
- a side-by-side view: the raw page, then each variant's rendered page.

A reference set is a directory of sheets. Every directory below it (or the directory itself) that
holds raw pages (p0001.pnm, ...) is one sheet. An optional settings.json per sheet holds the
capture settings (written by the "keep raw scans" option); a variant's KEY=VALUE settings take
precedence. Pages the worker drops as blank are reported as "dropped".

Usage:
  compare.py REFERENCE_DIR --output OUT --variant NAME [WORKER] [KEY=VALUE ...] [--variant ...]

  WORKER defaults to SCANSNAP_WORKER, this checkout's scansnap/process.py or /opt/scansnap/process.py.

Example in the running container, comparing the installed worker with a modified copy:
  compare.py /var/lib/scansnap/raw --output /tmp/comparison \\
    --variant before /opt/scansnap/process.py --variant after /tmp/src/process.py SCAN_MODE=Auto

Results: OUT/report.json, OUT/report.md (also printed), OUT/views/SHEET/PAGE.png and
OUT/pdf/VARIANT/SHEET/PAGE.pdf. The raw pages, ground truth and results contain personal data:
keep them on the Pi and out of Git.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from PIL import Image, ImageDraw

from pipeline import PdfPage, font, missing_requirements, worker_path

RAW_SUFFIXES = (".pnm", ".png", ".jpg", ".tif")  # The pages the worker reads.
VIEW_HEIGHT = 1100  # Pixel height of each page in the side-by-side view.
LABEL_HEIGHT = 56
CLEARED_PREFIXES = ("SCAN_", "BLANK_", "OCR_", "LLM_", "NEXTCLOUD_")


def words(text: str) -> Counter:
    return Counter(re.findall(r"\w+", text.upper()))


def word_accuracy(truth: str, recognised: str) -> float | None:
    """Share of ground-truth words found in the recognised text, each occurrence counted once."""
    expected = words(truth)
    total = sum(expected.values())
    if not total:
        return None
    found = words(recognised)
    return sum(min(count, found[word]) for word, count in expected.items()) / total


def parse_variant(tokens: list[str]) -> dict:
    name, *rest = tokens
    if not re.fullmatch(r"[\w.-]+", name):
        raise argparse.ArgumentTypeError(f"Invalid variant name: {name}")
    worker = worker_path()
    if rest and "=" not in rest[0]:
        worker = Path(rest.pop(0)).resolve()
    settings = {}
    for item in rest:
        key, separator, value = item.partition("=")
        if not separator or not key:
            raise argparse.ArgumentTypeError(f"Expected KEY=VALUE, got: {item}")
        settings[key] = value
    return {"name": name, "worker": worker, "settings": settings}


def find_sheets(root: Path) -> list[tuple[str, Path, list[Path]]]:
    sheets = []
    for directory in sorted([root, *(path for path in root.rglob("*") if path.is_dir())]):
        pages = sorted(path for path in directory.iterdir() if path.is_file() and path.suffix in RAW_SUFFIXES)
        if pages:
            name = directory.relative_to(root).as_posix() if directory != root else root.name
            sheets.append((name, directory, pages))
    return sheets


def sheet_settings(directory: Path) -> dict[str, str]:
    path = directory / "settings.json"
    if not path.exists():
        return {}
    return {str(key): str(value) for key, value in json.loads(path.read_text(encoding="utf-8")).items()}


def run_page(variant: dict, page: Path, captured: dict[str, str], target: Path) -> dict:
    """Run one variant's worker on a single raw page and describe the resulting PDF page."""
    inherited = {key: value for key, value in os.environ.items() if not key.startswith(CLEARED_PREFIXES)}
    env = {**inherited, "SCAN_RESOLUTION": "300", **captured, **variant["settings"]}
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scansnap-pi-compare.") as name:
        scan_dir = Path(name) / "scan"
        scan_dir.mkdir()
        shutil.copyfile(page, scan_dir / page.name)
        started = time.monotonic()
        process = subprocess.run([sys.executable, str(variant["worker"]), str(scan_dir), "--no-upload",
                                  "--output", str(target)], env=env, capture_output=True, text=True)
        seconds = time.monotonic() - started
    row = {"status": "ok", "seconds": round(seconds, 2), "bytes": None, "image_bytes": None,
           "page_mode": None, "encoding": None, "word_accuracy": None, "pdf": None}
    log = process.stdout + process.stderr
    if process.returncode:
        row["status"] = "dropped" if "No pages found." in log else "failed"
        if row["status"] == "failed":
            row["log"] = log[-2000:]
        return row
    pdf_page = PdfPage(target, 1)
    image = pdf_page.page_image
    truth = page.with_suffix(".txt")
    row.update(bytes=target.stat().st_size, image_bytes=pdf_page.image_bytes, page_mode=image.page_mode,
               encoding=image.encoding)
    if truth.exists():
        accuracy = word_accuracy(truth.read_text(encoding="utf-8"), pdf_page.text)
        row["word_accuracy"] = None if accuracy is None else round(accuracy, 4)
    return row


def pane(image: Image.Image | None, label: str, size: tuple[int, int]) -> Image.Image:
    """A page with a label above it; a gray area when the variant produced no page."""
    width = max(size[0], 400)
    result = Image.new("RGB", (width, size[1] + LABEL_HEIGHT), (64, 64, 64) if image else (160, 160, 160))
    if image is not None:
        result.paste(image.convert("RGB"), (0, LABEL_HEIGHT))
    ImageDraw.Draw(result).text((12, 12), label, font=font(26), fill=(255, 255, 255))
    return result


def describe(row: dict) -> str:
    if row["status"] != "ok":
        return row["status"]
    accuracy = "" if row["word_accuracy"] is None else f", {row['word_accuracy']:.0%} words"
    return f"{row['page_mode']} {row['encoding']}, {row['bytes'] / 1000:.0f} kB{accuracy}, {row['seconds']:.1f} s"


def side_by_side(page: Path, resolution: int, results: list[tuple[str, dict, Path]], target: Path) -> None:
    """The raw page and each variant's rendered page at the same physical scale."""
    with Image.open(page) as raw:
        scale = VIEW_HEIGHT / raw.height
        size = (round(raw.width * scale), VIEW_HEIGHT)
        panes = [pane(raw.convert("RGB").resize(size, Image.Resampling.LANCZOS), "raw", size)]
    for name, row, pdf in results:
        label = f"{name}: {describe(row)}"
        if row["status"] == "ok":
            rendered = PdfPage(pdf, 1).render(dpi=max(1, round(resolution * scale)))
            panes.append(pane(rendered, label, rendered.size))
        else:
            panes.append(pane(None, label, size))
    height = max(item.height for item in panes)
    view = Image.new("RGB", (sum(item.width for item in panes) + 8 * (len(panes) - 1), height), (32, 32, 32))
    left = 0
    for item in panes:
        view.paste(item, (left, 0))
        left += item.width + 8
    target.parent.mkdir(parents=True, exist_ok=True)
    view.save(target)


def mean(values) -> float | None:
    values = [value for value in values if value is not None]
    return sum(values) / len(values) if values else None


def markdown(rows: list[dict], variants: list[str]) -> str:
    def number(value, pattern):
        return "–" if value is None else pattern.format(value)

    lines = ["| variant | pages | dropped | failed | kB per page | word accuracy | s per page |",
             "|---|---|---|---|---|---|---|"]
    for name in variants:
        own = [row for row in rows if row["variant"] == name]
        done = [row for row in own if row["status"] == "ok"]
        lines.append(f"| {name} | {len(own)} | {sum(row['status'] == 'dropped' for row in own)} | "
                     f"{sum(row['status'] == 'failed' for row in own)} | "
                     f"{number(mean(row['bytes'] / 1000 for row in done), '{:.0f}')} | "
                     f"{number(mean(row['word_accuracy'] for row in done), '{:.1%}')} | "
                     f"{number(mean(row['seconds'] for row in done), '{:.1f}')} |")
    lines += ["", "| variant | sheet | page | status | Page mode | encoding | kB | image kB | word accuracy | s |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for row in rows:
        lines.append(f"| {row['variant']} | {row['sheet']} | {row['page']} | {row['status']} | "
                     f"{row['page_mode'] or '–'} | {row['encoding'] or '–'} | "
                     f"{number(row['bytes'] and row['bytes'] / 1000, '{:.0f}')} | "
                     f"{number(row['image_bytes'] and row['image_bytes'] / 1000, '{:.0f}')} | "
                     f"{number(row['word_accuracy'], '{:.1%}')} | {row['seconds']:.1f} |")
    return "\n".join(lines) + "\n"


def compare(reference: Path, output: Path, variants: list[dict]) -> dict:
    sheets = find_sheets(reference)
    if not sheets:
        raise SystemExit(f"No raw pages found under {reference}")
    rows, views = [], {}
    for sheet, directory, pages in sheets:
        captured = sheet_settings(directory)
        for page in pages:
            results = []
            for variant in variants:
                pdf = output / "pdf" / variant["name"] / sheet / f"{page.stem}.pdf"
                row = run_page(variant, page, captured, pdf)
                row["pdf"] = pdf.relative_to(output).as_posix() if row["status"] == "ok" else None
                rows.append({"variant": variant["name"], "sheet": sheet, "page": page.stem, **row})
                results.append((variant["name"], row, pdf))
                print(f"{variant['name']} {sheet}/{page.stem}: {describe(row)}", file=sys.stderr, flush=True)
            view = Path("views") / sheet / f"{page.stem}.png"
            resolution = int({"SCAN_RESOLUTION": "300", **captured}["SCAN_RESOLUTION"])
            side_by_side(page, resolution, results, output / view)
            views[f"{sheet}/{page.stem}"] = view.as_posix()
    names = [variant["name"] for variant in variants]
    report = {"variants": [{"name": variant["name"], "worker": str(variant["worker"]),
                            "settings": variant["settings"]} for variant in variants],
              "pages": rows, "views": views}
    (output / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    table = markdown(rows, names)
    (output / "report.md").write_text(table, encoding="utf-8")
    print(table)
    return report


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                     epilog=__doc__.split("\n\n", 1)[1],
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("reference", type=Path, help="directory of raw sheets")
    parser.add_argument("--output", type=Path, required=True, help="directory for the report and views")
    parser.add_argument("--variant", nargs="+", action="append", required=True,
                        metavar="NAME [WORKER] [KEY=VALUE]", help="a worker and settings to compare")
    options = parser.parse_args(arguments)
    try:
        variants = [parse_variant(tokens) for tokens in options.variant]
    except argparse.ArgumentTypeError as exc:
        parser.error(str(exc))
    if len({variant["name"] for variant in variants}) != len(variants):
        parser.error("Variant names must be unique.")
    missing = missing_requirements()
    if missing:
        parser.error("Missing tools: " + ", ".join(missing) + ". Run the script inside the image.")
    options.output.mkdir(parents=True, exist_ok=True)
    compare(options.reference.resolve(), options.output.resolve(), variants)


if __name__ == "__main__":
    main()
