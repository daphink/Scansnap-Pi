import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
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
        self.config.write_text("SCAN_MODE=Color\nSCAN_STORAGE_LEVEL=compact\nNEXTCLOUD_APP_PASSWORD='test-secret'\n")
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
        self.config.write_text("SCAN_MODE=Gray\nSCAN_STORAGE_LEVEL=maximum\n")
        self.assertEqual([job["id"] for job in queue.jobs()], [first.name, "scansnap-pi-scan.a-second"])
        saved = json.loads((first / "environment.json").read_text())
        self.assertEqual((saved["SCAN_MODE"], saved["SCAN_STORAGE_LEVEL"]), ("Color", "compact"))
        self.assertNotIn("test-secret", (first / "job.json").read_text())
        self.assertEqual((first / "environment.json").stat().st_mode & 0o777, 0o660)

    def test_keep_raw_scans_stores_test_scan_pages_outside_the_queue(self):
        raw = self.root / "raw"
        replacement = patch.object(queue, "RAW_DIR", raw)
        replacement.start()
        self.addCleanup(replacement.stop)
        self.config.write_text("SCAN_MODE=Auto\nSCAN_KEEP_RAW=1\nNEXTCLOUD_APP_PASSWORD='test-secret'\n")
        self.enqueue("upload", kind="upload")
        self.assertFalse(raw.exists(), "Normal scans must not keep raw pages")

        test = self.enqueue("test", kind="test")
        (kept,) = raw.iterdir()
        self.assertEqual((kept / "p0001.pnm").read_bytes(), b"mock page")
        settings = json.loads((kept / "settings.json").read_text())
        self.assertEqual(settings["SCAN_MODE"], "Auto")
        self.assertNotIn("test-secret", (kept / "settings.json").read_text())
        with patch.object(queue.subprocess, "Popen") as run:
            run.return_value.wait.return_value = 0
            queue.process_job(next(job for job in queue.jobs() if job["id"] == test.name))
        queue.write_json(test / "job.json", dict(queue.jobs()[-1], finished_at=1))
        queue.prune_finished_jobs(queue.jobs())
        self.assertFalse(test.exists())
        self.assertEqual((kept / "p0001.pnm").read_bytes(), b"mock page")

        self.config.write_text("SCAN_MODE=Auto\nSCAN_KEEP_RAW=0\n")
        self.enqueue("second-test", kind="test")
        self.assertEqual(len(list(raw.iterdir())), 1)

    def test_update_readiness_tracks_worker_states(self):
        directory = self.enqueue()
        job = queue.jobs()[0]
        for state, expected in (("queued", 75), ("processing", 75), ("done", 0), ("error", 0)):
            with self.subTest(state=state):
                queue.write_json(directory / "job.json", dict(job, state=state))
                result = subprocess.run(
                    [sys.executable, "-I", str(MODULE), "check-idle"],
                    env=dict(os.environ, SCANSNAP_QUEUE_DIR=str(self.root)),
                    capture_output=True,
                )
                self.assertEqual(result.returncode, expected, result.stderr)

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
            self.assertEqual(run.call_args.kwargs["env"]["SCAN_STORAGE_LEVEL"], "compact")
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

    def test_web_translates_shared_and_legacy_job_messages_per_client(self):
        web = self.load_web()
        directory = self.enqueue()
        job = queue.jobs()[0]
        web._job.update(state="queued", queue_id=job["id"])
        web.LOCALES_DIR = MODULE.parents[1] / "ui/locales"
        page = web.scan_progress("Scanning page 7")["message"]
        for legacy in (False, True):
            if legacy:
                del job["message_key"]
                job["message"] = "Wartet auf Verarbeitung."
                queue.write_json(directory / "job.json", job)
            for language, waiting, scanning in (
                ("pl", "Oczekuje na przetwarzanie.", "Skanowanie strony 7…"),
                ("en", "Waiting for processing.", "Scanning page 7…"),
                ("de", "Wartet auf Verarbeitung.", "Scanne Seite 7 …"),
            ):
                with self.subTest(legacy=legacy, language=language):
                    messages = web.catalog(language)
                    self.assertEqual(web.job_snapshot()["message"].render(messages), waiting)
                    self.assertEqual(web.queue_snapshot()[0]["message"].render(messages), waiting)
                    self.assertEqual(page.render(messages), scanning)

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
        for prefix in ("Job queued:", "Auftrag eingereiht:"):
            with self.subTest(prefix=prefix):
                web._job.update(id="capture", state="running", queue_id=None)
                with patch.object(web.subprocess, "Popen") as launch:
                    launch.return_value.stdout = io.StringIO(f"Scanned page 1\n{prefix} scansnap-pi-scan.first\n")
                    launch.return_value.wait.return_value = 0
                    web.run_scan("capture", "test")
                self.assertEqual(web._job["state"], "queued")
                self.assertEqual(web._job["queue_id"], "scansnap-pi-scan.first")
                self.assertIsNone(web._job["finished_at"])

    def test_capture_without_queue_handoff_reports_error(self):
        web = self.load_web()
        for handoff in ("", "Job queued: \n"):
            with self.subTest(handoff=handoff):
                web._job.update(id="capture", state="running", queue_id=None)
                with patch.object(web.subprocess, "Popen") as launch:
                    launch.return_value.stdout = io.StringIO("Scanned page 1\n" + handoff)
                    launch.return_value.wait.return_value = 0
                    web.run_scan("capture", "test")
                self.assertEqual(web._job["state"], "error")
                self.assertEqual(web._job["message"].key, "job.queueMissing")
                self.assertIsNone(web._job["queue_id"])

    def test_capture_output_preserves_cancellation(self):
        web = self.load_web()
        web._job.update(id="capture", state="cancelled", phase="cancelled", queue_id=None)
        with patch.object(web.subprocess, "Popen") as launch:
            launch.return_value.stdout = io.StringIO("Scanned page 1\nJob queued: scansnap-pi-scan.first\n")
            launch.return_value.wait.return_value = 0
            web.run_scan("capture", "test")
        self.assertEqual(web._job["state"], "cancelled")
        self.assertEqual(web._job["phase"], "cancelled")
        self.assertIsNone(web._job["queue_id"])


if __name__ == "__main__":
    unittest.main()
