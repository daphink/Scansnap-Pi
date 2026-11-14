#!/bin/bash
# Wird von scanbd beim Druck auf den Scanner-Button aufgerufen.
set -euo pipefail
source /etc/scansnap/config.env

ACTION="${1:-upload}"
if [ "$ACTION" != "upload" ] && [ "$ACTION" != "--test" ]; then
  echo "Verwendung: $0 [--test]" >&2
  exit 2
fi

exec 9>/var/lib/scansnap/scan.lock
flock -n 9 || { echo "Scanner ist bereits in Benutzung." >&2; exit 75; }

DEVICE="${SCANBD_DEVICE:-}"
DEVICE_ARGS=()
if [ -n "$DEVICE" ]; then DEVICE_ARGS=(-d "$DEVICE"); fi
TEST_PDF="${SCANSNAP_TEST_PDF:-/var/lib/scansnap/test/latest.pdf}"
if [ "$ACTION" = "--test" ]; then
  mkdir -p "$(dirname "$TEST_PDF")"
  rm -f "$TEST_PDF"
fi
DIR="$(mktemp -d /var/tmp/scansnap-pi-scan.XXXXXX)"
trap 'rm -rf "$DIR"' EXIT

scanimage "${DEVICE_ARGS[@]}" --source "${SCAN_SOURCE:-ADF Duplex}" --mode "${SCAN_MODE:-Color}" \
  --resolution "${SCAN_RESOLUTION:-300}" --page-width "${SCAN_PAGE_WIDTH:-210}" \
  --page-height "${SCAN_PAGE_HEIGHT:-297}" --batch="$DIR/p%04d.pnm" --format=pnm \
  || [ -n "$(ls -A "$DIR")" ]  # Fehler am Papierende ignorieren

if [ "$ACTION" = "--test" ]; then
  /opt/scansnap/venv/bin/python /opt/scansnap/process.py "$DIR" --no-upload --output "$TEST_PDF"
else
  /opt/scansnap/venv/bin/python /opt/scansnap/process.py "$DIR"
fi
