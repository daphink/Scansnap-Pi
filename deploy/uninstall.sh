#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
source deploy/docker-common.sh

confirm=yes
purge_data=no
purge_packages=no
for arg in "$@"; do
  case "$arg" in
    --yes|-y) confirm=no ;;
    --purge-data) purge_data=yes ;;
    --purge-packages) purge_packages=yes ;;
    -h|--help) echo "Usage: sudo bash deploy/uninstall.sh [--yes] [--purge-data] [--purge-packages]"; exit 0 ;;
    *) fail "Unknown option: $arg" ;;
  esac
done
lock_deployment
[ -d "$host" ] || fail "No managed Docker installation found."
if [ -f "$data/scan.lock" ]; then lock_scanner; elif [ -e "$current" ]; then fail "Scan lock is missing."; fi
echo "This stops and removes the ScanSnap container and restores the previous host USB rule."
if [ "$purge_data" = yes ]; then echo "Credentials, queued documents, scan history and test PDF will be deleted."
else echo "Credentials, queue, scan history and test PDF are kept."; fi
if [ "$confirm" = yes ]; then
  read -r -p "Continue? [y/N] " answer
  [[ "$answer" =~ ^[yY]([eE][sS])?$ ]] || exit 0
fi

packages=()
if [ "$purge_packages" = yes ]; then
  for package in docker.io docker-cli docker-compose; do
    if [ -e "$host/added-$package" ] && dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null | grep -qx installed; then
      packages+=("$package")
    fi
  done
  if (( ${#packages[@]} )); then
    simulation=$(LC_ALL=C apt-get -s -o APT::Get::AutomaticRemove=false purge "${packages[@]}")
    while read -r package; do
      case " ${packages[*]} " in
        *" ${package%%:*} "*) ;;
        *) fail "Package removal would also remove $package. Keep Docker packages on this host." ;;
      esac
    done < <(awk '$1 == "Purg" || $1 == "Remv" {print $2}' <<< "$simulation")
  fi
fi

# Operate on the Compose project's own scanner service. The engine and its
# socket can be restored to their previous state only if no other container uses them.
foreign=yes
if docker info >/dev/null 2>&1; then
  foreign=no
  managed=""
  for dir in "$pending" "$current"; do
    if [ -f "$dir/.env" ]; then managed+="$(run_compose "$dir" ps --all -q scansnap)"$'\n'; fi
  done
  all=$(docker ps -aq --no-trunc)
  for cid in $all; do
    if ! grep -Fxq "$cid" <<< "$managed"; then foreign=yes; break; fi
  done
fi
if (( ${#packages[@]} )) && [ "$foreign" = yes ]; then
  fail "Cannot verify exclusive Docker use. Keep Docker packages on this host."
fi
if [ -f "$pending/.env" ]; then run_compose "$pending" down; fi
if [ -f "$current/.env" ]; then run_compose "$current" down; fi
rm -f "$pending" "$current"

for record in "$state"/releases/*/.env; do
  [ -f "$record" ] || continue
  dir=${record%/.env}
  image="scansnap-pi:${dir##*/}"
  if grep -Fxq "SCANSNAP_IMAGE=$image" "$record" && docker image inspect "$image" >/dev/null 2>&1; then
    docker image rm "$image" || echo "Retaining image in use: $image" >&2
  fi
  rm -f "$dir/.env" "$dir/compose.yaml"
  # Some old releases also contain a user backup. Keep those directories.
  rmdir "$dir" 2>/dev/null || true
done
if [ -d "$host/udev-before" ]; then
  if [ -e "$host/udev-before/rule" ] || [ -L "$host/udev-before/rule" ]; then
    cp -a --remove-destination "$host/udev-before/rule" "$rule"
  else
    rm -f "$rule"
  fi
  apply_udev
  rm -rf "$host/udev-before"
fi
if [ "$purge_data" = yes ]; then
  rm -f /etc/scansnap/{config.env,web.env} /etc/scansnap/tls/{web.key,web.crt}
  rm -f "$data"/{scan.lock,scan.pid,scan.log} "$data/test/latest.pdf" "$data/queue/worker.lock"
  rm -rf "$data"/queue/scansnap-pi-scan.*
  for dir in /etc/scansnap/tls /etc/scansnap "$data/test" "$data/queue" "$data"; do
    rmdir "$dir" 2>/dev/null || true
  done
  rm -f "$state/identities.env"
  if [ -f "$host/created-scanner-group" ] && getent group scanner >/dev/null; then
    group=$(getent group scanner)
    if [ -z "${group##*:}" ] && ! getent passwd | awk -F: -v gid="$(cut -d: -f3 <<< "$group")" '$4 == gid { used=1 } END { exit !used }'; then
      groupdel scanner
      rm -f "$host/created-scanner-group"
    fi
  fi
fi
if [ "$foreign" = no ]; then
  # Stop the socket first so subsequent activation cannot restart the service.
  for unit in docker.socket docker.service; do
    if [ -e "$host/$unit.enabled-by-installer" ]; then
      systemctl disable "$unit"
      rm -f "$host/$unit.enabled-by-installer"
    fi
    if [ -e "$host/$unit.started-by-installer" ]; then
      systemctl stop "$unit"
      rm -f "$host/$unit.started-by-installer"
    fi
  done
fi
if (( ${#packages[@]} )); then
  apt-get -o APT::Get::AutomaticRemove=false purge -y "${packages[@]}"
  for package in "${packages[@]}"; do rm -f "$host/added-$package"; done
fi
echo "ScanSnap container removed."
