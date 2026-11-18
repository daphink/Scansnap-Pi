#!/bin/bash
set -euo pipefail

PURGE_PACKAGES=no
ASSUME_YES=no
for arg in "$@"; do
  case "$arg" in
    --purge-packages) PURGE_PACKAGES=yes ;;
    --yes|-y) ASSUME_YES=yes ;;
    --help|-h)
      echo "Usage: sudo deploy/uninstall.sh [--purge-packages] [--yes]"
      exit 0
      ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

if [ "$EUID" -ne 0 ]; then
  echo "Bitte mit sudo ausführen." >&2
  exit 1
fi

cat <<'EOF'
This removes ScanSnap Pi services, application files, saved credentials,
local test scans, and the dedicated service account when it was created here.
Original scanbd configuration and service state are restored when backups exist.
EOF
if [ "$PURGE_PACKAGES" = yes ]; then
  echo "Packages newly installed by setup will also be purged where possible."
else
  echo "System packages are kept because they may be used by other applications."
fi

if [ "$ASSUME_YES" != yes ]; then
  read -r -p "Continue? [y/N] " answer
  case "$answer" in
    y|Y|yes|YES) ;;
    *) echo "Abgebrochen."; exit 0 ;;
  esac
fi

STATE_DIR=/var/lib/scansnap-install
read_state() {
  if [ -f "$STATE_DIR/$1" ]; then cat "$STATE_DIR/$1"; else printf '%s' "$2"; fi
}

SCANBD_ENABLED="$(read_state scanbd-enabled unknown)"
SCANBD_ACTIVE="$(read_state scanbd-active unknown)"
INETD_ENABLED="$(read_state inetd-enabled unknown)"
INETD_ACTIVE="$(read_state inetd-active unknown)"
SCAN_USER_EXISTED="$(read_state scansnap-user-existed unknown)"
SCAN_GROUP_EXISTED="$(read_state scansnap-group-existed unknown)"
SCANNER_GROUP_EXISTED="$(read_state scanner-group-existed unknown)"
SCANSNAP_WAS_IN_SCANNER="$(read_state scansnap-was-in-scanner-group unknown)"
SCANBD_SANE_DIR_EXISTED="$(read_state scanbd-sane-dir-existed unknown)"
NEW_PACKAGES=()
if [ -f "$STATE_DIR/new-packages" ]; then
  mapfile -t NEW_PACKAGES < "$STATE_DIR/new-packages"
fi

if [ "$SCAN_USER_EXISTED" = unknown ]; then
  user_entry="$(getent passwd scansnap || true)"
  if [ -n "$user_entry" ] && [ "$(printf '%s' "$user_entry" | cut -d: -f6)" = /var/lib/scansnap ] \
    && [ "$(printf '%s' "$user_entry" | cut -d: -f7)" = /usr/sbin/nologin ]; then
    SCAN_USER_EXISTED=no
  fi
fi

systemctl disable --now scansnap-web.service >/dev/null 2>&1 || true
systemctl disable --now scansnap-worker.service >/dev/null 2>&1 || true
systemctl stop scanbd.service >/dev/null 2>&1 || true
if [ "$INETD_ENABLED" != unknown ] || [ "$INETD_ACTIVE" != unknown ]; then
  systemctl stop inetd.service >/dev/null 2>&1 || true
fi
rm -f /etc/systemd/system/scansnap-web.service
rm -f /etc/systemd/system/scansnap-worker.service
systemctl daemon-reload

restore_config() {
  local target="$1" name="$2"
  rm -f "$target"
  if [ -f "$STATE_DIR/$name.recorded" ]; then
    if [ -e "$STATE_DIR/$name.present" ]; then
      install -d "$(dirname "$target")"
      cp -a "$STATE_DIR/$name" "$target"
    fi
  elif [ "${3:-no}" = yes ]; then
    rm -f "$target"
  fi
}

