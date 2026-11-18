#!/usr/bin/env python3
"""Durable FIFO for captured documents; only one processor runs at a time."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tempfile
import time

QUEUE_DIR = Path(os.environ.get("SCANSNAP_QUEUE_DIR", "/var/lib/scansnap/queue"))
ROOT = Path(os.environ.get("SCANSNAP_ROOT", "/opt/scansnap"))
LOG_FILE = Path(os.environ.get("SCANSNAP_SCAN_LOG", "/var/lib/scansnap/scan.log"))


def write_json(path: Path, data: dict) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=".state-", dir=path.parent)
    try:
        os.fchmod(descriptor, 0o660)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def enqueue(directory: Path, kind: str, output: str) -> str:
    config = Path(os.environ.get("SCANSNAP_CONFIG", "/etc/scansnap/config.env"))
    environment = {}
    for line in config.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#") or "=" not in line:
            continue
        key = line.split("=", 1)[0].strip()
        if key in os.environ:
            environment[key] = os.environ[key]
        else:
            environment[key] = " ".join(shlex.split(line.split("=", 1)[1]))
    write_json(directory / "environment.json", environment)
    for page in directory.glob("*.pnm"):
        with page.open("rb") as stream:
            os.fsync(stream.fileno())
    identifier = directory.name
    write_json(directory / "job.json", {
        "id": identifier, "state": "queued", "kind": kind,
        "created_at": time.time_ns(), "output": output,
        "message": "Wartet auf Verarbeitung.",
    })
    return identifier


def jobs() -> list[dict]:
    result = []
    for path in QUEUE_DIR.glob("scansnap-pi-scan.*/job.json"):
        try:
            result.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return sorted(result, key=lambda job: job["created_at"])


def process_job(job: dict) -> None:
    directory = QUEUE_DIR / job["id"]
    job.update(state="processing", message="OCR und PDF-Verarbeitung laufen.")
    write_json(directory / "job.json", job)
    try:
        environment = dict(os.environ)
        environment.update(json.loads((directory / "environment.json").read_text(encoding="utf-8")))
        environment["PYTHONUNBUFFERED"] = "1"
        command = [sys.executable, str(ROOT / "process.py"), str(directory)]
        if job["kind"] == "test":
            command.extend(["--no-upload", "--output", job["output"]])
        with (directory / "process.log").open("a", encoding="utf-8") as log:
            process = subprocess.Popen(command, env=environment, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                return_code = process.wait(timeout=1800)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
                raise
        job.update(state="done" if return_code == 0 else "error",
                   message="Verarbeitung abgeschlossen." if return_code == 0 else "Verarbeitung fehlgeschlagen; Rohdaten und Protokoll bleiben erhalten.")
    except subprocess.TimeoutExpired:
        job.update(state="error", message="Verarbeitung nach 30 Minuten abgebrochen; Rohdaten bleiben erhalten.")
    except Exception:
        job.update(state="error", message="Verarbeitung konnte nicht ausgefuehrt werden; Rohdaten bleiben erhalten.")
    job["finished_at"] = time.time()
    write_json(directory / "job.json", job)
    with LOG_FILE.open("a", encoding="utf-8") as log:
        log.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] Auftrag {job['id']}: {job['message']}\n")
    if job["state"] == "done":
        for page in directory.glob("*.pnm"):
            page.unlink()
        (directory / "environment.json").unlink(missing_ok=True)


def worker() -> None:
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    with (QUEUE_DIR / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            for job in jobs():
                if job["state"] in {"queued", "processing"}:
                    process_job(job)
            time.sleep(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["enqueue", "worker"])
    parser.add_argument("directory", nargs="?", type=Path)
    parser.add_argument("--kind", choices=["test", "upload"], default="upload")
    parser.add_argument("--output", default="/var/lib/scansnap/test/latest.pdf")
    arguments = parser.parse_args()
    if arguments.action == "worker":
        worker()
    elif arguments.directory is None:
        parser.error("directory is required for enqueue")
    else:
        print("Auftrag eingereiht: " + enqueue(arguments.directory, arguments.kind, arguments.output), flush=True)