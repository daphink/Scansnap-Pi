#!/usr/bin/env python3
"""Authenticated local web control plane for the ScanSnap Pi appliance."""
from __future__ import annotations

import asyncio
import hashlib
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
from functools import lru_cache
from queue import Empty, Queue
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import requests
from tornado.escape import json_encode
from tornado.template import Template
from tornado.httpserver import HTTPServer
from tornado.iostream import StreamClosedError
from tornado.web import Application, RequestHandler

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
WEB_CONFIG = CONFIG_FILE.with_name("web.env")
TEST_PDF = Path(os.environ.get("SCANSNAP_TEST_PDF", "/var/lib/scansnap/test/latest.pdf"))
SCAN_LOG = Path(os.environ.get("SCANSNAP_SCAN_LOG", "/var/lib/scansnap/scan.log"))
SCAN_LOCK = Path("/var/lib/scansnap/scan.lock")
SCAN_SCRIPT = Path(os.environ.get("SCANSNAP_SCAN_SCRIPT", str(ROOT / "scan.sh")))
HOST = os.environ.get("SCANSNAP_WEB_HOST", "0.0.0.0")
PORT = int(os.environ.get("SCANSNAP_WEB_PORT", "8080"))
TLS_CERT = os.environ.get("SCANSNAP_TLS_CERT", "/etc/scansnap/tls/web.crt")
TLS_KEY = os.environ.get("SCANSNAP_TLS_KEY", "/etc/scansnap/tls/web.key")
SESSION_SECONDS = 12 * 60 * 60
MAX_BODY = 16384
MAX_CONNECTIONS = 16
HEADER_TIMEOUT = 5  # Includes the TLS handshake.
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

LOCALES_DIR = UI_FILE.parent / "locales"
LANGUAGES = ("en", "de", "pl")


@lru_cache(maxsize=len(LANGUAGES))
def catalog(language: str) -> dict[str, str]:
    return json.loads((LOCALES_DIR / f"{language}.json").read_text(encoding="utf-8"))


def preferred_language(header: str) -> str:
    choices = []
    for item in header.lower().split(","):
        tag, _, weight = item.strip().partition(";")
        language = tag.strip().split("-")[0]
        if language in LANGUAGES:
            try:
                priority = float(weight.strip().removeprefix("q=")) if weight else 1.0
            except ValueError:
                continue
            if 0 < priority <= 1:
                choices.append((priority, language))
    return max(choices, key=lambda choice: choice[0])[1] if choices else "en"


class Message:
    """Resolve shared job state in the language of the requesting browser."""

    def __init__(self, key: str, **values):
        self.key = key
        self.values = values

    def render(self, messages: dict[str, str]) -> str:
        return messages[self.key].format_map(self.values)


def error_message(exc: Exception) -> Message | str:
    return exc.args[0] if exc.args and isinstance(exc.args[0], Message) else str(exc)


_sessions: dict[str, float] = {}
_config_lock = threading.Lock()
_job_lock = threading.Lock()
_job = {"id": None, "state": "idle", "kind": None, "phase": "idle", "pages_scanned": 0, "pages_total": None, "started_at": None, "finished_at": None, "message": Message("job.idle")}
_scanner_cache: tuple[float, dict] | None = None
_scanner_cache_lock = threading.Lock()


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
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


def read_config() -> dict[str, str]:
    return read_env_file(CONFIG_FILE)


_web_credentials = read_env_file(WEB_CONFIG)
WEB_PASSWORD = os.environ.get("SCANSNAP_WEB_PASSWORD") or _web_credentials.get("SCANSNAP_WEB_PASSWORD", "")
WEB_PASSWORD_HASH = _web_credentials.get("SCANSNAP_WEB_PASSWORD_HASH", "")


def web_setup_required() -> bool:
    return not (WEB_PASSWORD or WEB_PASSWORD_HASH)


def derive_web_password(password: bytes, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password, salt, 600_000)


