"""Run scanbd with a fresh SANE process when the iX500 USB device changes."""

import fcntl
import grp
import os
from pathlib import Path
import signal
import stat
import subprocess
import time


SCAN_LOCK = "/var/lib/scansnap/scan.lock"


def connected_scanners():
    devices = set()
    for vendor in Path("/sys/bus/usb/devices").glob("*/idVendor"):
        device = vendor.parent
        try:
            if vendor.read_text().strip() != "04c5" or (device / "idProduct").read_text().strip() != "132b":
                continue
            bus = int((device / "busnum").read_text())
            number = int((device / "devnum").read_text())
            node = Path(f"/dev/bus/usb/{bus:03}/{number:03}")
            status = node.stat()
            if (stat.S_ISCHR(status.st_mode) and status.st_gid == grp.getgrnam("scanner").gr_gid
                    and status.st_mode & 0o060 == 0o060):
                devices.add(node)
        except FileNotFoundError:
            continue  # The device was disconnected during enumeration.
    return devices


def start_scanbd():
    return subprocess.Popen(
        ["/usr/sbin/scanbd", "-f", "-c", "/etc/scanbd/scanbd.conf"],
        env={**os.environ, "SANE_CONFIG_DIR": "/etc/scanbd"},
    )


def wait_for_scanbd(scanner):
    deadline = time.monotonic() + 5
    while scanner.poll() is None and time.monotonic() < deadline:
        response = subprocess.run(
            ["dbus-send", "--system", "--print-reply", "--reply-timeout=500",
             "--dest=org.freedesktop.DBus", "/org/freedesktop/DBus",
             "org.freedesktop.DBus.GetConnectionUnixProcessID", "string:de.kmux.scanbd.server"],
            capture_output=True, text=True, timeout=1,
        )
        if response.returncode == 0 and response.stdout.split()[-2:] == ["uint32", str(scanner.pid)]:
            return
        time.sleep(0.1)
    raise RuntimeError("scanbd did not register on D-Bus.")


def stop_scanbd(scanner):
    if scanner.poll() is None:
        scanner.terminate()
        try:
            scanner.wait(timeout=5)
        except subprocess.TimeoutExpired:
            scanner.kill()
            scanner.wait()


def main():
    stopping = False

    def stop(_number, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    previous = connected_scanners()
    scanner = start_scanbd()
    try:
        wait_for_scanbd(scanner)
        while not stopping:
            try:
                status = scanner.wait(timeout=2)
            except subprocess.TimeoutExpired:
                if stopping or connected_scanners() == previous:
                    continue
            else:
                raise RuntimeError(f"scanbd exited with status {status}.")

            with open(SCAN_LOCK, "rb") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                current = connected_scanners()
                if current == previous:
                    continue
                # Reinitializing SANE in the old process can retain stale libusb devices.
                print("iX500 USB devices changed. Restarting scanbd.", flush=True)
                stop_scanbd(scanner)
                scanner = start_scanbd()
                wait_for_scanbd(scanner)
                previous = current
    finally:
        stop_scanbd(scanner)


if __name__ == "__main__":
    main()
