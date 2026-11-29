from contextlib import ExitStack
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, call, patch


SPEC = importlib.util.spec_from_file_location(
    "usb_monitor", Path(__file__).resolve().parents[1] / "docker" / "usb-monitor.py",
)
monitor = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(monitor)


class UsbMonitorTests(unittest.TestCase):
    def setUp(self):
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        directory = contexts.enter_context(tempfile.TemporaryDirectory())
        lock = Path(directory) / "scan.lock"
        lock.touch()
        contexts.enter_context(patch.object(monitor, "SCAN_LOCK", lock))
        contexts.enter_context(patch.object(monitor.signal, "signal"))
        self.read_devices = contexts.enter_context(patch.object(monitor, "connected_scanners"))
        self.start_scanbd = contexts.enter_context(patch.object(monitor, "start_scanbd"))
        self.wait_for_scanbd = contexts.enter_context(patch.object(monitor, "wait_for_scanbd"))
        self.stop_scanbd = contexts.enter_context(patch.object(monitor, "stop_scanbd"))

    def test_usb_change_restarts_poller_after_scan_lock_is_free(self):
        old = Mock()
        old.wait.side_effect = [subprocess.TimeoutExpired("scanbd", 2)] * 2
        new = Mock()
        new.wait.return_value = 1
        self.start_scanbd.side_effect = [old, new]
        self.read_devices.side_effect = [{"old"}, {"new"}, {"new"}, {"new"}]

        with patch.object(monitor.fcntl, "flock", side_effect=[BlockingIOError, None]) as lock:
            with self.assertRaisesRegex(RuntimeError, "scanbd exited with status 1"):
                monitor.main()

        self.assertEqual(lock.call_count, 2)
        self.assertEqual(self.wait_for_scanbd.call_args_list, [call(old), call(new)])
        self.assertEqual(self.stop_scanbd.call_args_list, [call(old), call(new)])

    def test_usb_change_that_disappears_before_lock_does_not_restart_poller(self):
        scanner = self.start_scanbd.return_value
        scanner.wait.side_effect = [subprocess.TimeoutExpired("scanbd", 2), 1]
        self.read_devices.side_effect = [{"old"}, {"new"}, {"old"}]

        with self.assertRaisesRegex(RuntimeError, "scanbd exited with status 1"):
            monitor.main()

        self.start_scanbd.assert_called_once()
        self.stop_scanbd.assert_called_once_with(scanner)


if __name__ == "__main__":
    unittest.main()