def verify_web_password(password: bytes) -> bool:
    if WEB_PASSWORD:
        return secrets.compare_digest(password, WEB_PASSWORD.encode())
    if WEB_PASSWORD_HASH:
        salt, digest = WEB_PASSWORD_HASH.split("$", 1)
        return secrets.compare_digest(derive_web_password(password, bytes.fromhex(salt)), bytes.fromhex(digest))
    return False


def save_web_password(password: bytes) -> str:
    salt = secrets.token_bytes(16)
    value = f"{salt.hex()}${derive_web_password(password, salt).hex()}"
    descriptor, temporary = tempfile.mkstemp(prefix="web.", dir=WEB_CONFIG.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as stream:
            stream.write(f"SCANSNAP_WEB_PASSWORD_HASH={value}\n")
            stream.flush()
            os.fsync(stream.fileno())
        # Publish the finished file only if another setup request has not won.
        os.link(temporary, WEB_CONFIG)
    finally:
        os.unlink(temporary)
    return value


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
        raise ValueError(Message("errors.source"))
    if values.get("SCAN_MODE", "Color") not in MODES:
        raise ValueError(Message("errors.mode"))
    smooth_background = values.get("SCAN_SMOOTH_BACKGROUND", values.get("SCAN_REMOVE_BACKGROUND", "1"))
    if smooth_background not in {"0", "1"}:
        raise ValueError(Message("errors.smoothing"))
    values["SCAN_SMOOTH_BACKGROUND"] = smooth_background
    values.pop("SCAN_REMOVE_BACKGROUND", None)
    if values.get("SCAN_AUTO_PAPER", "1") not in {"0", "1"}:
        raise ValueError(Message("errors.autoSize"))
    values["SCAN_AUTO_PAPER"] = values.get("SCAN_AUTO_PAPER", "1")
    if values.get("SCAN_RESOLUTION", "300") not in RESOLUTIONS:
        raise ValueError(Message("errors.resolution"))
    if values.get("OCR_LANG", "deu+eng") not in OCR_LANGUAGES:
        raise ValueError(Message("errors.ocr"))
    for key in ("SCAN_PAGE_WIDTH", "SCAN_PAGE_HEIGHT"):
        value = values.get(key, "210" if key.endswith("WIDTH") else "297")
        if not value.isdigit() or not 50 <= int(value) <= 500:
            raise ValueError(Message("errors.dimensions"))
    try:
        blank_stddev = float(values.get("BLANK_STDDEV", "6"))
    except ValueError as exc:
        raise ValueError(Message("errors.blankNumber")) from exc
    if not 0 <= blank_stddev <= 30:
        raise ValueError(Message("errors.blankRange"))

    url = values.get("NEXTCLOUD_URL", "").strip()
    if url:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError(Message("errors.url"))
        values["NEXTCLOUD_URL"] = url.rstrip("/")
    folder = values.get("NEXTCLOUD_FOLDER", "Scans").strip().strip("/")
    if any(part in {".", ".."} for part in folder.split("/")):
        raise ValueError(Message("errors.folder"))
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


def update_config(data: dict) -> dict:
    with _config_lock:
        save_config(validate_config(data, read_config()))
        return public_config()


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
                "message": Message("scanner.busy"),
            }
            _scanner_cache = (now, state)
        return dict(state)
    with _scanner_cache_lock:
        if not force and _scanner_cache and not _scanner_cache[1].get("busy") and now - _scanner_cache[0] < 8:
            return dict(_scanner_cache[1])
    try:
        result = subprocess.run(
            ["scanimage", "-L"], capture_output=True, text=True, timeout=12, check=False,
            env={**os.environ, "LC_ALL": "C.UTF-8", "LANGUAGE": "C"},
        )
        output = (result.stdout + result.stderr).strip()
        devices = [line.strip() for line in result.stdout.splitlines() if line.strip().startswith("device `")]
        message = output if devices else Message("scanner.notFound")
        if not devices and output:
            message = Message("scanner.notFoundDetail", detail=output)
        state = {"available": bool(devices), "busy": False, "devices": devices, "message": message}
    except (OSError, subprocess.TimeoutExpired) as exc:
        state = {"available": False, "busy": False, "devices": [], "message": Message("scanner.commandFailed", detail=str(exc))}
    with _scanner_cache_lock:
        _scanner_cache = (now, state)
    return dict(state)


