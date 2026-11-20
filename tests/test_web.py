import http.client
import json
from pathlib import Path
import socket
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scansnap"))
import web


class WebServerTest(unittest.TestCase):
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
        cls.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.tls.load_cert_chain(cert, key)
        cls.client_tls = ssl.create_default_context(cafile=str(cert))

    def test_incomplete_tls_handshake_does_not_block_https(self):
        with patch.dict(web.os.environ, NOTIFY_SOCKET="", WATCHDOG_USEC="0"), \
             web.WebServer(("127.0.0.1", 0), self.tls) as server:
            address = server.server_address
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            # Queue the silent client first, before the server starts accepting.
            with socket.create_connection(address, timeout=2) as silent_client:
                thread.start()
                try:
                    connection = http.client.HTTPSConnection(
                        "localhost", address[1], timeout=2, context=self.client_tls,
                    )
                    try:
                        connection.request("GET", "/api/session")
                        response = connection.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(json.load(response), {"authenticated": False})
                    finally:
                        connection.close()
                    silent_client.settimeout(8)
                    self.assertEqual(silent_client.recv(1), b"")
                finally:
                    # Release accept() even if a regression runs TLS in that thread.
                    silent_client.close()
                    server.shutdown()
                    thread.join(timeout=2)
