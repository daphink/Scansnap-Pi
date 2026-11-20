#!/bin/bash
# Auf dem Raspberry Pi (Raspberry Pi OS / Debian) mit sudo ausführen.
set -euo pipefail
cd "$(dirname "$0")/.."

STATE_DIR=/var/lib/scansnap-install
case "${1:-}" in
  ""|--update|--check) ;;
  *) echo "Verwendung: sudo bash deploy/install.sh [--update|--check]" >&2; exit 2 ;;
esac
if [ "$#" -gt 1 ] || [ "$EUID" -ne 0 ]; then
  echo "Verwendung: sudo bash deploy/install.sh [--update|--check]" >&2
  exit 2
fi

SCAN_LOCK=/var/lib/scansnap/scan.lock
if [ -n "${1:-}" ]; then
  if [ ! -f "$STATE_DIR/initialized" ] || [ ! -f "$SCAN_LOCK" ]; then
    echo "Keine vollständige ScanSnap-Installation gefunden. Zuerst deploy/install.sh auf dem Pi ausführen." >&2
    exit 1
  fi
fi
if [ -f "$SCAN_LOCK" ]; then
  exec 9<"$SCAN_LOCK"
  flock -n 9 || { echo "Einzug oder Update läuft. Bitte später erneut starten." >&2; exit 75; }
  runuser -u scansnap -- /usr/bin/python3 -I - check-idle < scansnap/scan_queue.py
fi
if [ "${1:-}" = --check ]; then
  echo "Update möglich. Scanner und Warteschlange sind frei."
  exit 0
fi

PACKAGES=(sane-utils scanbd openbsd-inetd ocrmypdf tesseract-ocr-deu tesseract-ocr-eng poppler-utils python3-venv python3-pip)
install -d -o root -g root -m 700 "$STATE_DIR"

if [ ! -f "$STATE_DIR/initialized" ]; then
  if systemctl is-enabled --quiet scanbd; then echo yes > "$STATE_DIR/scanbd-enabled"; else echo no > "$STATE_DIR/scanbd-enabled"; fi
  if systemctl is-active --quiet scanbd; then echo yes > "$STATE_DIR/scanbd-active"; else echo no > "$STATE_DIR/scanbd-active"; fi
  if systemctl is-enabled --quiet inetd.service; then echo yes > "$STATE_DIR/inetd-enabled"; else echo no > "$STATE_DIR/inetd-enabled"; fi
  if systemctl is-active --quiet inetd.service; then echo yes > "$STATE_DIR/inetd-active"; else echo no > "$STATE_DIR/inetd-active"; fi
  if getent passwd scansnap >/dev/null; then echo yes > "$STATE_DIR/scansnap-user-existed"; else echo no > "$STATE_DIR/scansnap-user-existed"; fi
  if getent group scansnap >/dev/null; then echo yes > "$STATE_DIR/scansnap-group-existed"; else echo no > "$STATE_DIR/scansnap-group-existed"; fi
  if getent passwd scansnap >/dev/null && id -Gn scansnap | tr ' ' '\n' | grep -Fxq scanner; then
    echo yes > "$STATE_DIR/scansnap-was-in-scanner-group"
  else
    echo no > "$STATE_DIR/scansnap-was-in-scanner-group"
  fi
  : > "$STATE_DIR/new-packages"
  touch "$STATE_DIR/initialized"
fi

if [ ! -f "$STATE_DIR/inetd-state-recorded" ]; then
  echo no > "$STATE_DIR/inetd-enabled"
  echo no > "$STATE_DIR/inetd-active"
  touch "$STATE_DIR/inetd-state-recorded"
fi

if [ ! -f "$STATE_DIR/packages-recorded" ]; then
  for package in "${PACKAGES[@]}"; do
    if ! dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null | grep -qx installed; then
      printf '%s\n' "$package" >> "$STATE_DIR/new-packages"
    fi
  done
  touch "$STATE_DIR/packages-recorded"
fi

missing_packages=()
for package in "${PACKAGES[@]}" util-linux; do
  if ! dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null | grep -qx installed; then
    missing_packages+=("$package")
  fi
done
if [ "${#missing_packages[@]}" -gt 0 ]; then
  apt-get update
  apt-get install -y "${missing_packages[@]}"
fi

if [ ! -f "$STATE_DIR/scanner-group-recorded" ]; then
  if getent group scanner >/dev/null; then echo yes > "$STATE_DIR/scanner-group-existed"; else echo no > "$STATE_DIR/scanner-group-existed"; fi
  touch "$STATE_DIR/scanner-group-recorded"
fi

backup_config() {
  local path="$1" name="$2"
  if [ ! -f "$STATE_DIR/$name.recorded" ]; then
    if [ -e "$path" ] || [ -L "$path" ]; then
      cp -a "$path" "$STATE_DIR/$name"
      touch "$STATE_DIR/$name.present"
    fi
    touch "$STATE_DIR/$name.recorded"
  fi
}