def nextcloud_test(values: dict[str, str]) -> None:
    base = values.get("NEXTCLOUD_URL", "").rstrip("/")
    username = values.get("NEXTCLOUD_USER", "")
    password = values.get("NEXTCLOUD_APP_PASSWORD", "")
    if not base or not username or not password or password.lower().startswith("xxxxx"):
        raise ValueError(Message("errors.cloudSettings"))
    root = f"{base}/remote.php/dav/files/{quote(username, safe='')}"
    auth = (username, password)
    folder_path = root
    for part in filter(None, values.get("NEXTCLOUD_FOLDER", "Scans").strip("/").split("/")):
        folder_path += "/" + quote(part, safe="")
        response = requests.request("MKCOL", folder_path, auth=auth, timeout=15)
        if response.status_code not in {201, 405}:
            if response.status_code == 401:
                raise ValueError(Message("errors.cloudLogin"))
            raise ValueError(Message("errors.cloudDestination", status=response.status_code))
    probe = folder_path + "/.scansnap-test-" + secrets.token_hex(8)
    response = requests.put(probe, data=b"", auth=auth, timeout=15)
    if response.status_code not in {201, 204}:
        if response.status_code == 401:
            raise ValueError(Message("errors.cloudLogin"))
        raise ValueError(Message("errors.cloudWrite", status=response.status_code))
    requests.delete(probe, auth=auth, timeout=15).raise_for_status()


def nextcloud_folders(values: dict[str, str], folder: str) -> list[dict[str, str]]:
    base = values.get("NEXTCLOUD_URL", "").rstrip("/")
    username = values.get("NEXTCLOUD_USER", "")
    password = values.get("NEXTCLOUD_APP_PASSWORD", "")
    if not base or not username or not password or password.lower().startswith("xxxxx"):
        raise ValueError(Message("errors.checkCloudSettings"))
    parts = list(filter(None, folder.strip("/").split("/")))
    if any(part in {".", ".."} for part in parts):
        raise ValueError(Message("errors.cloudPath"))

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
        raise ValueError(Message("errors.cloudLogin"))
    if response.status_code != 207:
        raise ValueError(Message("errors.cloudFolders", status=response.status_code))

    root_path = unquote(urlsplit(root).path).rstrip("/")
    requested_parts = unquote(urlsplit(requested).path).removeprefix(root_path).strip("/").split("/")
    folders = []
    requested_parts = [] if requested_parts == [""] else requested_parts
    try:
        document = ET.fromstring(response.content)
    except ET.ParseError as exc:
        raise ValueError(Message("errors.cloudResponse")) from exc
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
                          phase=state, message=queue_message(queued))
            if queued.get("finished_at"):
                result["finished_at"] = datetime.fromtimestamp(queued["finished_at"], timezone.utc).isoformat()
        else:
            result.update(state="expired", phase="expired", message=Message("job.expired"))
    return result


# Queue records written before message_key was introduced.
LEGACY_QUEUE_KEYS = {
    "Wartet auf Verarbeitung.": "worker.waiting",
    "OCR und PDF-Verarbeitung laufen.": "worker.processing",
    "Verarbeitung abgeschlossen.": "worker.done",
    "Verarbeitung fehlgeschlagen; Rohdaten und Protokoll bleiben erhalten.": "worker.failed",
    "Verarbeitung nach 30 Minuten abgebrochen; Rohdaten bleiben erhalten.": "worker.timeout",
    "Verarbeitung konnte nicht ausgefuehrt werden; Rohdaten bleiben erhalten.": "worker.error",
}


