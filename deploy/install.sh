#!/bin/bash
# Auf dem Raspberry Pi (Raspberry Pi OS / Debian) mit sudo ausführen.
set -euo pipefail
cd "$(dirname "$0")/.."

apt-get update
apt-get install -y sane-utils scanbd ocrmypdf tesseract-ocr-deu tesseract-ocr-eng \
  poppler-utils python3-venv python3-pip util-linux

getent group scanner >/dev/null || groupadd --system scanner
getent group scansnap >/dev/null || groupadd --system scansnap
if getent passwd scansnap >/dev/null; then
  usermod -aG scanner scansnap
else
  useradd --system --gid scansnap --groups scanner --home-dir /var/lib/scansnap \
    --no-create-home --shell /usr/sbin/nologin scansnap
fi

install -d -m 755 /opt/scansnap
install -d -o scansnap -g scansnap -m 750 /etc/scansnap /var/lib/scansnap \
  /var/lib/scansnap/test
python3 -m venv /opt/scansnap/venv
/opt/scansnap/venv/bin/pip install -r requirements.txt
install -m 755 scansnap/scan.sh /opt/scansnap/scan.sh
install -m 644 scansnap/process.py scansnap/web.py /opt/scansnap/
install -d -m 755 /opt/scansnap/ui
install -m 644 ui/index.html /opt/scansnap/ui/index.html
[ -f /etc/scansnap/config.env ] || install -o scansnap -g scansnap -m 600 deploy/config.env.example /etc/scansnap/config.env
chown scansnap:scansnap /etc/scansnap/config.env
chmod 600 /etc/scansnap/config.env

if [ ! -f /etc/scansnap/web.env ]; then
  printf 'SCANSNAP_WEB_PASSWORD=%s\n' "$(python3 -c 'import secrets; print(secrets.token_hex(24))')" > /etc/scansnap/web.env
fi
chown root:scansnap /etc/scansnap/web.env
chmod 640 /etc/scansnap/web.env

# scanbd: Button -> scan.sh
install -m 644 deploy/scanbd.conf /etc/scanbd/scanbd.conf
# scanbd verwaltet den Scanner exklusiv; saned-Dienst des Systems nutzt dann scanbd's dll.conf
install -d /etc/scanbd/sane.d
echo "fujitsu" > /etc/scanbd/sane.d/dll.conf
if [ -f /etc/sane.d/fujitsu.conf ]; then
  install -m 644 /etc/sane.d/fujitsu.conf /etc/scanbd/sane.d/fujitsu.conf
fi

install -m 644 deploy/scansnap-web.service /etc/systemd/system/scansnap-web.service
systemctl daemon-reload
systemctl enable --now scansnap-web
systemctl enable --now scanbd
WEB_PASSWORD="$(sed -n 's/^SCANSNAP_WEB_PASSWORD=//p' /etc/scansnap/web.env)"
WEB_HOST="$(hostname -I | awk '{print $1}')"
echo "Fertig. Weboberfläche: http://${WEB_HOST:-$(hostname).local}:8080"
echo "Web-Passwort: ${WEB_PASSWORD} (erneut anzeigen: sudo cat /etc/scansnap/web.env)"
