# Scansnap-Pi

## Projektüberblick
ScanSnap-Pi verwandelt einen Raspberry Pi mit Fujitsu ScanSnap iX500 in ein selbstgehostetes System zum Digitalisieren und Ablegen von Dokumenten.

**Funktionen**
- Scannen per Gerätetaste oder Weboberfläche mit demselben Ablauf.
- Duplex-Scan und Profile für Automatik, Schwarzweiß, Graustufen und Farbe.
- Automatische Papiergrößenerkennung, auch für Bons und Sonderformate.
- OCR und Erstellung durchsuchbarer PDFs mit automatisch ermitteltem Datum und Titel.
- Ablage fertiger Scans in Nextcloud per WebDAV; Testscans bleiben lokal.
- Weboberfläche zum Verwalten der Einstellungen, für Scannerstatus und Scanprotokoll sowie zum sicheren Abbrechen laufender Scans.

Die Projektversion steht zentral in [VERSION](VERSION) und wird im HTTP-Server-Header verwendet.

## Ablauf
`scanbd` erkennt den Button → [scan.sh](scansnap/scan.sh) scannt mit den gespeicherten Parametern → [process.py](scansnap/process.py):
Leerseiten entfernen, PDF + OCR (`ocrmypdf`, deu+eng), Datum aus dem Text (erstes plausibles, sonst heute),
Titel (Absender + Dokumentart per Heuristik; optional per LLM), Upload via WebDAV.

## Installation (Raspberry Pi OS / Debian)
1. iX500 per USB anschließen und Raspberry Pi mit dem Heimnetz verbinden.
2. Im Projektverzeichnis `sudo bash deploy/install.sh` ausführen. Das Setup installiert SANE, OCR und den Webdienst, richtet das `fujitsu`-Backend sowie den `scanbd`/`scanbm`-Proxy ein und erzeugt ein zufälliges Web-Passwort.
3. Die ausgegebene Webadresse im Browser öffnen und mit dem angezeigten Web-Passwort anmelden. Das Passwort lässt sich später mit `sudo cat /etc/scansnap/web.env` erneut anzeigen.
4. Unter „Einstellungen“ Nextcloud-URL, Benutzer und App-Passwort eintragen und speichern. „Nextcloud testen“ prüft den Zielordner mit einer temporären Datei, die danach gelöscht wird.
5. „Scanner prüfen“ kontrolliert die SANE-Erkennung. „Testscan erstellen“ scannt und verarbeitet ein PDF mit OCR, ohne es hochzuladen. Erst „Scannen & nach Nextcloud senden“ lädt Dokumente hoch.

Ein laufender Web- oder Tastenscan kann über „Scan abbrechen“ beendet werden. Die Schaltfläche fragt vor dem Abbruch nach und beendet ausschließlich die registrierte Scan-Prozessgruppe; danach eventuell verbliebene Blätter manuell aus dem Einzug nehmen. Der privilegierte Helfer ist auf diese eine Aktion beschränkt.

SANE verwendet das eingebaute `fujitsu`-Backend; eine separate Firmwaredatei ist nicht erforderlich. Lokale SANE-Clients greifen über `net:localhost` zu, damit `scanbm` den Scanner während eines Scans vom Button-Polling freigeben kann. Scanquelle, Scanprofil (Automatik, Schwarzweiß, Graustufen oder Farbe), automatische Papiergrößenerkennung, Papierglättung, Auflösung, OCR-Sprache und Leerseiten-Schwelle werden in der Weboberfläche gespeichert und auch beim Druck auf den Scannerknopf verwendet. Leerseiten werden anhand dunkler Bildpixel und einer OCR-Prüfung entfernt. Automatik scannt in Farbe, klassifiziert jede Seite nach Farbanteil und Tonwerten und beschneidet Außenränder mit 6 mm Sicherheitsrand; unsichere Seiten bleiben Graustufen. Die automatische Papiererkennung nutzt den Fujitsu-Randbeschnitt und die Längenautomatik; sie kann durch vollständiges Puffern etwas langsamer sein. Bei ausgeschalteter Papiererkennung gelten die manuell eingestellte Breite und Höhe. Das Farbprofil wählt einen weißen Scannerhintergrund; die iX500-Glättung kann feine Details abschwächen. Das Schwarzweißprofil verwendet eine leicht erhöhte Lineart-Schwelle, um schwache Striche zu erhalten. Farb- und Graustufen-PDFs werden mit JPEG-Qualität 82 komprimiert; Schwarzweiß bleibt verlustfrei.

Das Scanprotokoll in der Weboberfläche zeigt die letzten 120 mit Datum und Uhrzeit versehenen Einträge von Button- und Webscans; Datum, Uhrzeit und Ereignis sind sortierbar, neue Einträge stehen oben. Der Log wird bei 1 MiB begrenzt. Der Webdienst verwendet HTTP und ist für ein vertrauenswürdiges Heimnetz gedacht. Den Port 8080 nicht ins Internet weiterleiten.
Das Farbschema kann pro Browser auf „System“, „Hell“ oder „Dunkel“ gestellt werden. „System“ folgt automatisch der Farbpräferenz von Betriebssystem und Browser.

## Deinstallation
`sudo bash deploy/uninstall.sh` fragt vor dem Entfernen nach Bestätigung, stoppt die Dienste und löscht App-Konfiguration, Web-Passwort und lokale Testscans. Vorhandene `scanbd`-Konfiguration und der vorherige Dienstzustand werden wiederhergestellt.

Systempakete bleiben standardmäßig erhalten, da sie auch von anderer Software genutzt werden könnten. Mit `sudo bash deploy/uninstall.sh --purge-packages` werden zusätzlich nur die Pakete entfernt, die vor der ScanSnap-Installation noch nicht installiert waren. `--yes` überspringt die Bestätigungsfrage.

## Debuggen
`scanimage -L`, `systemctl status scansnap-web scanbd` und `journalctl -u scansnap-web -u scanbd -f`. Die Oberfläche ist unter `http://<pi-hostname>:8080` erreichbar.
Der Button-Name im Filter (`^scan.*`) in [scanbd.conf](deploy/scanbd.conf) kann je nach Backend abweichen (`scanimage -A` zeigt Optionen).

## Hinweis
Mit `LLM_URL` wird der OCR-Text an die konfigurierte API gesendet – nur nutzen, wenn das okay ist.
Hardwaretest am Pi: SANE erkennt den iX500 und `scanbd` hat einen physischen Tastendruck erkannt. Nach einem anfänglichen `sane_start: Error during device I/O` wurden zwei Seiten erfolgreich gescannt, per OCR verarbeitet und nach Nextcloud hochgeladen.
