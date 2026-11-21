#!/bin/bash
# Called by scanbd when the scanner button is pressed.
set -euo pipefail
umask 0007
set -a
source /etc/scansnap/config.env
set +a

ACTION="${1:-upload}"
if [ "$ACTION" != "upload" ] && [ "$ACTION" != "--test" ]; then
  echo "Usage: $0 [--test]" >&2
  exit 2
fi

exec 9>/var/lib/scansnap/scan.lock
flock -n 9 || { echo "The scanner is already in use." >&2; exit 75; }

SCAN_PID_FILE="/var/lib/scansnap/scan.pid"
PROC_STAT="$(<"/proc/$$/stat")"
PROC_STAT="${PROC_STAT##*) }"
read -r -a PROC_FIELDS <<< "$PROC_STAT"
if [ "${#PROC_FIELDS[@]}" -le 19 ] || ! [[ "${PROC_FIELDS[19]}" =~ ^[0-9]+$ ]]; then
  echo "Could not register the scan process." >&2
  exit 1
fi
PID_TMP="$(mktemp /var/lib/scansnap/scan.pid.XXXXXX)"
printf '%s %s\n' "$$" "${PROC_FIELDS[19]}" > "$PID_TMP"
chmod 660 "$PID_TMP"
mv -f "$PID_TMP" "$SCAN_PID_FILE"

LOG_FILE="/var/lib/scansnap/scan.log"
if [ -f "$LOG_FILE" ] && [ "$(stat -c '%s' "$LOG_FILE")" -gt 1048576 ]; then
  LOG_TMP="$(mktemp /var/lib/scansnap/scan.log.XXXXXX)"
  tail -n 500 "$LOG_FILE" > "$LOG_TMP"
  chmod 660 "$LOG_TMP"
  mv "$LOG_TMP" "$LOG_FILE"
elif [ ! -e "$LOG_FILE" ]; then
  touch "$LOG_FILE"
  chmod 660 "$LOG_FILE"
fi
exec > >(/usr/bin/python3 -u -c '
import sys
import time

with open(sys.argv[1], "a", encoding="utf-8", buffering=1) as log:
    for raw in sys.stdin:
        line = raw.rstrip("\r\n")
        if not line:
            continue
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        log.write(f"[{timestamp}] {line}\n")
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
' "$LOG_FILE") 2>&1
printf 'Job started: action=%s, source=%s, profile=%s, resolution=%s dpi\n' \
  "$ACTION" "${SCAN_SOURCE:-ADF Duplex}" "${SCAN_MODE:-Color}" "${SCAN_RESOLUTION:-300}"

DEVICE="${SCANBD_DEVICE:-}"
DEVICE_ARGS=()
if [ -n "$DEVICE" ]; then DEVICE_ARGS=(-d "$DEVICE"); fi
TEST_PDF="${SCANSNAP_TEST_PDF:-/var/lib/scansnap/test/latest.pdf}"
if [ "$ACTION" = "--test" ]; then
  mkdir -p "$(dirname "$TEST_PDF")"
  rm -f "$TEST_PDF"
fi
PROFILE_ARGS=()
DEVICE_MODE="${SCAN_MODE:-Color}"
if [ "$DEVICE_MODE" = "Auto" ]; then
  DEVICE_MODE="Color"
fi
if [ "$DEVICE_MODE" = "Color" ]; then
  PROFILE_ARGS=(--bgcolor White)
  if [ "${SCAN_SMOOTH_BACKGROUND:-${SCAN_REMOVE_BACKGROUND:-1}}" = "1" ]; then
    PROFILE_ARGS+=(--emphasis -32)
  fi
elif [ "$DEVICE_MODE" = "Lineart" ]; then
  PROFILE_ARGS=(--threshold 150)
fi
AUTO_PAPER_ARGS=()
if [ "${SCAN_AUTO_PAPER:-1}" = "1" ]; then
  AUTO_PAPER_ARGS=(--swcrop --ald)
fi
DIR="$(mktemp -d /var/lib/scansnap/queue/scansnap-pi-scan.XXXXXX)"
chmod 2770 "$DIR"
trap 'if [ -z "$(find "$DIR" -name "*.pnm" -print -quit)" ] && [ ! -f "$DIR/job.json" ]; then rm -rf "$DIR"; fi' EXIT

LC_ALL=C.UTF-8 LANGUAGE=C scanimage "${DEVICE_ARGS[@]}" --source "${SCAN_SOURCE:-ADF Duplex}" --mode "$DEVICE_MODE" "${PROFILE_ARGS[@]}" "${AUTO_PAPER_ARGS[@]}" \
  --resolution "${SCAN_RESOLUTION:-300}" --page-width "${SCAN_PAGE_WIDTH:-210}" \
  --page-height "${SCAN_PAGE_HEIGHT:-297}" --batch="$DIR/p%04d.pnm" --format=pnm \
  || [ -n "$(ls -A "$DIR")" ]  # Keep captured pages when the feeder runs out of paper.

if [ "$ACTION" = "--test" ]; then
  /opt/scansnap/venv/bin/python /opt/scansnap/scan_queue.py enqueue "$DIR" --kind test --output "$TEST_PDF"
else
  /opt/scansnap/venv/bin/python /opt/scansnap/scan_queue.py enqueue "$DIR"
fi
