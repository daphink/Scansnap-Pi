#!/usr/bin/env python3
"""Authenticated local web control plane for the ScanSnap Pi appliance."""
from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import socket
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlsplit

import requests

ROOT = Path(os.environ.get("SCANSNAP_ROOT", "/opt/scansnap"))
UI_FILE = Path(os.environ.get("SCANSNAP_UI_FILE", str(ROOT / "ui" / "index.html")))
APP_FILE = Path(os.environ.get("SCANSNAP_APP_FILE", str(ROOT / "ui" / "app.js")))
CONFIG_FILE = Path(os.environ.get("SCANSNAP_CONFIG", "/etc/scansnap/config.env"))
TEST_PDF = Path(os.environ.get("SCANSNAP_TEST_PDF", "/var/lib/scansnap/test/latest.pdf"))
SCAN_SCRIPT = Path(os.environ.get("SCANSNAP_SCAN_SCRIPT", str(ROOT / "scan.sh")))
WEB_PASSWORD = os.environ.get("SCANSNAP_WEB_PASSWORD", "")
HOST = os.environ.get("SCANSNAP_WEB_HOST", "0.0.0.0")
PORT = int(os.environ.get("SCANSNAP_WEB_PORT", "8080"))
SESSION_SECONDS = 12 * 60 * 60
MAX_BODY = 16384

CONFIG_FIELDS = {
    "NEXTCLOUD_URL": "nextcloud_url",
    "NEXTCLOUD_USER": "nextcloud_user",
    "NEXTCLOUD_FOLDER": "nextcloud_folder",
    "SCAN_SOURCE": "scan_source",
    "SCAN_MODE": "scan_mode",
    "SCAN_RESOLUTION": "scan_resolution",
    "SCAN_PAGE_WIDTH": "scan_page_width",
    "SCAN_PAGE_HEIGHT": "scan_page_height",
    "OCR_LANG": "ocr_lang",
    "BLANK_STDDEV": "blank_stddev",
}
RESOLUTIONS = {"200", "300", "600"}
SOURCES = {"ADF Duplex", "ADF Front"}
MODES = {"Color", "Gray", "Lineart"}
OCR_LANGUAGES = {"deu+eng", "deu", "eng"}

_sessions: dict[str, float] = {}
_sessions_lock = threading.Lock()
_job_lock = threading.Lock()
_job = {"id": None, "state": "idle", "kind": None, "started_at": None, "finished_at": None, "message": "Noch kein Scan gestartet."}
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
        os.fchmod(descriptor, 0o600)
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


def scanner_status(force: bool = False) -> dict:
    global _scanner_cache
    now = time.monotonic()
    with _scanner_cache_lock:
        if not force and _scanner_cache and now - _scanner_cache[0] < 8:
            return dict(_scanner_cache[1])
    try:
        result = subprocess.run(["scanimage", "-L"], capture_output=True, text=True, timeout=12, check=False)
        output = (result.stdout + result.stderr).strip()
        devices = [line.strip() for line in result.stdout.splitlines() if line.strip().startswith("device `")]
        state = {"available": bool(devices), "devices": devices, "message": output or "Keine Scanner gefunden."}
    except (OSError, subprocess.TimeoutExpired) as exc:
        state = {"available": False, "devices": [], "message": f"scanimage konnte nicht ausgeführt werden: {exc}"}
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


def job_snapshot() -> dict:
    with _job_lock:
        return dict(_job)


def run_scan(job_id: str, kind: str) -> None:
    command = [str(SCAN_SCRIPT)]
    if kind == "test":
        command.append("--test")
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=1800, check=False)
        output = (result.stdout + result.stderr).strip()
        state = "done" if result.returncode == 0 else "error"
        message = output[-3000:] or ("Testscan erstellt." if kind == "test" else "Scan abgeschlossen.")
        if result.returncode and not output:
            message = f"Scan fehlgeschlagen (Exit {result.returncode})."
    except subprocess.TimeoutExpired:
        state, message = "error", "Scan nach 30 Minuten abgebrochen."
    except OSError as exc:
        state, message = "error", f"Scan-Skript konnte nicht gestartet werden: {exc}"
    with _job_lock:
        if _job["id"] == job_id:
            _job.update({"state": state, "finished_at": datetime.now(timezone.utc).isoformat(), "message": message})


def start_scan(kind: str) -> dict:
    with _job_lock:
        if _job["state"] == "running":
            raise RuntimeError("Ein Scan läuft bereits.")
        job_id = secrets.token_hex(8)
        _job.update({
            "id": job_id,
            "state": "running",
            "kind": kind,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "finished_at": None,
            "message": "Scan läuft …",
        })
    threading.Thread(target=run_scan, args=(job_id, kind), daemon=True).start()
    return job_snapshot()


class Handler(BaseHTTPRequestHandler):
    server_version = "ScanSnapPi/1.0"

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
        if path in {"/", "/app.js"}:
            asset = UI_FILE if path == "/" else APP_FILE
            try:
                body = asset.read_bytes()
            except OSError:
                self.send_error(404, "Weboberfläche nicht installiert")
                return
            self.send_response(200)
            content_type = "text/html; charset=utf-8" if path == "/" else "text/javascript; charset=utf-8"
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
            })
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
                "Set-Cookie": f"scansnap_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_SECONDS}"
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
            self.send_json(200, {"authenticated": False}, {"Set-Cookie": "scansnap_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"})
            return
        try:
            data = self.read_json()
            if path == "/api/test/scanner":
                result = scanner_status(force=True)
                self.send_json(200 if result["available"] else 503, result)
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


def main() -> None:
    if not WEB_PASSWORD:
        raise SystemExit("SCANSNAP_WEB_PASSWORD fehlt; Webdienst wird nicht gestartet.")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    print(f"ScanSnap Pi Webserver läuft auf http://{HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
