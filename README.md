# Scansnap-Pi

Button am Fujitsu ScanSnap iX500 drücken → Duplex-Scan → OCR → `YYYY-MM-DD_Titel.pdf` in Nextcloud.

## Ablauf
`scanbd` erkennt den Button → [scan.sh](scansnap/scan.sh) scannt mit den gespeicherten Parametern → [process.py](scansnap/process.py):
Leerseiten entfernen, PDF + OCR (`ocrmypdf`, deu+eng), Datum aus dem Text (erstes plausibles, sonst heute),
Titel (Absender + Dokumentart per Heuristik; optional per LLM), Upload via WebDAV.

## Installation (Raspberry Pi OS / Debian)
1. iX500 per USB anschließen und Raspberry Pi mit dem Heimnetz verbinden.
2. Im Projektverzeichnis `sudo deploy/install.sh` ausführen. Das Setup installiert SANE, OCR und den Webdienst, richtet das `fujitsu`-Backend ein und erzeugt ein zufälliges Web-Passwort.
3. Die ausgegebene Webadresse im Browser öffnen und mit dem angezeigten Web-Passwort anmelden. Das Passwort lässt sich später mit `sudo cat /etc/scansnap/web.env` erneut anzeigen.
4. Unter „Einstellungen“ Nextcloud-URL, Benutzer und App-Passwort eintragen und speichern. „Nextcloud testen“ prüft den Zielordner mit einer temporären Datei, die danach gelöscht wird.
5. „Scanner prüfen“ kontrolliert die SANE-Erkennung. „Testscan erstellen“ scannt und verarbeitet ein PDF mit OCR, ohne es hochzuladen. Erst „Scannen & nach Nextcloud senden“ lädt Dokumente hoch.

SANE verwendet das eingebaute `fujitsu`-Backend; eine separate Firmwaredatei ist nicht erforderlich. Scanquelle, Farbe, Auflösung, Papierformat, OCR-Sprache und Leerseiten-Schwelle werden in der Weboberfläche gespeichert und auch beim Druck auf den Scannerknopf verwendet.

Der Webdienst verwendet HTTP und ist für ein vertrauenswürdiges Heimnetz gedacht. Den Port 8080 nicht ins Internet weiterleiten.

## Debuggen
`scanimage -L`, `systemctl status scansnap-web scanbd` und `journalctl -u scansnap-web -u scanbd -f`. Die Oberfläche ist unter `http://<pi-hostname>:8080` erreichbar.
Der Button-Name im Filter (`^scan.*`) in [scanbd.conf](deploy/scanbd.conf) kann je nach Backend abweichen (`scanimage -A` zeigt Optionen).

## Hinweis
Mit `LLM_URL` wird der OCR-Text an die konfigurierte API gesendet – nur nutzen, wenn das okay ist.
Nicht auf echter Hardware getestet.
