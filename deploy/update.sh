#!/bin/bash
# Aus der lokalen Arbeitskopie auf dem Mac ausführen.
set -euo pipefail
cd "$(dirname "$0")/.."

mode=--update
case "$#:${1:-}" in
  0:) ;;
  1:--check) mode=--check ;;
  1:--help|1:-h) echo "Verwendung: bash deploy/update.sh [--check]"; exit 0 ;;
  *) echo "Verwendung: bash deploy/update.sh [--check]" >&2; exit 2 ;;
esac
archive=$(mktemp)
trap 'rm -f "$archive"' EXIT
git ls-files --cached -z -- VERSION requirements.txt deploy scansnap ui Dockerfile .dockerignore compose.yaml docker |
  while IFS= read -r -d '' file; do
    if [ -f "$file" ]; then printf '%s\0' "$file"; fi
  done | COPYFILE_DISABLE=1 tar --format=ustar -czf "$archive" --null -T -

echo "Prüfe Docker-Installation auf scansnap-pi …"
ssh -T -o BatchMode=yes scansnap-pi "
  set -eu
  sudo -n true
  staging=\$(mktemp -d)
  trap 'rm -rf \"\$staging\"' EXIT
  tar -xzf - -C \"\$staging\"
  cd \"\$staging\"
  sudo -n bash deploy/install.sh $mode
" < "$archive"
