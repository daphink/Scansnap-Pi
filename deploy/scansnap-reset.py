#!/usr/bin/python3
"""Safely cancel the active ScanSnap scan process group."""
from __future__ import annotations

import fcntl
import os
import pwd
import signal
import sys
import time
from pathlib import Path

LOCK_FILE = Path("/var/lib/scansnap/scan.lock")
PID_FILE = Path("/var/lib/scansnap/scan.pid")
SCAN_SCRIPT = "/opt/scansnap/scan.sh"


def process_info(pid: int) -> tuple[int, int, int, int] | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
        fields = stat.rpartition(")")[2].split()
        if len(fields) <= 19:
            return None
        return int(fields[1]), int(fields[2]), int(fields[3]), int(fields[19])
    except (OSError, ValueError):
        return None


def is_scan_leader(pid: int, start_time: int) -> bool:
    info = process_info(pid)
    if info is None:
        return False
    _, process_group, session, actual_start = info
    if process_group != pid or session != pid or actual_start != start_time:
        return False
    try:
        allowed_uids = {pwd.getpwnam(name).pw_uid for name in ("scansnap", "saned")}
        if Path(f"/proc/{pid}").stat().st_uid not in allowed_uids:
            return False
        arguments = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except (KeyError, OSError):
        return False
    return os.fsencode(SCAN_SCRIPT) in arguments


def scan_group_exists(session_id: int) -> bool:
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        info = process_info(int(entry.name))
        if info and info[1] == session_id and info[2] == session_id:
            return True
    return False


def group_holds_lock(session_id: int, lock_stat: os.stat_result) -> bool:
    try:
        allowed_uids = {pwd.getpwnam(name).pw_uid for name in ("scansnap", "saned")}
    except KeyError:
        return False
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        pid = int(entry.name)
        info = process_info(pid)
        if not info or info[1] != session_id or info[2] != session_id:
            continue
        try:
            if entry.stat().st_uid not in allowed_uids:
                continue
            for descriptor in (entry / "fd").iterdir():
                try:
                    opened = descriptor.stat()
                except OSError:
                    continue
                if opened.st_dev == lock_stat.st_dev and opened.st_ino == lock_stat.st_ino:
                    return True
        except OSError:
            continue
    return False


def acquire_lock_if_free(lock_fd: int) -> bool:
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def wait_for_lock(lock_fd: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if acquire_lock_if_free(lock_fd):
            return True
        time.sleep(0.2)
    return acquire_lock_if_free(lock_fd)


def main() -> int:
    if len(sys.argv) != 1:
        print("Dieser Befehl akzeptiert keine Argumente.", file=sys.stderr)
        return 2
    try:
        lock_fd = os.open(LOCK_FILE, os.O_RDWR | os.O_CLOEXEC)
    except OSError:
        print("Scanner-Lock kann nicht geöffnet werden.", file=sys.stderr)
        return 1

    try:
        if acquire_lock_if_free(lock_fd):
            PID_FILE.unlink(missing_ok=True)
            print("Es läuft kein Scan.", file=sys.stderr)
            return 1
        try:
            pid_text, start_text = PID_FILE.read_text(encoding="ascii").split()
            pid, start_time = int(pid_text), int(start_text)
        except (OSError, ValueError):
            print("Aktiver Scan ist nicht sicher identifizierbar; nichts beendet.", file=sys.stderr)
            return 1
        try:
            lock_stat = LOCK_FILE.stat()
        except OSError:
            print("Scanner-Lock kann nicht geprüft werden; nichts beendet.", file=sys.stderr)
            return 1
        if pid <= 1 or not (is_scan_leader(pid, start_time) or group_holds_lock(pid, lock_stat)):
            print("Scanprozess konnte nicht sicher verifiziert werden; nichts beendet.", file=sys.stderr)
            return 1

        try:
            os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        if wait_for_lock(lock_fd, 5):
            PID_FILE.unlink(missing_ok=True)
            print("Scan wurde beendet.")
            return 0

        if scan_group_exists(pid):
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if wait_for_lock(lock_fd, 5):
            PID_FILE.unlink(missing_ok=True)
            print("Hängender Scanprozess wurde beendet.")
            return 0
        print("Scanprozess beendet, aber Scanner-Lock ist weiterhin belegt.", file=sys.stderr)
        return 1
    finally:
        os.close(lock_fd)


if __name__ == "__main__":
    raise SystemExit(main())