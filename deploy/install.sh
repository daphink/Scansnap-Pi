#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
source deploy/docker-common.sh

mode=install
build_local=no
case "$#:${1:-}:${2:-}" in
  0::) ;;
  1:--update:|1:--check:) mode=$1 ;;
  1:--build:) build_local=yes ;;
  2:--update:--build|2:--build:--update) mode=--update; build_local=yes ;;
  *) echo "Usage: sudo bash deploy/install.sh [--update] [--build] | --check" >&2; exit 2 ;;
esac
lock_deployment
if [ -f "$data/scan.lock" ]; then
  lock_scanner
elif [ -e "$current" ] || [ -d "$data/queue" ]; then
  fail "The existing scan lock is missing."
fi
if [ "$mode" != install ]; then
  [ -f "$current/.env" ] || fail "No managed Docker installation. Run sudo bash deploy/install.sh on the Pi."
fi
if [ "$mode" = --check ]; then
  docker info >/dev/null
  docker compose version >/dev/null
  run_compose "$current" ps
  echo "Docker and Compose are available. Scanner lock and queue are idle."
  exit 0
fi
[ -d /dev/bus/usb ] || fail "The USB device filesystem is missing."
if systemctl is-active --quiet scanbd.service || systemctl is-active --quiet scansnap-web.service ||
    systemctl is-active --quiet scansnap-worker.service; then
  fail "A host scanner service is using this appliance. Stop it before installing the container."
fi

install -d -m 700 "$state" "$host" "$state/releases"
if [ ! -d "$host/docker-before" ]; then
  snapshot=$(mktemp -d "$host/.docker-before.XXXXXX")
  for package in docker.io docker-cli docker-compose; do
    if dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null | grep -qx installed; then
      touch "$snapshot/$package"
    fi
  done
  for unit in docker.service docker.socket; do
    if systemctl is-enabled --quiet "$unit" 2>/dev/null; then touch "$snapshot/$unit.enabled"; fi
    if systemctl is-active --quiet "$unit"; then touch "$snapshot/$unit.active"; fi
  done
  mv -T "$snapshot" "$host/docker-before"
