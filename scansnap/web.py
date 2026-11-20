#!/usr/bin/env python3
"""Authenticated local web control plane for the ScanSnap Pi appliance."""
from __future__ import annotations

import json
import fcntl
import os
import re
import secrets
import shlex
import signal
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from collections import deque
from queue import Empty, Queue
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import requests
import scan_queue

ROOT = Path(os.environ.get("SCANSNAP_ROOT", "/opt/scansnap"))
VERSION_FILE = ROOT / "VERSION"
if not VERSION_FILE.is_file():
    VERSION_FILE = Path(__file__).resolve().parent.parent / "VERSION"
try:
    APP_VERSION = VERSION_FILE.read_text(encoding="ascii").strip()
except OSError:
    APP_VERSION = "unknown"
UI_FILE = Path(os.environ.get("SCANSNAP_UI_FILE", str(ROOT / "ui" / "index.html")))
APP_FILE = Path(os.environ.get("SCANSNAP_APP_FILE", str(ROOT / "ui" / "app.js")))
FAVICON_FILE = Path(os.environ.get("SCANSNAP_FAVICON_FILE", str(ROOT / "ui" / "favicon.svg")))
APPLE_TOUCH_ICON_FILE = Path(os.environ.get("SCANSNAP_APPLE_TOUCH_ICON_FILE", str(ROOT / "ui" / "apple-touch-icon.png")))
CONFIG_FILE = Path(os.environ.get("SCANSNAP_CONFIG", "/etc/scansnap/config.env"))
TEST_PDF = Path(os.environ.get("SCANSNAP_TEST_PDF", "/var/lib/scansnap/test/latest.pdf"))
SCAN_LOG = Path(os.environ.get("SCANSNAP_SCAN_LOG", "/var/lib/scansnap/scan.log"))
SCAN_LOCK = Path("/var/lib/scansnap/scan.lock")
SCAN_SCRIPT = Path(os.environ.get("SCANSNAP_SCAN_SCRIPT", str(ROOT / "scan.sh")))
WEB_PASSWORD = os.environ.get("SCANSNAP_WEB_PASSWORD", "")
HOST = os.environ.get("SCANSNAP_WEB_HOST", "0.0.0.0")
PORT = int(os.environ.get("SCANSNAP_WEB_PORT", "8080"))
TLS_CERT = os.environ.get("SCANSNAP_TLS_CERT", "/etc/scansnap/tls/web.crt")
TLS_KEY = os.environ.get("SCANSNAP_TLS_KEY", "/etc/scansnap/tls/web.key")
SESSION_SECONDS = 12 * 60 * 60
MAX_BODY = 16384
MAX_CONNECTIONS = 16
TLS_HANDSHAKE_TIMEOUT = 5
HTTP_IO_TIMEOUT = 15

CONFIG_FIELDS = {
    "NEXTCLOUD_URL": "nextcloud_url",
    "NEXTCLOUD_USER": "nextcloud_user",
    "NEXTCLOUD_FOLDER": "nextcloud_folder",
    "SCAN_SOURCE": "scan_source",
    "SCAN_MODE": "scan_mode",
    "SCAN_SMOOTH_BACKGROUND": "scan_smooth_background",
    "SCAN_AUTO_PAPER": "scan_auto_paper",
    "SCAN_RESOLUTION": "scan_resolution",
    "SCAN_PAGE_WIDTH": "scan_page_width",
    "SCAN_PAGE_HEIGHT": "scan_page_height",
    "OCR_LANG": "ocr_lang",
    "BLANK_STDDEV": "blank_stddev",
}
RESOLUTIONS = {"200", "300", "600"}
SOURCES = {"ADF Duplex", "ADF Front"}
MODES = {"Auto", "Color", "Gray", "Lineart"}
OCR_LANGUAGES = {"deu+eng", "deu", "eng"}

_sessions: dict[str, float] = {}
_sessions_lock = threading.Lock()
_job_lock = threading.Lock()
_job = {"id": None, "state": "idle", "kind": None, "phase": "idle", "pages_scanned": 0, "pages_total": None, "started_at": None, "finished_at": None, "message": "Noch kein Scan gestartet."}
_scanner_cache: tuple[float, dict] | None = None
_scanner_cache_lock = threading.Lock()


def read_config() -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = CONFIG_FILE.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return values
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, raw = stripped.split("=", 1)
        try:
            parsed = shlex.split(raw, comments=False)
        except ValueError:
            continue
        values[key.strip()] = " ".join(parsed)
    return values


