#!/bin/bash
# Aus der lokalen Arbeitskopie auf dem Mac ausführen.
set -euo pipefail
cd "$(dirname "$0")/.."

usage() {
  echo "Verwendung: bash deploy/update.sh [--check]"
  echo "Aktualisiert den Pi über den SSH-Alias scansnap-pi. --check prüft nur die Bereitschaft."
}
mode=--update
case "$#:${1:-}" in
  0:) ;;
  1:--check) mode=--check ;;
  1:--help|1:-h) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
esac

# Dateinamen aus dem Index, Inhalte aus der aktuellen Arbeitskopie.
archive=$(mktemp)
trap 'rm -f "$archive"' EXIT
git ls-files -z -- VERSION requirements.txt deploy scansnap ui |
  COPYFILE_DISABLE=1 tar --format=ustar -czf "$archive" --null -T -

echo "Prüfe Installation auf scansnap-pi …"
ssh -T -o BatchMode=yes scansnap-pi "
  set -eu
  sudo -n true
  staging=\$(mktemp -d)
  trap 'rm -rf \"\$staging\"' EXIT
  tar -xzf - -C \"\$staging\"
  cd \"\$staging\"
  sudo -n bash deploy/install.sh $mode
" < "$archive"
