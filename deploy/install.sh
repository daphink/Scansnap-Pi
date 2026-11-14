#!/bin/bash
# Auf dem Raspberry Pi (Raspberry Pi OS / Debian) mit sudo ausführen.
set -euo pipefail
cd "$(dirname "$0")/.."

apt-get update
apt-get install -y sane-utils scanbd ocrmypdf tesseract-ocr-deu tesseract-ocr-eng \
  poppler-utils python3-venv python3-pip

install -d /opt/scansnap /etc/scansnap
python3 -m venv /opt/scansnap/venv
/opt/scansnap/venv/bin/pip install -r requirements.txt
install -m 755 scansnap/scan.sh scansnap/process.py /opt/scansnap/
[ -f /etc/scansnap/config.env ] || install -m 600 deploy/config.env.example /etc/scansnap/config.env

# iX500 braucht die Firmware 1300i_0D12.nsf (Fujitsu-Treiber, aus Windows/Mac-ScanSnap-Installation)
install -d /usr/share/sane/epjitsu
if [ -f deploy/1300i_0D12.nsf ]; then install -m 644 deploy/1300i_0D12.nsf /usr/share/sane/epjitsu/; fi
[ -f /usr/share/sane/epjitsu/1300i_0D12.nsf ] || echo "WARNUNG: Firmware 1300i_0D12.nsf fehlt (siehe README)"

# scanbd: Button -> scan.sh
install -m 644 deploy/scanbd.conf /etc/scanbd/scanbd.conf
# scanbd verwaltet den Scanner exklusiv; saned-Dienst des Systems nutzt dann scanbd's dll.conf
echo "epjitsu" > /etc/scanbd/sane.d/dll.conf
systemctl enable --now scanbd
echo "Fertig. /etc/scansnap/config.env anpassen, dann: sudo systemctl restart scanbd"