def queue_message(job: dict) -> Message | str:
    key = job.get("message_key") or LEGACY_QUEUE_KEYS.get(job.get("message"))
    return Message(key) if key in scan_queue.WORKER_MESSAGES else job.get("message", "")


def queue_snapshot() -> list[dict]:
    entries = scan_queue.jobs()
    finished = [job for job in entries if job["state"] in {"done", "error"}][-100:]
    visible = [job for job in entries if job["state"] in {"queued", "processing"}] + finished
    result = []
    for job in sorted(visible, key=lambda job: job["created_at"]):
        public = {key: value for key, value in job.items() if key not in {"output", "message_key"}}
        public["message"] = queue_message(job)
        result.append(public)
    return result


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


# Older scan scripts can still report these events in German.
UPLOAD_PREFIXES = ("Uploaded:", "Hochgeladen:")
TEST_SCAN_PREFIXES = ("Test scan created:", "Testscan erstellt:")
QUEUE_PREFIXES = ("Job queued: ", "Auftrag eingereiht: ")


def scan_progress(line: str) -> dict | None:
    match = re.search(r"\bScanning page (\d+)", line)
    if match:
        page = int(match.group(1))
        return {"phase": "scan", "pages_scanned": page - 1, "pages_total": None, "message": Message("job.scanningPage", page=page)}
    match = re.search(r"\bScanned page (\d+)", line)
    if match:
        page = int(match.group(1))
        return {"phase": "scan", "pages_scanned": page, "pages_total": None, "message": Message("job.scannedPage", page=page)}
    match = re.search(r"Batch terminated, (\d+) pages scanned", line)
    if match:
        pages = int(match.group(1))
        return {"phase": "processing", "pages_scanned": pages, "pages_total": pages, "message": Message("job.processingPages", pages=pages)}
    match = re.search(r"Start processing (\d+) pages concurrently", line)
    if match:
        pages = int(match.group(1))
        return {"phase": "processing", "pages_scanned": pages, "pages_total": pages, "message": Message("job.ocrPages", pages=pages)}
    if "page is facing" in line:
        return {"phase": "processing", "message": Message("job.orientation")}
    if "Postprocessing" in line:
        return {"phase": "optimizing", "message": Message("job.optimizing")}
    if "Image optimization ratio:" in line:
        return {"phase": "optimizing", "message": Message("job.compressed")}
    if line.startswith(UPLOAD_PREFIXES):
        return {"phase": "upload", "message": Message("job.uploaded", file=line.partition(":")[2].strip())}
    if line.startswith(TEST_SCAN_PREFIXES):
        return {"phase": "complete", "message": Message("job.testReady")}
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
            state, message = "error", Message("job.timeout")
            process.stdout.close()
        else:
            return_code = process.wait()
            output_text = "\n".join(output).strip()
            state = "done" if return_code == 0 else "error"
            result_line = next((line for line in reversed(output) if line.startswith(UPLOAD_PREFIXES + TEST_SCAN_PREFIXES)), "")
            message = Message("job.testDone") if kind == "test" else Message("job.done")
            if result_line:
                key = "job.uploaded" if result_line.startswith(UPLOAD_PREFIXES) else "job.testFile"
                message = Message(key, file=result_line.partition(":")[2].strip())
            queue_line = next((line for line in output if line.startswith(QUEUE_PREFIXES)), "")
            if return_code == 0 and queue_line:
                state, message = "queued", Message("job.queued")
                with _job_lock:
                    if _job["id"] == job_id:
                        _job["queue_id"] = queue_line.partition(": ")[2]
            if return_code and not output_text:
                message = Message("job.exit", code=return_code)
            elif return_code:
                message = output_text[-3000:]
    except OSError as exc:
        state, message = "error", Message("job.scriptFailed", detail=str(exc))
    with _job_lock:
        if _job["id"] == job_id and _job["state"] != "cancelled":
            _job.update({"state": state, "phase": "queued" if state == "queued" else "complete" if state == "done" else "error", "finished_at": None if state == "queued" else datetime.now(timezone.utc).isoformat(), "message": message})