def public_config() -> dict:
    values = read_config()
    result = {field: values.get(key, "") for key, field in CONFIG_FIELDS.items()}
    result["scan_auto_paper"] = values.get("SCAN_AUTO_PAPER", "1")
    result["scan_smooth_background"] = values.get(
        "SCAN_SMOOTH_BACKGROUND", values.get("SCAN_REMOVE_BACKGROUND", "1")
    )
    result["nextcloud_password_set"] = bool(
        values.get("NEXTCLOUD_APP_PASSWORD")
        and not values["NEXTCLOUD_APP_PASSWORD"].lower().startswith("xxxxx")
    )
    return result


def validate_config(data: dict, current: dict[str, str]) -> dict[str, str]:
    values = dict(current)
    for key, field in CONFIG_FIELDS.items():
        if field in data:
            values[key] = str(data[field]).strip()

    if values.get("SCAN_SOURCE", "ADF Duplex") not in SOURCES:
        raise ValueError("Ungültige Scanquelle.")
    if values.get("SCAN_MODE", "Color") not in MODES:
        raise ValueError("Ungültiger Scanmodus.")
    smooth_background = values.get("SCAN_SMOOTH_BACKGROUND", values.get("SCAN_REMOVE_BACKGROUND", "1"))
    if smooth_background not in {"0", "1"}:
        raise ValueError("Ungültige Papierglättung.")
    values["SCAN_SMOOTH_BACKGROUND"] = smooth_background
    values.pop("SCAN_REMOVE_BACKGROUND", None)
    if values.get("SCAN_AUTO_PAPER", "1") not in {"0", "1"}:
        raise ValueError("Ungültige automatische Papiergrößenerkennung.")
    values["SCAN_AUTO_PAPER"] = values.get("SCAN_AUTO_PAPER", "1")
    if values.get("SCAN_RESOLUTION", "300") not in RESOLUTIONS:
        raise ValueError("Auflösung muss 200, 300 oder 600 dpi sein.")
    if values.get("OCR_LANG", "deu+eng") not in OCR_LANGUAGES:
        raise ValueError("Ungültige OCR-Sprache.")
    for key in ("SCAN_PAGE_WIDTH", "SCAN_PAGE_HEIGHT"):
        value = values.get(key, "210" if key.endswith("WIDTH") else "297")
        if not value.isdigit() or not 50 <= int(value) <= 500:
            raise ValueError("Papiermaße müssen zwischen 50 und 500 mm liegen.")
    try:
        blank_stddev = float(values.get("BLANK_STDDEV", "6"))
    except ValueError as exc:
        raise ValueError("Leerseiten-Schwelle muss eine Zahl sein.") from exc
    if not 0 <= blank_stddev <= 30:
        raise ValueError("Leerseiten-Schwelle muss zwischen 0 und 30 liegen.")

    url = values.get("NEXTCLOUD_URL", "").strip()
    if url:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError("Bitte eine gültige Nextcloud-URL ohne Zugangsdaten eingeben.")
        values["NEXTCLOUD_URL"] = url.rstrip("/")
    folder = values.get("NEXTCLOUD_FOLDER", "Scans").strip().strip("/")
    if any(part in {".", ".."} for part in folder.split("/")):
        raise ValueError("Der Nextcloud-Ordner enthält einen ungültigen Pfad.")
    values["NEXTCLOUD_FOLDER"] = folder or "Scans"

    password = str(data.get("nextcloud_password", ""))
    if password:
        values["NEXTCLOUD_APP_PASSWORD"] = password
    if data.get("clear_nextcloud_password"):
        values["NEXTCLOUD_APP_PASSWORD"] = ""
    return values


def save_config(values: dict[str, str]) -> None:
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    content = "".join(f"{key}={shlex.quote(value)}\n" for key, value in sorted(values.items()))
    descriptor, temporary = tempfile.mkstemp(prefix="config.", dir=CONFIG_FILE.parent, text=True)
    try:
        os.fchmod(descriptor, 0o640)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, CONFIG_FILE)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def scan_lock_busy() -> bool:
    try:
        with SCAN_LOCK.open("rb") as stream:
            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
            return False
    except OSError:
        return False


