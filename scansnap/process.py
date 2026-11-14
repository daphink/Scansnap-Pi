#!/usr/bin/env python3
"""Verarbeitet gescannte Seiten: Leerseiten entfernen, PDF + OCR, Titel/Datum ermitteln, Nextcloud-Upload."""
from __future__ import annotations

import json
import os
import re
import argparse
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import img2pdf
import requests
from PIL import Image, ImageStat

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
        sys.exit(f"Fehlende Einstellung: {name}")
    return v


def is_blank(path: Path) -> bool:
    img = Image.open(path).convert("L").resize((200, 280))
    return ImageStat.Stat(img).stddev[0] < float(os.environ.get("BLANK_STDDEV", "6"))


def build_pdf(pages, out: Path):
    raw = out.with_suffix(".raw.pdf")
    raw.write_bytes(img2pdf.convert([str(p) for p in pages]))
    subprocess.run(
        ["ocrmypdf", "-l", env("OCR_LANG", "deu+eng"), "--deskew", "--rotate-pages",
         "--optimize", "1", "--output-type", "pdf", str(raw), str(out)],
        check=True,
    )
    raw.unlink()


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
    url = os.environ.get("LLM_URL")  # OpenAI-kompatibel, z.B. https://api.openai.com/v1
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
        print(f"LLM fehlgeschlagen, nutze Heuristik: {e}", file=sys.stderr)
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
        requests.request("MKCOL", root + path, auth=auth, timeout=30)  # 405 = existiert bereits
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
        sys.exit("Keine Seiten gefunden.")
    with tempfile.TemporaryDirectory() as tmp:
        pdf = Path(tmp) / "scan.pdf"
        build_pdf(pages, pdf)
        if no_upload:
            if output is None:
                raise ValueError("Für einen Scan ohne Upload muss --output gesetzt sein.")
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(pdf, output)
            print(f"Testscan erstellt: {output.name}")
        else:
            text = pdf_text(pdf)
            title = safe(llm_title(text) or heuristic_title(text))
            name = f"{find_date(text).isoformat()}_{title}.pdf"
            final = upload(pdf, name)
            print(f"Hochgeladen: {final}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("scan_dir")
    parser.add_argument("--no-upload", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    main(args.scan_dir, no_upload=args.no_upload, output=args.output)
