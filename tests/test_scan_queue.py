from contextlib import nullcontext
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


MODULE = Path(__file__).resolve().parents[1] / "scansnap" / "scan_queue.py"
SPEC = importlib.util.spec_from_file_location("scan_queue", MODULE)
queue = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(queue)


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.config = self.root / "config.env"
        self.config.write_text("SCAN_MODE=Color\nNEXTCLOUD_APP_PASSWORD='test-secret'\n")
        self.environment = patch.dict(os.environ, {"SCANSNAP_CONFIG": str(self.config)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        for name, value in (("QUEUE_DIR", self.root), ("ROOT", self.root), ("LOG_FILE", self.root / "scan.log")):
            replacement = patch.object(queue, name, value)
            replacement.start()
            self.addCleanup(replacement.stop)

    def enqueue(self, name="first", kind="test"):
        directory = self.root / ("scansnap-pi-scan." + name)
        directory.mkdir()
        (directory / "p0001.pnm").write_bytes(b"mock page")
        queue.enqueue(directory, kind, str(self.root / "latest.pdf"))
        return directory

    def load_web(self):
        specification = importlib.util.spec_from_file_location("web_under_test", MODULE.with_name("web.py"))
        web = importlib.util.module_from_spec(specification)
        with patch.dict(sys.modules, {"scan_queue": queue, "requests": Mock()}):
            specification.loader.exec_module(web)
        return web

    def test_fifo_and_config_snapshot(self):
        first = self.enqueue("z-first")
        self.enqueue("a-second")
        self.config.write_text("SCAN_MODE=Gray\n")
        self.assertEqual([job["id"] for job in queue.jobs()], [first.name, "scansnap-pi-scan.a-second"])
        self.assertEqual(json.loads((first / "environment.json").read_text())["SCAN_MODE"], "Color")
        self.assertNotIn("test-secret", (first / "job.json").read_text())
        self.assertEqual((first / "environment.json").stat().st_mode & 0o777, 0o660)

    def test_failure_retains_pages_and_does_not_block_next_document(self):
        first = self.enqueue()
        second = self.enqueue("second")
        with patch.object(queue.subprocess, "Popen") as run:
            run.return_value.wait.return_value = 1
            queue.process_job(queue.jobs()[0])
            run.return_value.wait.return_value = 0
            queue.process_job(queue.jobs()[1])
            self.assertIn("--no-upload", run.call_args.args[0])
        self.assertEqual([job["state"] for job in queue.jobs()], ["error", "done"])
        self.assertTrue((first / "p0001.pnm").exists())
        self.assertFalse((second / "p0001.pnm").exists())
        self.assertFalse((second / "environment.json").exists())

    def test_incomplete_capture_is_not_processed(self):
        directory = self.root / "scansnap-pi-scan.incomplete"
        directory.mkdir()
        (directory / "p0001.pnm").write_bytes(b"partial page")
        self.assertEqual(queue.jobs(), [])

    def test_cleanup_only_removes_successes_past_the_retention_period(self):
        now = 2_000_000_000
        old = now - queue.FINISHED_RETENTION
        for name, state, finished in (
            ("expired", "done", old),
            ("recent", "done", old + 1),
            ("failed", "error", old),
            ("queued", "queued", old),
            ("processing", "processing", old),
            ("unknown-date", "done", None),
        ):
            directory = self.enqueue(name)
            path = directory / "job.json"
            job = json.loads(path.read_text())
            queue.write_json(path, dict(job, state=state, finished_at=finished))
            (directory / "process.log").write_text("Testprotokoll")

        incomplete = self.root / "scansnap-pi-scan.incomplete"
        incomplete.mkdir()
        (incomplete / "p0001.pnm").write_bytes(b"partial page")
        latest_pdf = self.root / "latest.pdf"
        latest_pdf.write_bytes(b"%PDF-mock")
        queue.LOG_FILE.write_text("Allgemeines Scanprotokoll")
        with patch.object(queue.time, "time", return_value=now):
            queue.prune_finished_jobs(queue.jobs())

        self.assertEqual({job["id"].split(".", 1)[1] for job in queue.jobs()},
                         {"recent", "failed", "queued", "processing", "unknown-date"})
        self.assertFalse((self.root / "scansnap-pi-scan.expired").exists())
        self.assertFalse(list(self.root.glob("*.cleanup")))
        self.assertTrue((incomplete / "p0001.pnm").is_file())
        self.assertTrue(latest_pdf.is_file())
        self.assertTrue(queue.LOG_FILE.is_file())

    def test_cleanup_resumes_after_an_interruption(self):
        directory = self.root / "scansnap-pi-scan.interrupted.cleanup"
        directory.mkdir()
        (directory / "process.log").write_text("Altes Protokoll")
        queue.prune_finished_jobs(queue.jobs())
        self.assertFalse(directory.exists())

    def test_recovered_processing_job_finishes_without_upload_for_test(self):
        directory = self.enqueue()
        job = queue.jobs()[0]
        job["state"] = "processing"
        queue.write_json(directory / "job.json", job)
        with patch.object(queue.subprocess, "Popen") as run:
            run.return_value.wait.return_value = 0
            queue.process_job(queue.jobs()[0])
            self.assertIn("--no-upload", run.call_args.args[0])
        self.assertEqual(queue.jobs()[0]["state"], "done")

    def test_upload_job_uses_saved_settings(self):
        self.enqueue(kind="upload")
        with patch.object(queue.subprocess, "Popen") as run:
            run.return_value.wait.return_value = 0
            queue.process_job(queue.jobs()[0])
            self.assertNotIn("--no-upload", run.call_args.args[0])
            self.assertEqual(run.call_args.kwargs["env"]["NEXTCLOUD_APP_PASSWORD"], "test-secret")
            self.assertNotIn("LLM_URL", run.call_args.kwargs["env"])

    def test_timeout_kills_entire_processor_group_and_keeps_pages(self):
        directory = self.enqueue()
        with patch.object(queue.subprocess, "Popen") as run, patch.object(queue.os, "killpg") as kill:
            run.return_value.pid = 12345
            run.return_value.wait.side_effect = [queue.subprocess.TimeoutExpired("processor", 1800), -9]
            queue.process_job(queue.jobs()[0])
            kill.assert_called_once_with(12345, queue.signal.SIGKILL)
        self.assertEqual(queue.jobs()[0]["state"], "error")
        self.assertTrue((directory / "p0001.pnm").exists())

    def test_real_test_processor_produces_local_output(self):
        directory = self.enqueue()
        (self.root / "process.py").write_text(
            "import sys\nfrom pathlib import Path\n"
            "assert '--no-upload' in sys.argv\n"
            "assert list(Path(sys.argv[1]).glob('*.pnm'))\n"
            "Path(sys.argv[-1]).write_bytes(b'%PDF-mock')\n"
        )
        queue.process_job(queue.jobs()[0])
        self.assertEqual(queue.jobs()[0]["state"], "done")
        self.assertEqual((self.root / "latest.pdf").read_bytes(), b"%PDF-mock")
        self.assertFalse((directory / "p0001.pnm").exists())

    def test_worker_rejects_second_processor(self):
        with (self.root / "worker.lock").open("a") as lock:
            queue.fcntl.flock(lock, queue.fcntl.LOCK_EX | queue.fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                queue.worker()

    def test_web_allows_next_capture_while_previous_document_is_processing(self):
        web = self.load_web()
        web._job.update(state="queued", queue_id="previous-document")
        with patch.object(web, "scan_lock_busy", return_value=False), patch.object(web.threading, "Thread"):
            result = web.start_scan("test")
        self.assertEqual(result["state"], "running")
        self.assertIsNone(result["queue_id"])
        with patch.object(web, "scan_lock_busy", return_value=True):
            with self.assertRaises(RuntimeError):
                web.start_scan("test")

    def test_web_server_starts_with_tls_and_notifies_systemd(self):
        web = self.load_web()
        server = Mock()
        tls = Mock()
        with patch.object(web, "WEB_PASSWORD", "test-password"), \
             patch.object(web, "WebServer", return_value=nullcontext(server)) as create_server, \
             patch.object(web.ssl, "SSLContext", return_value=tls) as create_context, \
             patch("builtins.print"):
            web.main()

        create_context.assert_called_once_with(web.ssl.PROTOCOL_TLS_SERVER)
        self.assertEqual(tls.minimum_version, web.ssl.TLSVersion.TLSv1_2)
        tls.load_cert_chain.assert_called_once_with(web.TLS_CERT, web.TLS_KEY)
        create_server.assert_called_once_with((web.HOST, web.PORT), tls)
        server.notify_systemd.assert_called_once_with(b"READY=1")
        server.serve_forever.assert_called_once_with()

    def test_web_serves_apple_touch_icon(self):
        web = self.load_web()
        icon = MODULE.parent.parent / "ui" / "apple-touch-icon.png"
        handler = web.Handler.__new__(web.Handler)
        handler.path = "/apple-touch-icon.png"
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()

        with patch.object(web, "APPLE_TOUCH_ICON_FILE", icon):
            handler.do_GET()

        handler.send_response.assert_called_once_with(200)
        handler.send_header.assert_any_call("Content-Type", "image/png")
        self.assertEqual(handler.wfile.getvalue(), icon.read_bytes())

    def test_web_reports_processing_and_preserves_pending_history(self):
        web = self.load_web()
        self.enqueue()
        job = queue.jobs()[0]
        job["state"] = "processing"
        web._job.update(state="queued", queue_id=job["id"])
        entries = [job] + [dict(id=str(index), state="done", created_at=job["created_at"] + index + 1)
                           for index in range(110)]
        with patch.object(queue, "jobs", return_value=entries):
            self.assertEqual(web.job_snapshot()["phase"], "processing")
            visible = web.queue_snapshot()
        self.assertEqual(len(visible), 101)
        self.assertEqual(visible[0]["id"], job["id"])
        self.assertNotIn("output", visible[0])

    def test_web_does_not_report_removed_job_as_queued(self):
        web = self.load_web()
        web._job.update(state="queued", queue_id="scansnap-pi-scan.removed")
        self.assertEqual(web.job_snapshot()["state"], "expired")

    def test_saved_settings_do_not_change_captured_document(self):
        web = self.load_web()
        directory = self.enqueue()
        web.save_config(web.validate_config({"scan_mode": "Gray"}, web.read_config()))
        self.assertEqual(web.public_config()["scan_mode"], "Gray")
        self.assertEqual(json.loads((directory / "environment.json").read_text())["SCAN_MODE"], "Color")

    def test_capture_handoff_is_queued_not_already_processed(self):
        web = self.load_web()
        web._job.update(id="capture", state="running", queue_id=None)
        with patch.object(web.subprocess, "Popen") as launch:
            launch.return_value.stdout = io.StringIO("Scanned page 1\nAuftrag eingereiht: scansnap-pi-scan.first\n")
            launch.return_value.wait.return_value = 0
            web.run_scan("capture", "test")
        self.assertEqual(web._job["state"], "queued")
        self.assertEqual(web._job["queue_id"], "scansnap-pi-scan.first")
        self.assertIsNone(web._job["finished_at"])

    def test_web_uses_central_release_version(self):
        version = (MODULE.parent.parent / "VERSION").read_text(encoding="ascii").strip()
        with patch.dict(os.environ, {"SCANSNAP_ROOT": str(MODULE.parent.parent)}):
            web = self.load_web()
        self.assertEqual(web.APP_VERSION, version)
        self.assertEqual(web.Handler.server_version, "ScanSnapPi/" + version)


if __name__ == "__main__":
    unittest.main()