def scanner_status(force: bool = False) -> dict:
    global _scanner_cache
    now = time.monotonic()
    if scan_lock_busy():
        with _scanner_cache_lock:
            devices = _scanner_cache[1].get("devices", []) if _scanner_cache else []
            state = {
                "available": True,
                "busy": True,
                "devices": devices,
                "message": "Papiereinzug läuft; Scanner ist belegt.",
            }
            _scanner_cache = (now, state)
        return dict(state)
    with _scanner_cache_lock:
        if not force and _scanner_cache and not _scanner_cache[1].get("busy") and now - _scanner_cache[0] < 8:
            return dict(_scanner_cache[1])
    try:
        result = subprocess.run(["scanimage", "-L"], capture_output=True, text=True, timeout=12, check=False)
        output = (result.stdout + result.stderr).strip()
        devices = [line.strip() for line in result.stdout.splitlines() if line.strip().startswith("device `")]
        state = {"available": bool(devices), "busy": False, "devices": devices, "message": output or "Keine Scanner gefunden."}
    except (OSError, subprocess.TimeoutExpired) as exc:
        state = {"available": False, "busy": False, "devices": [], "message": f"scanimage konnte nicht ausgeführt werden: {exc}"}
    with _scanner_cache_lock:
        _scanner_cache = (now, state)
    return dict(state)


def nextcloud_test(values: dict[str, str]) -> None:
    base = values.get("NEXTCLOUD_URL", "").rstrip("/")
    username = values.get("NEXTCLOUD_USER", "")
    password = values.get("NEXTCLOUD_APP_PASSWORD", "")
    if not base or not username or not password or password.lower().startswith("xxxxx"):
        raise ValueError("Bitte URL, Benutzer und App-Passwort speichern.")
    root = f"{base}/remote.php/dav/files/{quote(username, safe='')}"
    auth = (username, password)
    folder_path = root
    for part in filter(None, values.get("NEXTCLOUD_FOLDER", "Scans").strip("/").split("/")):
        folder_path += "/" + quote(part, safe="")
        response = requests.request("MKCOL", folder_path, auth=auth, timeout=15)
        if response.status_code not in {201, 405}:
            if response.status_code == 401:
                raise ValueError("Nextcloud hat Benutzer oder App-Passwort abgelehnt.")
            raise ValueError(f"Der Zielordner ist nicht erreichbar (HTTP {response.status_code}).")
    probe = folder_path + "/.scansnap-test-" + secrets.token_hex(8)
    response = requests.put(probe, data=b"", auth=auth, timeout=15)
    if response.status_code not in {201, 204}:
        if response.status_code == 401:
            raise ValueError("Nextcloud hat Benutzer oder App-Passwort abgelehnt.")
        raise ValueError(f"Schreibtest im Zielordner fehlgeschlagen (HTTP {response.status_code}).")
    requests.delete(probe, auth=auth, timeout=15).raise_for_status()


def nextcloud_folders(values: dict[str, str], folder: str) -> list[dict[str, str]]:
    base = values.get("NEXTCLOUD_URL", "").rstrip("/")
    username = values.get("NEXTCLOUD_USER", "")
    password = values.get("NEXTCLOUD_APP_PASSWORD", "")
    if not base or not username or not password or password.lower().startswith("xxxxx"):
        raise ValueError("Bitte URL, Benutzer und gespeichertes App-Passwort prüfen.")
    parts = list(filter(None, folder.strip("/").split("/")))
    if any(part in {".", ".."} for part in parts):
        raise ValueError("Ungültiger Nextcloud-Ordnerpfad.")

    root = f"{base}/remote.php/dav/files/{quote(username, safe='')}"
    requested = root + ("/" + "/".join(quote(part, safe="") for part in parts) if parts else "")
    response = requests.request(
        "PROPFIND",
        requested,
        auth=(username, password),
        headers={"Depth": "1", "Content-Type": "application/xml"},
        data=b'<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/></d:prop></d:propfind>',
        timeout=15,
    )
    if response.status_code == 401:
        raise ValueError("Nextcloud hat Benutzer oder App-Passwort abgelehnt.")
    if response.status_code != 207:
        raise ValueError(f"Nextcloud-Ordner konnten nicht geladen werden (HTTP {response.status_code}).")

    root_path = unquote(urlsplit(root).path).rstrip("/")
    requested_parts = unquote(urlsplit(requested).path).removeprefix(root_path).strip("/").split("/")
    folders = []
    requested_parts = [] if requested_parts == [""] else requested_parts
    try:
        document = ET.fromstring(response.content)
    except ET.ParseError as exc:
        raise ValueError("Nextcloud hat eine ungültige Ordnerantwort zurückgegeben.") from exc
    for item in document.iter():
        if item.tag.rsplit("}", 1)[-1] != "response":
            continue
        href = next((child.text for child in item.iter() if child.tag.rsplit("}", 1)[-1] == "href"), None)
        is_collection = any(child.tag.rsplit("}", 1)[-1] == "collection" for child in item.iter())
        if not href or not is_collection:
            continue
        item_path = unquote(urlsplit(href).path).rstrip("/")
        if not item_path.startswith(root_path + "/"):
            continue
        item_parts = item_path[len(root_path) + 1:].split("/")
        if len(item_parts) != len(requested_parts) + 1 or item_parts[:-1] != requested_parts:
            continue
        child_name = item_parts[-1]
        if child_name:
            folders.append({"name": child_name, "path": "/".join([*requested_parts, child_name])})
    return sorted(folders, key=lambda item: item["name"].casefold())


