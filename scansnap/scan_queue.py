#!/usr/bin/env python3
"""Durable FIFO for captured documents; only one processor runs at a time."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

QUEUE_DIR = Path(os.environ.get("SCANSNAP_QUEUE_DIR", "/var/lib/scansnap/queue"))
ROOT = Path(os.environ.get("SCANSNAP_ROOT", "/opt/scansnap"))
LOG_FILE = Path(os.environ.get("SCANSNAP_SCAN_LOG", "/var/lib/scansnap/scan.log"))
# Raw test scans kept for comparing processing changes; outside the queue and its cleanup.
RAW_DIR = Path(os.environ.get("SCANSNAP_RAW_DIR", "/var/lib/scansnap/raw"))
# Settings that describe how raw pages were captured; never credentials.
RAW_SETTINGS = ("SCAN_SOURCE", "SCAN_MODE", "SCAN_AUTO_PAPER", "SCAN_RESOLUTION",
                "SCAN_PAGE_WIDTH", "SCAN_PAGE_HEIGHT", "OCR_LANG", "BLANK_STDDEV")
FINISHED_RETENTION = 30 * 24 * 60 * 60
CLEANUP_INTERVAL = 60 * 60
CLEANUP_SUFFIX = ".cleanup"


WORKER_MESSAGES = {
    "worker.waiting": "Waiting for processing.",
    "worker.processing": "OCR and PDF processing in progress.",
    "worker.done": "Processing complete.",
    "worker.failed": "Processing failed. Raw data and the log have been kept.",
    "worker.timeout": "Processing stopped after 30 minutes. Raw data has been kept.",
    "worker.error": "Could not run processing. Raw data has been kept."
}


def job_status(state: str, message_key: str) -> dict:
    return {"state": state, "message_key": message_key, "message": WORKER_MESSAGES[message_key]}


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


def keep_raw_pages(directory: Path, environment: dict[str, str]) -> None:
    """Keep a copy of a test scan's raw pages and capture settings under RAW_DIR."""
    pages = sorted(directory.glob("*.pnm"))
    if not pages:
        return
    target = RAW_DIR / (time.strftime("%Y%m%d-%H%M%S-") + directory.name.rsplit(".", 1)[-1])
    target.mkdir(parents=True)
    for page in pages:
        try:
            os.link(page, target / page.name)  # The queue only unlinks its copy.
        except OSError:
            shutil.copy2(page, target / page.name)
    settings = {key: environment[key] for key in RAW_SETTINGS if key in environment}
    write_json(target / "settings.json", settings)
    print(f"Raw pages kept: {target}", flush=True)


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
    if kind == "test" and environment.get("SCAN_KEEP_RAW") == "1":
        try:
            keep_raw_pages(directory, environment)
        except OSError as exc:
            print(f"Could not keep raw pages: {exc}", file=sys.stderr, flush=True)
    identifier = directory.name
    write_json(directory / "job.json", {
        "id": identifier, "kind": kind,
        "created_at": time.time_ns(), "output": output,
        **job_status("queued", "worker.waiting"),
    })
    return identifier


def jobs() -> list[dict]:
    result = []
    for path in QUEUE_DIR.glob("scansnap-pi-scan.*/job.json"):
        if path.parent.name.endswith(CLEANUP_SUFFIX) or path.parent.is_symlink():
            continue
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (isinstance(job, dict) and job.get("id") == path.parent.name
                and type(job.get("created_at")) is int and isinstance(job.get("state"), str)):
            result.append(job)
    return sorted(result, key=lambda job: job["created_at"])


def prune_finished_jobs(entries: list[dict]) -> None:
    cutoff = time.time() - FINISHED_RETENTION
    for job in entries:
        finished = job.get("finished_at")
        if job["state"] != "done" or type(finished) not in (int, float) or not 0 < finished <= cutoff:
            continue
        directory = QUEUE_DIR / job["id"]
        # Move the job out of the visible queue before deletion so a partial
        # removal can resume even if it already removed job.json.
        try:
            directory.rename(directory.with_name(directory.name + CLEANUP_SUFFIX))
        except OSError as exc:
            print(f"Could not mark job for cleanup: {exc}", file=sys.stderr)

    for directory in QUEUE_DIR.glob(f"scansnap-pi-scan.*{CLEANUP_SUFFIX}"):
        try:
            shutil.rmtree(directory)
        except OSError as exc:
            print(f"Could not remove job directory: {exc}", file=sys.stderr)


def process_job(job: dict) -> None:
    directory = QUEUE_DIR / job["id"]
    job.update(job_status("processing", "worker.processing"))
    write_json(directory / "job.json", job)
    try:
        environment = dict(os.environ)
        environment.update(json.loads((directory / "environment.json").read_text(encoding="utf-8")))
        environment.update(PYTHONUNBUFFERED="1", LC_ALL="C.UTF-8", LANGUAGE="C")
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
        if return_code == 0:
            job.update(job_status("done", "worker.done"))
        else:
            job.update(job_status("error", "worker.failed"))
    except subprocess.TimeoutExpired:
        job.update(job_status("error", "worker.timeout"))
    except Exception:
        job.update(job_status("error", "worker.error"))
    job["finished_at"] = time.time()
    write_json(directory / "job.json", job)
    with LOG_FILE.open("a", encoding="utf-8") as log:
        log.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] Job {job['id']}: {job['message']}\n")
    if job["state"] == "done":
        for page in directory.glob("*.pnm"):
            page.unlink()
        (directory / "environment.json").unlink(missing_ok=True)


def worker() -> None:
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    with (QUEUE_DIR / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        next_cleanup = time.monotonic()
        while True:
            entries = jobs()
            if time.monotonic() >= next_cleanup:
                prune_finished_jobs(entries)
                next_cleanup = time.monotonic() + CLEANUP_INTERVAL
            job = next((job for job in entries if job["state"] in {"queued", "processing"}), None)
            if job is None:
                time.sleep(1)
            else:
                process_job(job)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["enqueue", "worker", "check-idle"])
    parser.add_argument("directory", nargs="?", type=Path)
    parser.add_argument("--kind", choices=["test", "upload"], default="upload")
    parser.add_argument("--output", default="/var/lib/scansnap/test/latest.pdf")
    arguments = parser.parse_args()
    if arguments.action == "worker":
        worker()
    elif arguments.action == "check-idle":
        if any(job["state"] in {"queued", "processing"} for job in jobs()):
            print("Jobs are pending. Retry the update when the queue is idle.", file=sys.stderr)
            sys.exit(75)
    elif arguments.directory is None:
        parser.error("directory is required for enqueue")
    else:
        print("Job queued: " + enqueue(arguments.directory, arguments.kind, arguments.output), flush=True)
