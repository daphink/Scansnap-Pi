import http.client
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


class ScanbdStatusTests(unittest.TestCase):
    def test_daemon_status(self):
        with patch.object(sys, "path", [str(ROOT / "scansnap"), *sys.path]):
            from web import scanbd_status

        command = ["pgrep", "-x", "scanbd"]
        for code, expected in ((0, "active"), (1, "inactive"), (3, "unknown")):
            result = subprocess.CompletedProcess(command, code)
            with self.subTest(code=code), patch("subprocess.run", return_value=result) as run:
                self.assertEqual(scanbd_status(), expected)
                self.assertEqual(run.call_args.args[0], command)


class HTTPSFixture(unittest.TestCase):
    initial_password = ""

    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        root = Path(temporary.name)
        cert, key = root / "web.crt", root / "web.key"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
             "-keyout", str(key), "-out", str(cert)],
            check=True, capture_output=True,
        )
        cls.client_tls = ssl.create_default_context(cafile=str(cert))
        cls.config = root / "config.env"
        cls.pdf = root / "latest.pdf"
        cls.pdf.write_bytes(b"%PDF-test" + bytes(150_000))
        with socket.socket() as port_probe:
            port_probe.bind(("127.0.0.1", 0))
            cls.port = port_probe.getsockname()[1]

        cls.web_config = root / "web.env"
        if cls.initial_password:
            cls.web_config.write_text(f"SCANSNAP_WEB_PASSWORD='{cls.initial_password}'\n")
        cls.environment = {
            **os.environ, "SCANSNAP_ROOT": str(ROOT), "SCANSNAP_CONFIG": str(cls.config),
            "SCANSNAP_WEB_HOST": "127.0.0.1",
            "SCANSNAP_WEB_PORT": str(cls.port), "SCANSNAP_TLS_CERT": str(cert),
            "SCANSNAP_TLS_KEY": str(key), "SCANSNAP_TEST_PDF": str(cls.pdf),
        }
        cls.environment.pop("SCANSNAP_WEB_PASSWORD", None)
        cls.start_server()

    @classmethod
    def start_server(cls):
        cls.server = subprocess.Popen([sys.executable, str(ROOT / "scansnap/web.py")], env=cls.environment)
        cls.addClassCleanup(cls.server.wait, timeout=5)
        cls.addClassCleanup(cls.server.terminate)
        deadline = time.monotonic() + 10
        while cls.server.poll() is None and time.monotonic() < deadline:
            try:
                if cls.request("GET", "/api/session")[0] == 200:
                    break
            except ConnectionRefusedError:
                pass
            time.sleep(0.05)
        else:
            raise RuntimeError("Web service did not become ready")

    @classmethod
    def request(cls, method, path, data=None, headers=None):
        conn = http.client.HTTPSConnection("localhost", cls.port, timeout=3, context=cls.client_tls)
        try:
            body = json.dumps(data) if data is not None else None
            conn.request(method, path, body, {"Content-Type": "application/json", **(headers or {})})
            response = conn.getresponse()
            return response.status, response.headers, response.read()
        finally:
            conn.close()


class WebSetupTest(HTTPSFixture):
    def test_password_required_and_saved_once(self):
        status, _, body = self.request("GET", "/api/session")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"authenticated": False, "setup_required": True})
        self.assertEqual(self.request("GET", "/api/config")[0], 401)
        self.assertEqual(self.request("POST", "/api/login", {"password": ""})[0], 401)
        for password in ("", " \t", None, 123):
            with self.subTest(password=password):
                status, _, body = self.request("POST", "/api/setup", {"password": password}, {"Accept-Language": "de"})
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(body)["error"], "Gib ein Passwort ein.")
        password = ' local test "✓" '
        payload = {"password": password}
        self.assertEqual(self.request("POST", "/api/setup", payload, {"Origin": "https://example.invalid"})[0], 403)
        self.assertFalse(self.web_config.exists())
        status, headers, _ = self.request("POST", "/api/setup", payload)
        self.assertEqual(status, 200)
        self.assertIn("scansnap_session", headers["Set-Cookie"])
        self.assertNotIn(password, self.web_config.read_text())
        self.assertEqual(self.web_config.stat().st_mode & 0o777, 0o600)

        self.server.terminate()
        self.server.wait(timeout=5)
        self.start_server()
        self.assertEqual(json.loads(self.request("GET", "/api/session")[2]), {"authenticated": False})
        self.assertEqual(self.request("POST", "/api/setup", {"password": "replace"})[0], 409)
        self.assertEqual(self.request("POST", "/api/login", {"password": "replace"})[0], 401)
        self.assertEqual(self.request("POST", "/api/login", payload)[0], 200)