def job_snapshot() -> dict:
    with _job_lock:
        result = dict(_job)
    if result.get("queue_id"):
        queued = next((job for job in scan_queue.jobs() if job["id"] == result["queue_id"]), None)
        if queued:
            state = queued["state"]
            result.update(state="queued" if state in {"queued", "processing"} else state,
                          phase=state, message=queued["message"])
            if queued.get("finished_at"):
                result["finished_at"] = datetime.fromtimestamp(queued["finished_at"], timezone.utc).isoformat()
        else:
            result.update(state="expired", phase="expired", message="Der Auftrag ist nicht mehr in der Warteschlange.")
    return result


def queue_snapshot() -> list[dict]:
    entries = scan_queue.jobs()
    finished = [job for job in entries if job["state"] in {"done", "error"}][-100:]
    visible = [job for job in entries if job["state"] in {"queued", "processing"}] + finished
    return [{key: value for key, value in job.items() if key != "output"}
            for job in sorted(visible, key=lambda job: job["created_at"])]


def read_scan_log(limit: int = 120) -> list[dict[str, str]]:
    entries = deque(maxlen=limit)
    timestamp = ""
    timestamp_pattern = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]\s*(.*)$")
    try:
        with SCAN_LOG.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                line = line.strip()
                if not line:
                    continue
                match = timestamp_pattern.match(line)
                if match:
                    timestamp, line = match.groups()
                if line:
                    entries.append({"timestamp": timestamp, "message": line[:2000]})
    except FileNotFoundError:
        return []
    return list(entries)


def scan_progress(line: str) -> dict | None:
    match = re.search(r"\bScanning page (\d+)", line)
    if match:
        page = int(match.group(1))
        return {"phase": "scan", "pages_scanned": page - 1, "pages_total": None, "message": f"Scanne Seite {page} …"}
    match = re.search(r"\bScanned page (\d+)", line)
    if match:
        page = int(match.group(1))
        return {"phase": "scan", "pages_scanned": page, "pages_total": None, "message": f"Seite {page} erfasst …"}
    match = re.search(r"Batch terminated, (\d+) pages scanned", line)
    if match:
        pages = int(match.group(1))
        return {"phase": "processing", "pages_scanned": pages, "pages_total": pages, "message": f"Einzug beendet; {pages} Seiten werden verarbeitet …"}
    match = re.search(r"Start processing (\d+) pages concurrently", line)
    if match:
        pages = int(match.group(1))
        return {"phase": "processing", "pages_scanned": pages, "pages_total": pages, "message": f"OCR-Verarbeitung für {pages} Seiten …"}
    if "page is facing" in line:
        return {"phase": "processing", "message": "Seitenausrichtung wird geprüft …"}
    if "Postprocessing" in line:
        return {"phase": "optimizing", "message": "PDF wird optimiert …"}
    if "Image optimization ratio:" in line:
        return {"phase": "optimizing", "message": "PDF-Kompression abgeschlossen …"}
    if line.startswith("Hochgeladen:"):
        return {"phase": "upload", "message": f"Upload abgeschlossen: {line.partition(':')[2].strip()}"}
    if line.startswith("Testscan erstellt:"):
        return {"phase": "complete", "message": "Test-PDF wird bereitgestellt …"}
    return None


def read_process_output(stream, output_queue: Queue) -> None:
    for line in stream:
        output_queue.put(line.rstrip())
    output_queue.put(None)


