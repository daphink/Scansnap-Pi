#!/bin/bash
# Wird von scanbd beim Druck auf den Scanner-Button aufgerufen.
set -euo pipefail
source /etc/scansnap/config.env

DEVICE="${SCANBD_DEVICE:-}"
[ -z "$DEVICE" ] && DEVICE="$(scanimage -f '%d\n' -L | head -n1)"
DIR="$(mktemp -d /var/tmp/scan.XXXXXX)"
trap 'rm -rf "$DIR"' EXIT

scanimage -d "$DEVICE" --source "ADF Duplex" --mode Color \
  --resolution "${SCAN_RESOLUTION:-300}" --page-width 210 --page-height 297 \
  --batch="$DIR/p%04d.pnm" --format=pnm || [ -n "$(ls -A "$DIR")" ]  # Fehler am Papierende ignorieren

/opt/scansnap/venv/bin/python /opt/scansnap/process.py "$DIR"
