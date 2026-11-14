# Scansnap-Pi

Button am Fujitsu ScanSnap iX500 drücken → Duplex-Scan → OCR → `YYYY-MM-DD_Titel.pdf` in Nextcloud.

## Ablauf
`scanbd` erkennt den Button → [scan.sh](scansnap/scan.sh) scannt (ADF duplex, 300 dpi) → [process.py](scansnap/process.py):
Leerseiten entfernen, PDF + OCR (`ocrmypdf`, deu+eng), Datum aus dem Text (erstes plausibles, sonst heute),
Titel (Absender + Dokumentart per Heuristik; optional per LLM), Upload via WebDAV.

## Installation (Raspberry Pi 5)
1. iX500 per USB anschließen.
2. Firmware `1300i_0D12.nsf` besorgen (aus der Fujitsu-/ScanSnap-Windows-Installation) und als `deploy/1300i_0D12.nsf` ablegen (wird nicht eingecheckt).
3. `sudo deploy/install.sh`
4. `/etc/scansnap/config.env` ausfüllen (Nextcloud-App-Passwort unter Einstellungen → Sicherheit erzeugen).
5. `sudo systemctl restart scanbd`, Papier einlegen, Button drücken.

## Debuggen
`sudo scanimage -L`, `journalctl -u scanbd -f`. Falls der Button nicht reagiert: `scanbd -f` im Vordergrund starten.
Der Button-Name im Filter (`^scan.*`) in [scanbd.conf](deploy/scanbd.conf) kann je nach Backend abweichen (`scanimage -A` zeigt Optionen).

## Hinweis
Mit `LLM_URL` wird der OCR-Text an die konfigurierte API gesendet – nur nutzen, wenn das okay ist.
Nicht auf echter Hardware getestet.