def start_scan(kind: str) -> dict:
    with _job_lock:
        if _job["state"] == "running" or scan_lock_busy():
            raise RuntimeError(Message("job.alreadyRunning"))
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
            "message": Message("job.running"),
        })
    threading.Thread(target=run_scan, args=(job_id, kind), daemon=True).start()
    return job_snapshot()


def scanbd_status() -> str:
    try:
        result = subprocess.run(["pgrep", "-x", "scanbd"], stdout=subprocess.DEVNULL, timeout=3, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    return {0: "active", 1: "inactive"}.get(result.returncode, "unknown")


def status_snapshot() -> dict:
    return {
        "hostname": socket.gethostname(),
        "scanner": scanner_status(),
        "scanbd": scanbd_status(),
        "job": job_snapshot(),
        "queue": queue_snapshot(),
    }


class Handler(RequestHandler):
    def set_default_headers(self) -> None:
        self.set_header("Server", f"ScanSnapPi/{APP_VERSION}")

    def prepare(self) -> None:
        self.language = preferred_language(self.request.headers.get("Accept-Language", ""))

    def set_language_headers(self) -> None:
        self.set_header("Content-Language", self.language)
        self.set_header("Vary", "Accept-Language")

    def send_json(self, status: int, payload: dict) -> None:
        self.set_status(status)
        self.set_header("Cache-Control", "no-store")
        self.set_language_headers()
        self.set_header("Content-Type", "application/json; charset=UTF-8")
        self.finish(json.dumps(payload, default=lambda message: message.render(catalog(self.language))))

    def read_json(self) -> dict:
        if not 0 < len(self.request.body) <= MAX_BODY:
            raise ValueError(Message("errors.body"))
        try:
            data = json.loads(self.request.body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError(Message("errors.json")) from exc
        if not isinstance(data, dict):
            raise ValueError(Message("errors.object"))
        return data

    def authenticated(self) -> bool:
        token = self.get_cookie("scansnap_session", "")
        now = time.time()
        for expired in [key for key, expiry in _sessions.items() if expiry < now]:
            del _sessions[expired]
        if token in _sessions:
            _sessions[token] = now + SESSION_SECONDS
            return True
        return False

    def require_auth(self) -> bool:
        if self.authenticated():
            return True
        self.send_json(401, {"error": Message("errors.login")})
        return False

    def same_origin(self) -> bool:
        origin = self.request.headers.get("Origin")
        if not origin:
            return True
        return origin == f"https://{self.request.host}"

    def start_session(self) -> None:
        token = secrets.token_urlsafe(32)
        _sessions[token] = time.time() + SESSION_SECONDS
        self.set_cookie("scansnap_session", token, httponly=True, secure=True,
                        samesite="Strict", max_age=SESSION_SECONDS)
        self.send_json(200, {"authenticated": True})

    async def setup(self) -> None:
        global WEB_PASSWORD_HASH
        if not self.same_origin():
            self.send_json(403, {"error": Message("errors.origin")})
            return
        if not web_setup_required():
            self.send_json(409, {"error": Message("setup.completed")})
            return
        try:
            password = self.read_json().get("password")
            if not isinstance(password, str) or not password.strip():
                raise ValueError(Message("setup.required"))
            WEB_PASSWORD_HASH = await asyncio.to_thread(save_web_password, password.encode())
        except UnicodeEncodeError:
            self.send_json(400, {"error": Message("setup.required")})
            return
        except ValueError as exc:
            self.send_json(400, {"error": error_message(exc)})
            return
        except FileExistsError:
            self.send_json(409, {"error": Message("setup.completed")})
            return
        except OSError:
            self.send_json(500, {"error": Message("setup.saveFailed")})
            return
        self.start_session()

    async def get(self) -> None:
        path = self.request.path
        assets = {
            "/": (UI_FILE, "text/html; charset=utf-8"),
            "/app.js": (APP_FILE, "text/javascript; charset=utf-8"),
            "/favicon.svg": (FAVICON_FILE, "image/svg+xml"),
            "/apple-touch-icon.png": (APPLE_TOUCH_ICON_FILE, "image/png"),
        }
        if path in assets:
            asset, content_type = assets[path]
            try:
                body = await asyncio.to_thread(asset.read_bytes)
            except OSError:
                self.send_error(404)
                return
            self.set_header("Content-Type", content_type)
            self.set_header("Cache-Control", "no-cache")
            self.set_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; script-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com https://esm.sh; connect-src 'self' https://esm.sh; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            if path == "/":
                self.set_language_headers()
                messages = catalog(self.language)
                body = Template(body, whitespace="all").generate(
                    language=self.language, translations=json_encode(messages), noscript=messages["noScript"],
                )
            self.finish(body)
            return
        if path == "/api/session":
            session = {"authenticated": self.authenticated()}
            if web_setup_required():
                session["setup_required"] = True
            self.send_json(200, session)
            return
        if not path.startswith("/api/"):
            self.send_json(404, {"error": Message("errors.notFound")})
            return
        if not self.require_auth():
            return
        if path == "/api/status":
            self.send_json(200, await asyncio.to_thread(status_snapshot))
        elif path == "/api/log":
            self.send_json(200, {"entries": await asyncio.to_thread(read_scan_log)})
        elif path == "/api/config":
            self.send_json(200, await asyncio.to_thread(public_config))
        elif path == "/api/scan/test/latest.pdf":
            try:
                stream = await asyncio.to_thread(TEST_PDF.open, "rb")
            except OSError:
                self.send_json(404, {"error": Message("errors.noTest")})
                return
            self.set_header("Content-Type", "application/pdf")
            self.set_header("Content-Disposition", 'inline; filename="scansnap-test.pdf"')
            self.set_header("Cache-Control", "no-store")
            with stream:
                while chunk := await asyncio.to_thread(stream.read, 64 * 1024):
                    self.write(chunk)
                    try:
                        await asyncio.wait_for(self.flush(), HTTP_IO_TIMEOUT)
                    except asyncio.TimeoutError:
                        self.request.connection.close()
                        return
                    except StreamClosedError:
                        return
        else:
            self.send_json(404, {"error": Message("errors.notFound")})

    async def post(self) -> None:
        path = self.request.path
        if path == "/api/setup":
            await self.setup()
            return
        if path == "/api/login":
            try:
                data = self.read_json()
            except ValueError as exc:
                self.send_json(400, {"error": error_message(exc)})
                return
            supplied = str(data.get("password", ""))
            try:
                valid = await asyncio.to_thread(verify_web_password, supplied.encode())
            except UnicodeEncodeError:
                valid = False
            if not valid:
                self.send_json(401, {"error": Message("errors.password")})
                return
            self.start_session()
            return
        if path != "/api/logout" and not self.require_auth():
            return
        if not self.same_origin():
            self.send_json(403, {"error": Message("errors.origin")})
            return
        if path == "/api/logout":
            token = self.get_cookie("scansnap_session", "")
            _sessions.pop(token, None)
            self.clear_cookie("scansnap_session", httponly=True, secure=True, samesite="Strict")
            self.send_json(200, {"authenticated": False})
            return
        try:
            data = self.read_json()
            if path == "/api/test/scanner":
                result = await asyncio.to_thread(scanner_status, force=True)
                self.send_json(200 if result["available"] else 503, result)
            elif path == "/api/nextcloud/folders":
                values = read_config()
                folder = str(data.get("path", ""))
                folders = await asyncio.to_thread(nextcloud_folders, values, folder)
                self.send_json(200, {"path": folder.strip("/"), "folders": folders})
            elif path == "/api/scan/cancel":
                with _job_lock:
                    web_job_id = _job["id"] if _job["state"] == "running" else None
                try:
                    result = await asyncio.to_thread(
                        subprocess.run, ["/usr/bin/sudo", "-n", "/usr/local/sbin/scansnap-reset"],
                        capture_output=True,
                        text=True,
                        timeout=15,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    self.send_json(503, {"error": Message("errors.cancel")})
                    return
                if result.returncode:
                    detail = result.stderr.strip()
                    error = Message("errors.cancelDetail", detail=detail) if detail else Message("errors.cancel")
                    self.send_json(409, {"error": error})
                    return
                now = datetime.now(timezone.utc).isoformat()
                with _job_lock:
                    if web_job_id and _job["id"] == web_job_id:
                        if _job["state"] != "done":
                            _job.update({"state": "cancelled", "phase": "cancelled", "finished_at": now, "message": Message("job.cancelled")})
                    else:
                        _job.update({
                            "id": secrets.token_hex(8),
                            "state": "cancelled",
                            "kind": "button",
                            "queue_id": None,
                            "phase": "cancelled",
                            "started_at": now,
                            "finished_at": now,
                            "message": Message("job.buttonCancelled"),
                        })
                    job = dict(_job)
                self.send_json(200, {"job": job, "message": Message("job.cancelled")})
            elif path == "/api/test/nextcloud":
                await asyncio.to_thread(nextcloud_test, read_config())
                self.send_json(200, {"ok": True, "message": Message("cloud.testOk")})
            elif path in {"/api/scan/test", "/api/scan"}:
                app_password = read_config().get("NEXTCLOUD_APP_PASSWORD", "")
                if path == "/api/scan" and (not app_password or app_password.lower().startswith("xxxxx")):
                    self.send_json(400, {"error": Message("errors.savePassword")})
                    return
                try:
                    job = await asyncio.to_thread(start_scan, "test" if path.endswith("/test") else "upload")
                except RuntimeError as exc:
                    self.send_json(409, {"error": error_message(exc)})
                    return
                self.send_json(202, {"job": job})
            else:
                self.send_json(404, {"error": Message("errors.notFound")})
        except ValueError as exc:
            self.send_json(400, {"error": error_message(exc)})
        except requests.RequestException:
            self.send_json(502, {"error": Message("errors.cloudRequest")})

    async def put(self) -> None:
        if self.request.path != "/api/config":
            self.send_json(404, {"error": Message("errors.notFound")})
            return
        if not self.require_auth():
            return
        if not self.same_origin():
            self.send_json(403, {"error": Message("errors.origin")})
            return
        try:
            config = await asyncio.to_thread(update_config, self.read_json())
            self.send_json(200, {"ok": True, "config": config})
        except ValueError as exc:
            self.send_json(400, {"error": error_message(exc)})
        except OSError:
            self.send_json(500, {"error": Message("errors.saveConfig")})


class WebServer(HTTPServer):
    active_connections = 0

    def handle_stream(self, stream, address) -> None:
        if self.active_connections >= MAX_CONNECTIONS:
            stream.close()
            return
        super().handle_stream(stream, address)
        self.active_connections += 1

    def on_close(self, connection) -> None:
        super().on_close(connection)
        self.active_connections -= 1


async def main() -> None:
    if WEB_PASSWORD_HASH and not re.fullmatch(r"[a-f0-9]{32}\$[a-f0-9]{64}", WEB_PASSWORD_HASH):
        raise SystemExit("The web password hash in web.env is invalid.")
    if web_setup_required() and WEB_CONFIG.exists():
        raise SystemExit("No web password was found in the existing web.env file.")
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(TLS_CERT, TLS_KEY)
    server = WebServer(
        Application([(r"/.*", Handler)]), ssl_options=tls, max_body_size=MAX_BODY,
        idle_connection_timeout=HEADER_TIMEOUT, body_timeout=HTTP_IO_TIMEOUT,
    )
    server.listen(PORT, address=HOST, backlog=MAX_CONNECTIONS)
    print(f"ScanSnap Pi web server listening on https://{HOST}:{PORT}", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