def run_scan(job_id: str, kind: str) -> None:
    command = [str(SCAN_SCRIPT)]
    if kind == "test":
        command.append("--test")
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            start_new_session=True,
        )
        output_queue = Queue()
        reader = threading.Thread(target=read_process_output, args=(process.stdout, output_queue), daemon=True)
        reader.start()
        output = []
        deadline = time.monotonic() + 1800
        timed_out = False
        stream_closed = False
        while not stream_closed:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
                timed_out = True
                break
            try:
                line = output_queue.get(timeout=min(0.25, remaining))
            except Empty:
                if process.poll() is not None and not reader.is_alive():
                    break
                continue
            if line is None:
                stream_closed = True
                continue
            if line:
                output.append(line[:2000])
                if len(output) > 300:
                    del output[:100]
                progress = scan_progress(line)
                if progress:
                    with _job_lock:
                        if _job["id"] == job_id:
                            _job.update(progress)
        reader.join(timeout=1)
        if timed_out:
            state, message = "error", "Scan nach 30 Minuten abgebrochen."
            process.stdout.close()
        else:
            return_code = process.wait()
            output_text = "\n".join(output).strip()
            state = "done" if return_code == 0 else "error"
            result_line = next((line for line in reversed(output) if line.startswith(("Hochgeladen:", "Testscan erstellt:"))), "")
            message = result_line or ("Testscan abgeschlossen." if kind == "test" else "Scan abgeschlossen.")
            queue_line = next((line for line in output if line.startswith("Auftrag eingereiht: ")), "")
            if return_code == 0 and queue_line:
                state, message = "queued", "Einzug abgeschlossen; Dokument in der Warteschlange."
                with _job_lock:
                    if _job["id"] == job_id:
                        _job["queue_id"] = queue_line.partition(": ")[2]
            if return_code and not output_text:
                message = f"Scan fehlgeschlagen (Exit {return_code})."
            elif return_code:
                message = output_text[-3000:]
    except OSError as exc:
        state, message = "error", f"Scan-Skript konnte nicht gestartet werden: {exc}"
    with _job_lock:
        if _job["id"] == job_id and _job["state"] != "cancelled":
            _job.update({"state": state, "phase": "queued" if state == "queued" else "complete" if state == "done" else "error", "finished_at": None if state == "queued" else datetime.now(timezone.utc).isoformat(), "message": message})


def start_scan(kind: str) -> dict:
    with _job_lock:
        if _job["state"] == "running" or scan_lock_busy():
            raise RuntimeError("Ein Scan läuft bereits.")
        job_id = secrets.token_hex(8)
        _job.update({
            "id": job_id,
            "queue_id": None,
            "state": "running",
            "kind": kind,
            "phase": "starting",
            "pages_scanned": 0,
            "pages_total": None,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "finished_at": None,
            "message": "Scan läuft …",
        })
    threading.Thread(target=run_scan, args=(job_id, kind), daemon=True).start()
    return job_snapshot()


