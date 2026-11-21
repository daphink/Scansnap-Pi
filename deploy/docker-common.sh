# Shared host-side operations. Source from scripts running as root on Debian.
state=/var/lib/scansnap-install/docker
host=$state/host
current=$state/current
pending=$state/pending
data=/var/lib/scansnap
rule=/etc/udev/rules.d/99-scansnap-iX500.rules
fail() { echo "$*" >&2; exit 1; }

lock_deployment() {
  [ "$EUID" = 0 ] || fail "Run this command with sudo."
  exec 8>/run/lock/scansnap-pi-install.lock
  flock -n 8 || { echo "Another deployment is in progress." >&2; exit 75; }
}

lock_scanner() {
  exec 9<"$data/scan.lock"
  flock -n 9 || { echo "A scan or deployment is in progress." >&2; exit 75; }
  if [ -d "$data/queue" ]; then
    local owner group
    owner=$(stat -c %u "$data")
    group=$(stat -c %g "$data")
    setpriv --reuid="$owner" --regid="$group" --clear-groups \
      /usr/bin/python3 -I - check-idle < scansnap/scan_queue.py
  fi
}

run_compose() {
  local dir=$1
  shift
  (cd "$dir" && docker compose --env-file .env -p scansnap-pi -f compose.yaml "$@")
}

apply_udev() {
  udevadm control --reload-rules
  udevadm trigger --action=add --subsystem-match=usb --attr-match=idVendor=04c5 --attr-match=idProduct=132b
  udevadm settle --timeout=10
}

set_release() {
  local target=$1 link=$2
  ln -sfnT "$target" "$link.new"
  mv -Tf "$link.new" "$link"
}
