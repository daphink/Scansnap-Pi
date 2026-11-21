"""Tell scanbd when the host re-enumerates an iX500 on the mounted USB bus."""

import fcntl
import grp
import os
from pathlib import Path
import signal
import stat
import sys
import time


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


def main():
    scanbd_pid = int(sys.argv[1])
    previous = set()
    while True:
        time.sleep(2)
        current = connected_scanners()
        if current == previous:
            continue
        with open("/var/lib/scansnap/scan.lock", "rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            os.kill(scanbd_pid, signal.SIGHUP)
            previous = current


if __name__ == "__main__":
    main()