restore_config /etc/scanbd/scanbd.conf scanbd.conf yes
restore_config /usr/local/sbin/scansnap-reset scansnap-reset-helper yes
restore_config /etc/sudoers.d/scansnap-reset scansnap-reset-sudoers yes
restore_config /etc/scanbd/dll.conf scanbd-dll.conf
restore_config /etc/scanbd/sane.d/dll.conf sane-dll.conf yes
restore_config /etc/scanbd/sane.d/fujitsu.conf fujitsu.conf
restore_config /etc/sane.d/dll.conf sane-global-dll.conf
restore_config /etc/sane.d/net.conf sane-net.conf
restore_config /etc/inetd.conf inetd.conf
restore_config /etc/udev/rules.d/99-scansnap-iX500.rules udev-iX500.rules
if [ "$SCANBD_SANE_DIR_EXISTED" = no ]; then
  rmdir /etc/scanbd/sane.d 2>/dev/null || true
fi
udevadm control --reload-rules 2>/dev/null || true
udevadm trigger --subsystem-match=usb --attr-match=idVendor=04c5 --attr-match=idProduct=132b 2>/dev/null || true

rm -rf /opt/scansnap
rm -rf /var/tmp/scansnap-pi-scan.*
rm -rf /var/lib/scansnap/queue
if [ -f "$STATE_DIR/tls-certificate-generated" ]; then
  rm -f /etc/scansnap/tls/web.crt /etc/scansnap/tls/web.key
  rmdir /etc/scansnap/tls 2>/dev/null || true
fi
rm -f /etc/scansnap/config.env /etc/scansnap/web.env
rmdir /etc/scansnap 2>/dev/null || true
if [ "$SCAN_USER_EXISTED" = no ]; then
  userdel scansnap 2>/dev/null || true
  rm -rf /var/lib/scansnap
elif [ "$SCAN_USER_EXISTED" = yes ]; then
  rm -f /var/lib/scansnap/scan.lock
  rm -rf /var/lib/scansnap/test
  rmdir /var/lib/scansnap 2>/dev/null || true
  if [ "$SCANSNAP_WAS_IN_SCANNER" = no ]; then
    gpasswd -d scansnap scanner >/dev/null 2>&1 || true
  fi
else
  rm -f /var/lib/scansnap/scan.lock
  rm -rf /var/lib/scansnap/test
  rmdir /var/lib/scansnap 2>/dev/null || true
fi

if [ "$SCAN_GROUP_EXISTED" = no ]; then
  groupdel scansnap 2>/dev/null || true
fi
if [ "$SCANNER_GROUP_EXISTED" = no ]; then
  scanner_group="$(getent group scanner || true)"
  scanner_gid="$(printf '%s' "$scanner_group" | cut -d: -f3)"
  scanner_members="$(printf '%s' "$scanner_group" | cut -d: -f4)"
  if [ -n "$scanner_gid" ] && [ -z "$scanner_members" ] \
    && ! getent passwd | awk -F: -v gid="$scanner_gid" '$4 == gid { found=1 } END { exit !found }'; then
    groupdel scanner 2>/dev/null || true
  fi
fi

if [ "$SCANBD_ENABLED" = yes ]; then
  systemctl enable scanbd.service >/dev/null 2>&1 || true
elif [ "$SCANBD_ENABLED" = no ] || [ "$SCANBD_ENABLED" = unknown ]; then
  systemctl disable scanbd.service >/dev/null 2>&1 || true
fi
if [ "$SCANBD_ACTIVE" = yes ]; then
  systemctl start scanbd.service >/dev/null 2>&1 || true
else
  systemctl stop scanbd.service >/dev/null 2>&1 || true
fi
if [ "$INETD_ENABLED" = yes ]; then
  systemctl enable inetd.service >/dev/null 2>&1 || true
elif [ "$INETD_ENABLED" = no ]; then
  systemctl disable inetd.service >/dev/null 2>&1 || true
fi
if [ "$INETD_ACTIVE" = yes ]; then
  systemctl start inetd.service >/dev/null 2>&1 || true
elif [ "$INETD_ACTIVE" = no ]; then
  systemctl stop inetd.service >/dev/null 2>&1 || true
fi

if [ "$PURGE_PACKAGES" = yes ]; then
  if [ "${#NEW_PACKAGES[@]}" -gt 0 ]; then
    apt-get purge -y "${NEW_PACKAGES[@]}"
  else
    echo "Keine zuvor nicht installierten Paketnamen erfasst; keine Pakete entfernt."
  fi
fi

rm -rf "$STATE_DIR"
echo "ScanSnap Pi wurde entfernt."