fi
packages=()
if ! command -v dockerd >/dev/null; then packages+=(docker.io); fi
if ! command -v docker >/dev/null; then packages+=(docker-cli); fi
if ! docker compose version >/dev/null 2>&1; then packages+=(docker-compose); fi
if (( ${#packages[@]} )); then
  for package in "${packages[@]}"; do
    if [ ! -e "$host/docker-before/$package" ]; then touch "$host/added-$package"; fi
  done
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${packages[@]}"
fi
systemctl enable --now docker.service
for unit in docker.service docker.socket; do
  if [ ! -e "$host/docker-before/$unit.enabled" ] && systemctl is-enabled --quiet "$unit"; then touch "$host/$unit.enabled-by-installer"; fi
  if [ ! -e "$host/docker-before/$unit.active" ] && systemctl is-active --quiet "$unit"; then touch "$host/$unit.started-by-installer"; fi
done
docker info >/dev/null
docker compose version >/dev/null
if [ "$build_local" = no ]; then
  version=$(<VERSION)
  [[ "$version" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] || fail "Invalid release version in VERSION."
  platform=$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')
  [ "$platform" = linux/arm64 ] || fail "Published ScanSnap Pi images require linux/arm64; this Docker engine is $platform."
fi
if [ ! -e "$current" ] && [ ! -e "$pending" ] &&
    [ -n "$(docker ps -aq --filter label=com.docker.compose.project=scansnap-pi)" ]; then
  fail "An unmanaged Docker Compose project named scansnap-pi already exists."
fi

if [ ! -d "$host/udev-before" ]; then
  snapshot=$(mktemp -d "$host/.udev-before.XXXXXX")
  legacy=/var/lib/scansnap-install/udev-iX500.rules
  if [ -e "$legacy.recorded" ]; then
    if [ -e "$legacy.present" ]; then cp -a "$legacy" "$snapshot/rule"; fi
  elif [ -e "$rule" ] || [ -L "$rule" ]; then
    cp -a "$rule" "$snapshot/rule"
  fi
  mv -T "$snapshot" "$host/udev-before"
fi
if ! getent group scanner >/dev/null; then
  touch "$host/created-scanner-group"
  groupadd scanner
fi
scanner_gid=$(getent group scanner | cut -d: -f3)

# Reuse the numeric identities associated with this persistent configuration.
# Fresh containers have dedicated IDs unassigned to host users or groups.
ids=$state/identities.env
if [ ! -f "$ids" ]; then
  temp=$(mktemp "$state/.identities.XXXXXX")
  if [ -f "$current/.env" ]; then
    for key in SCANSNAP_UID SCANSNAP_GID SANED_UID SANED_GID SCANNER_GID; do
      value=$(sed -n "s/^$key=//p" "$current/.env")
      [[ "$value" =~ ^[1-9][0-9]*$ ]] || fail "Invalid ID mapping in the active release: $key."
      echo "$key=$value" >> "$temp"
    done
  else
    if [ -s /etc/scansnap/config.env ] || [ -d "$data/queue" ]; then
      fail "Existing scan data needs its original Docker identity mapping."
    fi
    id_number=62000
    for name in SCANSNAP SANED; do
      while getent passwd "$id_number" >/dev/null || getent group "$id_number" >/dev/null; do
        ((id_number+=1))
      done
      echo "${name}_UID=$id_number" >> "$temp"
      echo "${name}_GID=$id_number" >> "$temp"
      ((id_number+=1))
    done
    echo "SCANNER_GID=$scanner_gid" >> "$temp"
  fi
  mv -T "$temp" "$ids"
fi
source "$ids"
[ "$SCANNER_GID" = "$scanner_gid" ] || fail "Host scanner group ID differs from the saved identity mapping."
if [ ! -f "$data/scan.lock" ]; then
  install -d -m 2770 -o "$SCANSNAP_UID" -g "$SCANNER_GID" "$data"
  install -m 660 -o "$SCANSNAP_UID" -g "$SCANNER_GID" /dev/null "$data/scan.lock"
  lock_scanner
fi
if [ ! -d /etc/scansnap ]; then install -d -m 750 /etc/scansnap; fi
if ! cmp -s deploy/99-scansnap-iX500.rules "$rule"; then
  install -D -m 644 deploy/99-scansnap-iX500.rules "$rule"
  apply_udev
fi

expect_scanner=no
for vendor in /sys/bus/usb/devices/*/idVendor; do
  [ -r "$vendor" ] || continue
  if [ "$(<"$vendor")" = 04c5 ] && [ "$(<"${vendor%/*}/idProduct")" = 132b ]; then
    expect_scanner=yes
    break
  fi
done

verify_release() {
  local cid health
  cid=$(run_compose "$1" ps -q scansnap) || return 1
  [ -n "$cid" ] || { echo "Container did not start." >&2; return 1; }
  for _ in {1..60}; do
    health=$(docker inspect -f '{{.State.Health.Status}}' "$cid") || return 1
    if [ "$health" = healthy ]; then break; fi
    sleep 2
  done
  [ "$health" = healthy ] || { echo "Web health check failed." >&2; return 1; }
  if [ "$expect_scanner" = yes ]; then
    for _ in {1..3}; do
      if docker exec "$cid" runuser -u scansnap -- timeout 12 scanimage -L | grep -F 'net:localhost:fujitsu:'; then return 0; fi
      sleep 2
    done
    echo "The connected iX500 was not found through the container's scanbm proxy." >&2
    return 1
  fi
}

if [ -L "$pending" ]; then
  echo "Recovering an interrupted deployment …" >&2
  if [ -e "$current" ]; then
    run_compose "$current" up -d --no-build
    verify_release "$current"
  else
    run_compose "$pending" down
  fi
  rm -f "$pending"
fi
if [ "$build_local" = no ]; then
  published_image="docker.io/daphink/scansnap-pi:$version"
  docker pull --platform linux/arm64 "$published_image" || fail "Could not pull $published_image. Use the checkout for a published release, or pass --build to build from source."
  published_id=$(docker image inspect --format '{{.Id}}' "$published_image")
  image_version=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.version"}}' "$published_id")
  [ "$image_version" = "$version" ] || fail "The downloaded image does not report the expected version $version."
fi

release=$(mktemp -d "$state/releases/$(date +%Y%m%d-%H%M%S)-XXXXXX")
image="scansnap-pi:$(basename "$release")"
install -m 600 compose.yaml "$release/compose.yaml"
cp "$ids" "$release/.env"
echo "SCANSNAP_IMAGE=$image" >> "$release/.env"
echo "TLS_HOST=$(hostname)" >> "$release/.env"
run_compose "$release" config --quiet
if [ "$build_local" = yes ]; then
  docker build -t "$image" .
else
  # Keep the exact downloaded image available under the local rollback tag.
  docker image tag "$published_id" "$image"
fi
set_release "$release" "$pending"
recover() {
  local rc=$?
  trap - EXIT
  [ "$rc" -ne 0 ] || return 0
  if [ -e "$current" ]; then
    echo "Switch failed. Restoring previous Docker release …" >&2
    if run_compose "$current" up -d --no-build && verify_release "$current"; then rm -f "$pending"; fi
  elif run_compose "$pending" down; then
    rm -f "$pending"
  fi
  exit "$rc"
}
trap recover EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
run_compose "$release" up -d --no-build
verify_release "$release"
mv -Tf "$pending" "$current"
echo "ScanSnap container is healthy. Active deployment: $current"