class Handler(BaseHTTPRequestHandler):
    server_version = f"ScanSnapPi/{APP_VERSION}"

    def log_message(self, fmt: str, *args) -> None:
        print(f"{self.log_date_time_string()} {self.address_string()} {fmt % args}")

    def send_json(self, status: int, payload: dict, headers: dict | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if headers:
            for key, value in headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("Ungültige Anfragegröße.") from exc
        if length < 1 or length > MAX_BODY:
            raise ValueError("Die Anfrage ist leer oder zu groß.")
        try:
            data = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError("Ungültiges JSON.") from exc
        if not isinstance(data, dict):
            raise ValueError("JSON-Objekt erwartet.")
        return data

    def session_token(self) -> str:
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        morsel = cookie.get("scansnap_session")
        return morsel.value if morsel else ""

    def authenticated(self) -> bool:
        token = self.session_token()
        now = time.time()
        with _sessions_lock:
            for expired in [key for key, expiry in _sessions.items() if expiry < now]:
                del _sessions[expired]
            expiry = _sessions.get(token)
            if expiry:
                _sessions[token] = now + SESSION_SECONDS
                return True
        return False

    def require_auth(self) -> bool:
        if self.authenticated():
            return True
        self.send_json(401, {"error": "Anmeldung erforderlich."})
        return False

    def same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        return urlsplit(origin).netloc == self.headers.get("Host", "")

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        assets = {
            "/": (UI_FILE, "text/html; charset=utf-8"),
            "/app.js": (APP_FILE, "text/javascript; charset=utf-8"),
            "/favicon.svg": (FAVICON_FILE, "image/svg+xml"),
            "/apple-touch-icon.png": (APPLE_TOUCH_ICON_FILE, "image/png"),
        }
        if path in assets:
            asset, content_type = assets[path]
            try:
                body = asset.read_bytes()
            except OSError:
                self.send_error(404, "Weboberfläche nicht installiert")
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; script-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com https://esm.sh; connect-src 'self' https://esm.sh; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/session":
            self.send_json(200, {"authenticated": self.authenticated()})
            return
        if not path.startswith("/api/"):
            self.send_json(404, {"error": "Nicht gefunden."})
            return
        if not self.require_auth():
            return
        if path == "/api/status":
            try:
                service = subprocess.run(["systemctl", "is-active", "scanbd"], capture_output=True, text=True, timeout=3, check=False).stdout.strip()
            except (OSError, subprocess.TimeoutExpired):
                service = "unknown"
            self.send_json(200, {
                "hostname": socket.gethostname(),
                "scanner": scanner_status(),
                "scanbd": service or "unknown",
                "job": job_snapshot(),
                "queue": queue_snapshot(),
            })
        elif path == "/api/log":
            self.send_json(200, {"entries": read_scan_log()})
        elif path == "/api/config":
            self.send_json(200, public_config())
        elif path == "/api/scan/test/latest.pdf":
            try:
                body = TEST_PDF.read_bytes()
            except OSError:
                self.send_json(404, {"error": "Noch kein Testscan vorhanden."})
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Disposition", 'inline; filename="scansnap-test.pdf"')
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_json(404, {"error": "Nicht gefunden."})

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/login":
            try:
                data = self.read_json()
            except ValueError as exc:
                self.send_json(400, {"error": str(exc)})
                return
            supplied = str(data.get("password", ""))
            if not WEB_PASSWORD or not secrets.compare_digest(supplied, WEB_PASSWORD):
                self.send_json(401, {"error": "Passwort stimmt nicht."})
                return
            token = secrets.token_urlsafe(32)
            with _sessions_lock:
                _sessions[token] = time.time() + SESSION_SECONDS
            self.send_json(200, {"authenticated": True}, {
                "Set-Cookie": f"scansnap_session={token}; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age={SESSION_SECONDS}"
            })
            return
        if path != "/api/logout" and not self.require_auth():
            return
        if not self.same_origin():
            self.send_json(403, {"error": "Cross-Origin-Anfrage abgelehnt."})
            return
        if path == "/api/logout":
            token = self.session_token()
            with _sessions_lock:
                _sessions.pop(token, None)
            self.send_json(200, {"authenticated": False}, {"Set-Cookie": "scansnap_session=; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=0"})
            return
        try:
            data = self.read_json()
            if path == "/api/test/scanner":
                result = scanner_status(force=True)
                self.send_json(200 if result["available"] else 503, result)
            elif path == "/api/nextcloud/folders":
                values = read_config()
                folder = str(data.get("path", ""))
                self.send_json(200, {"path": folder.strip("/"), "folders": nextcloud_folders(values, folder)})
            elif path == "/api/scan/cancel":
                with _job_lock:
                    web_job_id = _job["id"] if _job["state"] == "running" else None
                try:
                    result = subprocess.run(
                        ["/usr/bin/sudo", "-n", "/usr/local/sbin/scansnap-reset"],
                        capture_output=True,
                        text=True,
                        timeout=15,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    self.send_json(503, {"error": "Scan konnte nicht sicher abgebrochen werden."})
                    return
                if result.returncode:
                    error = result.stderr.strip() or "Scan konnte nicht sicher abgebrochen werden."
                    self.send_json(409, {"error": error})
                    return
                now = datetime.now(timezone.utc).isoformat()
                with _job_lock:
                    if web_job_id and _job["id"] == web_job_id:
                        if _job["state"] != "done":
                            _job.update({"state": "cancelled", "phase": "cancelled", "finished_at": now, "message": "Scan abgebrochen."})
                    else:
                        _job.update({
                            "id": secrets.token_hex(8),
                            "state": "cancelled",
                            "kind": "button",
                            "queue_id": None,
                            "phase": "cancelled",
                            "started_at": now,
                            "finished_at": now,
                            "message": "Scan über die Scanner-Taste abgebrochen.",
                        })
                    job = dict(_job)
                self.send_json(200, {"job": job, "message": "Scan abgebrochen."})
            elif path == "/api/test/nextcloud":
                nextcloud_test(read_config())
                self.send_json(200, {"ok": True, "message": "WebDAV-Schreibtest erfolgreich; Testdatei wurde wieder entfernt."})
            elif path in {"/api/scan/test", "/api/scan"}:
                app_password = read_config().get("NEXTCLOUD_APP_PASSWORD", "")
                if path == "/api/scan" and (not app_password or app_password.lower().startswith("xxxxx")):
                    self.send_json(400, {"error": "Bitte zuerst das Nextcloud-App-Passwort speichern."})
                    return
                try:
                    job = start_scan("test" if path.endswith("/test") else "upload")
                except RuntimeError as exc:
                    self.send_json(409, {"error": str(exc)})
                    return
                self.send_json(202, {"job": job})
            else:
                self.send_json(404, {"error": "Nicht gefunden."})
        except ValueError as exc:
            self.send_json(400, {"error": str(exc)})
        except requests.RequestException:
            self.send_json(502, {"error": "Nextcloud ist nicht erreichbar oder hat die Anfrage abgelehnt."})

    def do_PUT(self) -> None:
        if urlsplit(self.path).path != "/api/config":
            self.send_json(404, {"error": "Nicht gefunden."})
            return
        if not self.require_auth():
            return
        if not self.same_origin():
            self.send_json(403, {"error": "Cross-Origin-Anfrage abgelehnt."})
            return
        try:
            data = self.read_json()
            values = validate_config(data, read_config())
            save_config(values)
            self.send_json(200, {"ok": True, "config": public_config()})
        except ValueError as exc:
            self.send_json(400, {"error": str(exc)})
        except OSError:
            self.send_json(500, {"error": "Konfiguration konnte nicht gespeichert werden."})


class WebServer(ThreadingHTTPServer):
    request_queue_size = MAX_CONNECTIONS

    def __init__(self, address: tuple[str, int], tls: ssl.SSLContext) -> None:
        self.tls = tls
        self.connections = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.notify_socket = os.environ.get("NOTIFY_SOCKET", "")
        if self.notify_socket.startswith("@"):
            self.notify_socket = "\0" + self.notify_socket[1:]
        # Notify from the accept loop so systemd notices if that loop stops.
        watchdog_usec = int(os.environ.get("WATCHDOG_USEC", "0"))
        watchdog_pid = int(os.environ.get("WATCHDOG_PID", str(os.getpid())))
        self.watchdog_interval = watchdog_usec / 2_000_000 if watchdog_pid == os.getpid() else 0
        self.next_watchdog = 0.0
        super().__init__(address, Handler)

    def notify_systemd(self, message: bytes) -> None:
        if self.notify_socket:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notifier:
                notifier.setblocking(False)
                notifier.sendto(message, self.notify_socket)

    def service_actions(self) -> None:
        now = time.monotonic()
        if self.watchdog_interval and now >= self.next_watchdog:
            try:
                self.notify_systemd(b"WATCHDOG=1")
            except BlockingIOError:
                return
            self.next_watchdog = now + self.watchdog_interval

    def process_request(self, request: socket.socket, client_address: tuple) -> None:
        if not self.connections.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.connections.release()
            raise

    def process_request_thread(self, request: socket.socket, client_address: tuple) -> None:
        try:
            # TLS on the listening socket would perform the handshake in accept().
            with self.tls.wrap_socket(request, server_side=True, do_handshake_on_connect=False) as connection:
                connection.settimeout(TLS_HANDSHAKE_TIMEOUT)
                connection.do_handshake()
                connection.settimeout(HTTP_IO_TIMEOUT)
                super().process_request_thread(connection, client_address)
        except OSError:
            # Clients can disconnect or time out before sending an HTTP request.
            pass
        finally:
            request.close()
            self.connections.release()


def main() -> None:
    if not WEB_PASSWORD:
        raise SystemExit("SCANSNAP_WEB_PASSWORD fehlt; Webdienst wird nicht gestartet.")
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(TLS_CERT, TLS_KEY)
    with WebServer((HOST, PORT), tls) as server:
        server.notify_systemd(b"READY=1")
        print(f"ScanSnap Pi Webserver läuft auf https://{HOST}:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
