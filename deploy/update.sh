#!/bin/bash
# Run from the local checkout on the Mac.
set -euo pipefail
cd "$(dirname "$0")/.."

mode='--update --build'
case "$#:${1:-}" in
  0:) ;;
  1:--check) mode=--check ;;
  1:--help|1:-h) echo "Usage: bash deploy/update.sh [--check]"; exit 0 ;;
  *) echo "Usage: bash deploy/update.sh [--check]" >&2; exit 2 ;;
esac
archive=$(mktemp)
trap 'rm -f "$archive"' EXIT
git ls-files --cached -z -- LICENSE VERSION requirements.txt deploy scansnap ui Dockerfile .dockerignore compose.yaml docker |
  while IFS= read -r -d '' file; do
    if [ -f "$file" ]; then printf '%s\0' "$file"; fi
  done | COPYFILE_DISABLE=1 tar --format=ustar -czf "$archive" --null -T -

echo "Connecting to the Docker installation on scansnap-pi …"
ssh -T -o BatchMode=yes scansnap-pi "
  set -eu
  sudo -n true
  staging=\$(mktemp -d)
  trap 'rm -rf \"\$staging\"' EXIT
  tar -xzf - -C \"\$staging\"
  cd \"\$staging\"
  sudo -n bash deploy/install.sh $mode
" < "$archive"