getent group scanner >/dev/null || groupadd --system scanner
getent group scansnap >/dev/null || groupadd --system scansnap
if getent passwd scansnap >/dev/null; then
  usermod -aG scanner scansnap
else
  useradd --system --gid scansnap --groups scanner --home-dir /var/lib/scansnap \
    --no-create-home --shell /usr/sbin/nologin scansnap
fi

install -d -m 755 /opt/scansnap
install -d -o scansnap -g scanner -m 2750 /etc/scansnap
install -d -o scansnap -g scanner -m 2770 /var/lib/scansnap /var/lib/scansnap/test
install -d -o scansnap -g scanner -m 2770 /var/lib/scansnap/queue
touch /var/lib/scansnap/scan.lock
chown scansnap:scanner /var/lib/scansnap/scan.lock
chmod 660 /var/lib/scansnap/scan.lock
python3 -m venv /opt/scansnap/venv
/opt/scansnap/venv/bin/pip install -r requirements.txt
install -m 755 scansnap/scan.sh /opt/scansnap/scan.sh
install -m 755 scansnap/scan-button.sh /opt/scansnap/scan-button.sh
install -m 644 scansnap/process.py scansnap/web.py scansnap/scan_queue.py /opt/scansnap/
install -m 644 VERSION /opt/scansnap/VERSION
backup_config /usr/local/sbin/scansnap-reset scansnap-reset-helper
backup_config /etc/sudoers.d/scansnap-reset scansnap-reset-sudoers
install -d -o root -g root -m 755 /usr/local/sbin /etc/sudoers.d
install -o root -g root -m 755 deploy/scansnap-reset.py /usr/local/sbin/scansnap-reset
install -o root -g root -m 440 deploy/scansnap-reset.sudoers /etc/sudoers.d/scansnap-reset
visudo -cf /etc/sudoers.d/scansnap-reset
install -d -m 755 /opt/scansnap/ui /opt/scansnap/ui/locales
install -m 644 ui/locales/*.json /opt/scansnap/ui/locales/
install -m 644 ui/index.html /opt/scansnap/ui/index.html
install -m 644 ui/app.js /opt/scansnap/ui/app.js
install -m 644 ui/favicon.svg /opt/scansnap/ui/favicon.svg
install -m 644 ui/apple-touch-icon.png /opt/scansnap/ui/apple-touch-icon.png
[ -f /etc/scansnap/config.env ] || install -o scansnap -g scanner -m 640 deploy/config.env.example /etc/scansnap/config.env
chown scansnap:scanner /etc/scansnap/config.env
chmod 640 /etc/scansnap/config.env

if [ ! -f /etc/scansnap/web.env ]; then
  printf 'SCANSNAP_WEB_PASSWORD=%s\n' "$(python3 -c 'import secrets; print(secrets.token_hex(24))')" > /etc/scansnap/web.env
fi
chown root:scansnap /etc/scansnap/web.env
chmod 640 /etc/scansnap/web.env

TLS_DIR=/etc/scansnap/tls
TLS_CERT="$TLS_DIR/web.crt"
TLS_KEY="$TLS_DIR/web.key"
install -d -o root -g scansnap -m 750 "$TLS_DIR"
if [ ! -e "$TLS_CERT" ] && [ ! -e "$TLS_KEY" ]; then
  command -v openssl >/dev/null || { echo "FEHLER: openssl wird zum Erzeugen des HTTPS-Zertifikats benötigt." >&2; exit 1; }
  TLS_HOST="$(hostname)"
  TLS_IP="$(hostname -I | awk '{print $1}')"
  [ -n "$TLS_IP" ] || TLS_IP=127.0.0.1
  TLS_TMP="$(mktemp -d "$TLS_DIR/.generate.XXXXXX")"
  trap 'rm -rf "$TLS_TMP"' EXIT
  openssl req -x509 -newkey rsa:2048 -nodes -days 825 \
    -keyout "$TLS_TMP/web.key" -out "$TLS_TMP/web.crt" \
    -subj "/CN=$TLS_HOST" \
    -addext "subjectAltName=DNS:$TLS_HOST,DNS:$TLS_HOST.local,IP:$TLS_IP"
  install -o root -g scansnap -m 640 "$TLS_TMP/web.key" "$TLS_KEY"
  install -o root -g scansnap -m 640 "$TLS_TMP/web.crt" "$TLS_CERT"
  rm -rf "$TLS_TMP"
  trap - EXIT
  touch "$STATE_DIR/tls-certificate-generated"
elif [ ! -s "$TLS_CERT" ] || [ ! -s "$TLS_KEY" ]; then
  echo "FEHLER: HTTPS-Zertifikat und Schlüssel müssen gemeinsam vorhanden sein: $TLS_DIR" >&2
  exit 1
fi
chown root:scansnap "$TLS_CERT" "$TLS_KEY"
chmod 640 "$TLS_CERT" "$TLS_KEY"

# scanbd: Button -> scan.sh
if [ ! -f "$STATE_DIR/scanbd-sane-dir.recorded" ]; then
  if [ -d /etc/scanbd/sane.d ]; then echo yes > "$STATE_DIR/scanbd-sane-dir-existed"; else echo no > "$STATE_DIR/scanbd-sane-dir-existed"; fi
  touch "$STATE_DIR/scanbd-sane-dir.recorded"
fi
backup_config /etc/scanbd/scanbd.conf scanbd.conf
backup_config /etc/scanbd/dll.conf scanbd-dll.conf
backup_config /etc/scanbd/sane.d/dll.conf sane-dll.conf
backup_config /etc/scanbd/sane.d/fujitsu.conf fujitsu.conf
backup_config /etc/sane.d/dll.conf sane-global-dll.conf
backup_config /etc/sane.d/net.conf sane-net.conf
backup_config /etc/inetd.conf inetd.conf
backup_config /etc/udev/rules.d/99-scansnap-iX500.rules udev-iX500.rules

for name in sane-dll.conf fujitsu.conf; do
  if [ -f "$STATE_DIR/$name.recorded" ]; then
    case "$name" in
      sane-dll.conf) target=/etc/scanbd/sane.d/dll.conf ;;
      fujitsu.conf) target=/etc/scanbd/sane.d/fujitsu.conf ;;
    esac
    rm -f "$target"
    if [ -e "$STATE_DIR/$name.present" ]; then
      install -d /etc/scanbd/sane.d
      cp -a "$STATE_DIR/$name" "$target"
    fi
  fi
done

install -m 644 deploy/scanbd.conf /etc/scanbd/scanbd.conf
printf 'fujitsu\n' > /etc/scanbd/dll.conf

printf 'net\n' > /etc/sane.d/dll.conf
if ! grep -Eq '^[[:space:]]*connect_timeout[[:space:]]*=' /etc/sane.d/net.conf; then
  printf '\nconnect_timeout = 3\n' >> /etc/sane.d/net.conf
fi
if ! grep -Eq '^[[:space:]]*localhost([[:space:]]|$)' /etc/sane.d/net.conf; then
  printf '\nlocalhost\n' >> /etc/sane.d/net.conf
fi
install -m 644 deploy/99-scansnap-iX500.rules /etc/udev/rules.d/99-scansnap-iX500.rules
if grep -Eq '^[[:space:]]*sane-port[[:space:]]' /etc/inetd.conf; then
  sed -i -E 's|^[[:space:]]*sane-port[[:space:]].*|sane-port stream tcp nowait saned:saned /usr/sbin/scanbm scanbm|' /etc/inetd.conf
else
  printf '\nsane-port stream tcp nowait saned:saned /usr/sbin/scanbm scanbm\n' >> /etc/inetd.conf
fi
udevadm control --reload-rules
udevadm trigger --subsystem-match=usb --attr-match=idVendor=04c5 --attr-match=idProduct=132b

install -m 644 deploy/scansnap-web.service /etc/systemd/system/scansnap-web.service
install -m 644 deploy/scansnap-worker.service /etc/systemd/system/scansnap-worker.service
systemctl daemon-reload
systemctl enable scansnap-worker.service
systemctl restart scansnap-worker.service
systemctl enable inetd.service
systemctl enable scanbd.service scansnap-web.service
systemctl stop scansnap-web.service >/dev/null 2>&1 || true
systemctl stop inetd.service >/dev/null 2>&1 || true
systemctl stop scanbd.service >/dev/null 2>&1 || true
systemctl start scanbd.service
if ! pgrep -x scanbd >/dev/null; then
  systemctl start inetd.service
  systemctl start scansnap-web.service
  echo "FEHLER: scanbd wurde nicht gestartet; Dienste wurden zur Diagnose wieder aktiviert." >&2
  exit 1
fi
systemctl start inetd.service
systemctl start scansnap-web.service
for service in scansnap-web scansnap-worker scanbd inetd; do
  systemctl is-active --quiet "$service" || { echo "Dienst $service ist nicht aktiv." >&2; exit 1; }
done
WEB_HOST="$(hostname -I | awk '{print $1}')"
echo "Fertig. Weboberfläche: https://${WEB_HOST:-$(hostname).local}:8080"
echo "Das selbstsignierte HTTPS-Zertifikat kann beim ersten Aufruf eine Browserwarnung anzeigen."
echo "Das Web-Passwort lässt sich auf dem Pi mit sudo cat /etc/scansnap/web.env anzeigen."