class WebServerTest(HTTPSFixture):
    initial_password = "local-test"

    def test_incomplete_tls_handshake_does_not_block_https(self):
        with socket.create_connection(("127.0.0.1", self.port), timeout=2) as silent_client:
            status, _, body = self.request("GET", "/api/session")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"authenticated": False})
            silent_client.settimeout(8)
            self.assertEqual(silent_client.recv(1), b"")

    def test_assets(self):
        status, headers, body = self.request("GET", "/apple-touch-icon.png")
        self.assertEqual(status, 200)
        self.assertEqual(body, (ROOT / "ui/apple-touch-icon.png").read_bytes())
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["Server"], "ScanSnapPi/" + (ROOT / "VERSION").read_text().strip())

    def test_session_settings_and_test_pdf(self):
        self.assertEqual(self.request("GET", "/api/config")[0], 401)
        self.assertEqual(self.request("GET", "/api/scan/test/latest.pdf")[0], 401)
        self.assertEqual(self.request("POST", "/api/login", {"password": "falsch"})[0], 401)
        status, headers, _ = self.request("POST", "/api/login", {"password": "local-test"})
        self.assertEqual(status, 200)
        cookie = SimpleCookie(headers["Set-Cookie"])["scansnap_session"]
        self.assertTrue(cookie["secure"] and cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Strict")
        session = {"Cookie": f"{cookie.key}={cookie.value}", "Origin": f"https://localhost:{self.port}"}
        settings = {"scan_mode": "Gray", "scan_smooth_background": "0", "nextcloud_password": "local-test-secret"}
        foreign = {**session, "Origin": "https://example.invalid"}
        self.assertEqual(self.request("PUT", "/api/config", settings, foreign)[0], 403)
        self.assertEqual(self.request("PUT", "/api/config", {"scan_mode": "invalid"}, session)[0], 400)
        self.assertEqual(self.request("PUT", "/api/config", settings, session)[0], 200)
        status, headers, body = self.request("GET", "/api/config", headers=session)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(json.loads(body)["scan_mode"], "Gray")
        self.assertEqual(json.loads(body)["scan_smooth_background"], "0")
        self.assertTrue(json.loads(body)["nextcloud_password_set"])
        self.assertNotIn(b"local-test-secret", body)
        self.assertIn("SCAN_MODE=Gray", self.config.read_text())
        status, headers, body = self.request("GET", "/api/scan/test/latest.pdf", headers=session)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/pdf")
        self.assertEqual(body, self.pdf.read_bytes())
        self.assertEqual(self.request("POST", "/api/logout", {}, session)[0], 200)
        self.assertEqual(self.request("GET", "/api/config", headers=session)[0], 401)

    def test_keep_raw_scans_setting_is_off_by_default_and_saved(self):
        status, headers, _ = self.request("POST", "/api/login", {"password": "local-test"})
        cookie = SimpleCookie(headers["Set-Cookie"])["scansnap_session"]
        session = {"Cookie": f"{cookie.key}={cookie.value}", "Origin": f"https://localhost:{self.port}",
                   "Accept-Language": "en"}
        self.config.write_text("SCAN_MODE=Gray\n")
        self.assertEqual(json.loads(self.request("GET", "/api/config", headers=session)[2])["scan_keep_raw"], "0")
        status, _, body = self.request("PUT", "/api/config", {"scan_keep_raw": "yes"}, session)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"], "Invalid setting for keeping raw scans.")
        self.assertEqual(self.request("PUT", "/api/config", {"scan_keep_raw": "1"}, session)[0], 200)
        self.assertEqual(json.loads(self.request("GET", "/api/config", headers=session)[2])["scan_keep_raw"], "1")
        self.assertIn("SCAN_KEEP_RAW=1", self.config.read_text())

    def test_page_and_api_follow_browser_language(self):
        for preference, language, login, error in (
            ("de-AT", "de", "Anmelden", "Passwort stimmt nicht."),
            ("en-GB", "en", "Sign in", "Incorrect password."),
            ("fr-FR, de;q=0.3, pl-PL;q=0.9", "pl", "Zaloguj się", "Nieprawidłowe hasło."),
            ("fr, pl;q=0", "en", "Sign in", "Incorrect password."),
            ("", "en", "Sign in", "Incorrect password."),
        ):
            with self.subTest(preference=preference):
                headers = {"Accept-Language": preference}
                status, response_headers, body = self.request("GET", "/", headers=headers)
                self.assertEqual(status, 200)
                self.assertEqual(response_headers["Content-Language"], language)
                self.assertIn("Accept-Language", response_headers["Vary"])
                page = body.decode()
                self.assertIn(f'<html lang="{language}">', page)
                catalog = json.loads(re.search(r'id="translations">(.*?)</script>', page, re.S)[1])
                self.assertEqual(catalog["login.submit"], login)
                self.assertIn(catalog["noScript"], page)
                status, _, body = self.request("POST", "/api/login", {"password": "wrong"}, headers)
                self.assertEqual(status, 401)
                self.assertEqual(json.loads(body)["error"], error)


class CatalogTests(unittest.TestCase):
    def test_message_keys_and_placeholders_match(self):
        catalogs = ROOT / "ui/locales"
        reference = json.loads((catalogs / "en.json").read_text())
        for path in catalogs.glob("*.json"):
            with self.subTest(language=path.stem):
                messages = json.loads(path.read_text())
                self.assertEqual(messages.keys(), reference.keys())
                for key, text in messages.items():
                    self.assertTrue(text.strip(), key)
                    self.assertEqual(set(re.findall(r"{\w+}", text)),
                                     set(re.findall(r"{\w+}", reference[key])), key)
