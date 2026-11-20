# Scansnap-Pi

## Projektüberblick

ScanSnap-Pi verwandelt einen Raspberry Pi mit Fujitsu ScanSnap iX500 in ein selbstgehostetes System zum Digitalisieren und Ablegen von Dokumenten.

### Funktionen

- Scannen per Gerätetaste oder Weboberfläche mit demselben Ablauf.
- Persistente Warteschlange: Nach dem Einzug direkt den nächsten Stapel scannen, während OCR und Upload im Hintergrund weiterlaufen.
- Duplex-Scan und Profile für Automatik, Schwarzweiß, Graustufen und Farbe.
- Automatische Papiergrößenerkennung, auch für Bons und Sonderformate.
- OCR und Erstellung durchsuchbarer PDFs mit automatisch ermitteltem Datum und Titel.
- Ablage fertiger Scans in Nextcloud per WebDAV; Testscans bleiben lokal.
- Weboberfläche zum Verwalten der Einstellungen, für Scannerstatus und Scanprotokoll sowie zum sicheren Abbrechen laufender Scans.

Die Projektversion steht zentral in [VERSION](VERSION) und wird im Webserver-Header verwendet.

## Version 1.2.0

- Die Weboberfläche verwendet HTTPS mit einem automatisch erzeugten selbstsignierten Zertifikat.
- Ein Apple-Touch-Icon ergänzt die Browser- und Startbildschirmdarstellung.

## Version 1.1.0

- Einzug und Nachverarbeitung sind getrennt: Nach jedem Stapel ist der Scanner wieder frei, während OCR und Upload weiterlaufen.
- Eine persistente FIFO-Warteschlange und der eigene Dienst `scansnap-worker` verarbeiten die Dokumente nacheinander und nehmen unterbrochene Aufträge nach einem Neustart wieder auf.
- Die Weboberfläche zeigt den Zustand der Aufträge; fehlgeschlagene Dokumente behalten ihre Rohdaten und blockieren die folgenden Aufträge nicht.
- Installer und Deinstaller berücksichtigen den Worker und die Queue. Zugangsdaten und bestehende Scanprofile bleiben beim Update erhalten.

## Ablauf

`scanbd` erkennt den Button → [scan.sh](scansnap/scan.sh) scannt mit den gespeicherten Parametern → [process.py](scansnap/process.py):
Leerseiten entfernen, PDF + OCR (`ocrmypdf`, deu+eng), Datum aus dem Text (erstes plausibles, sonst heute),
Titel (Absender + Dokumentart per Heuristik; optional per LLM), Upload via WebDAV.

Nach dem Einzug legt das Scanskript die Rohseiten und die zu diesem Zeitpunkt gültigen Einstellungen in `/var/lib/scansnap/queue/scansnap-pi-scan.*` ab und gibt den Scanner frei. Der Dienst `scansnap-worker` verarbeitet immer genau einen Auftrag in Eingangsreihenfolge, unabhängig vom Webdienst. Jeder Stapel bleibt ein eigenes Dokument. Sobald der Scanner wieder bereit ist, kann der nächste Stapel per Taste oder Weboberfläche eingelesen werden. Die Weboberfläche zeigt wartende, laufende, fertige und fehlgeschlagene Aufträge.

Die Queue übersteht einen Neustart. Unterbrochene Verarbeitungen werden erneut gestartet; bei einem Abbruch unmittelbar nach dem Upload kann dabei ein Duplikat in Nextcloud entstehen. Fehlgeschlagene Aufträge blockieren die folgenden nicht und behalten Rohseiten, Einstellungskopie und `process.log` im Auftragsordner; sie werden nicht automatisch wiederholt. Unvollständige oder abgebrochene Einzüge bleiben zur manuellen Prüfung liegen und werden nicht verarbeitet. Nach erfolgreicher Verarbeitung werden Rohseiten und Einstellungskopie entfernt. Fehlgeschlagene und unvollständige Aufträge belegen weiterhin Speicherplatz. Die Einstellungskopie enthält Zugangsdaten und ist nur für die Dienstkonten zugänglich. Ein Auftrag wird nach 30 Minuten Verarbeitung abgebrochen.

Der Worker prüft beim Start und danach ungefähr stündlich, ob erfolgreiche Aufträge seit mindestens 30 Tagen abgeschlossen sind. Er löscht dann ihre Statusdatei und das zugehörige Verarbeitungsprotokoll aus der Warteschlange. Das allgemeine Scanprotokoll, das letzte lokale Test-PDF und die hochgeladenen PDFs bleiben erhalten. Fehlgeschlagene, abgebrochene und unvollständige Aufträge bleiben zur manuellen Prüfung verfügbar.

## Installation (Raspberry Pi OS / Debian)

1. iX500 per USB anschließen und Raspberry Pi mit dem Heimnetz verbinden.
2. Im Projektverzeichnis `sudo bash deploy/install.sh` ausführen. Das Setup installiert SANE, OCR, den Webdienst und den Queue-Worker, richtet das `fujitsu`-Backend sowie den `scanbd`/`scanbm`-Proxy ein, erzeugt ein selbstsigniertes HTTPS-Zertifikat und ein zufälliges Web-Passwort. Bestehende Installationen erhalten die Queue und HTTPS durch erneutes Ausführen des Installers. Vor Updates alle Einzüge und Queue-Verarbeitungen abschließen lassen.
3. Die ausgegebene Webadresse im Browser öffnen und mit dem angezeigten Web-Passwort anmelden. Das Passwort lässt sich später mit `sudo cat /etc/scansnap/web.env` erneut anzeigen.
4. Unter „Einstellungen“ Nextcloud-URL, Benutzer und App-Passwort eintragen und speichern. „Nextcloud testen“ prüft den Zielordner mit einer temporären Datei, die danach gelöscht wird.
5. „Scanner prüfen“ kontrolliert die SANE-Erkennung. „Testscan erstellen“ scannt und verarbeitet ein PDF mit OCR, ohne es hochzuladen. Erst „Scannen & nach Nextcloud senden“ lädt Dokumente hoch.

Ein laufender Web- oder Tastenscan kann über „Scan abbrechen“ beendet werden. Die Schaltfläche fragt vor dem Abbruch nach und beendet ausschließlich die registrierte Scan-Prozessgruppe; danach eventuell verbliebene Blätter manuell aus dem Einzug nehmen. Der privilegierte Helfer ist auf diese eine Aktion beschränkt.
Bereits eingereihte Dokumente werden dadurch nicht abgebrochen und weiterverarbeitet.

SANE verwendet das eingebaute `fujitsu`-Backend; eine separate Firmwaredatei ist nicht erforderlich. Lokale SANE-Clients greifen über `net:localhost` zu, damit `scanbm` den Scanner während eines Scans vom Button-Polling freigeben kann. Scanquelle, Scanprofil (Automatik, Schwarzweiß, Graustufen oder Farbe), automatische Papiergrößenerkennung, Papierglättung, Auflösung, OCR-Sprache und Leerseiten-Schwelle werden in der Weboberfläche gespeichert und auch beim Druck auf den Scannerknopf verwendet. Leerseiten werden anhand dunkler Bildpixel und einer OCR-Prüfung entfernt. Automatik scannt in Farbe, klassifiziert jede Seite nach Farbanteil und Tonwerten und beschneidet Außenränder mit 6 mm Sicherheitsrand; unsichere Seiten bleiben Graustufen. Die automatische Papiererkennung nutzt den Fujitsu-Randbeschnitt und die Längenautomatik; sie kann durch vollständiges Puffern etwas langsamer sein. Bei ausgeschalteter Papiererkennung gelten die manuell eingestellte Breite und Höhe. Das Farbprofil wählt einen weißen Scannerhintergrund; die iX500-Glättung kann feine Details abschwächen. Das Schwarzweißprofil verwendet eine leicht erhöhte Lineart-Schwelle, um schwache Striche zu erhalten. Farb- und Graustufen-PDFs werden mit JPEG-Qualität 82 komprimiert; Schwarzweiß bleibt verlustfrei.

Das Scanprotokoll in der Weboberfläche zeigt die letzten 120 mit Datum und Uhrzeit versehenen Einträge von Button- und Webscans; Datum, Uhrzeit und Ereignis sind sortierbar, neue Einträge stehen oben. Der Log wird bei 1 MiB begrenzt. Der Webdienst verwendet HTTPS auf Port 8080 und ist für ein vertrauenswürdiges Heimnetz gedacht. Das automatisch erzeugte Zertifikat ist selbstsigniert, daher kann der Browser beim ersten Aufruf eine Vertrauenswarnung anzeigen. Den Port 8080 nicht ins Internet weiterleiten.
Das Farbschema kann pro Browser auf „System“, „Hell“ oder „Dunkel“ gestellt werden. „System“ folgt automatisch der Farbpräferenz von Betriebssystem und Browser.

## Deinstallation

`sudo bash deploy/uninstall.sh` fragt vor dem Entfernen nach Bestätigung, stoppt die Dienste und löscht App-Konfiguration, Web-Passwort, lokale Testscans und die gesamte Warteschlange einschließlich noch nicht verarbeiteter Rohseiten. Vorhandene `scanbd`-Konfiguration und der vorherige Dienstzustand werden wiederhergestellt.

Systempakete bleiben standardmäßig erhalten, da sie auch von anderer Software genutzt werden könnten. Mit `sudo bash deploy/uninstall.sh --purge-packages` werden zusätzlich nur die Pakete entfernt, die vor der ScanSnap-Installation noch nicht installiert waren. `--yes` überspringt die Bestätigungsfrage.

## Debuggen

`scanimage -L`, `systemctl status scansnap-web scansnap-worker scanbd inetd` und `journalctl -u scansnap-web -u scansnap-worker -u scanbd -f`. Die Oberfläche ist unter `https://<pi-hostname>:8080` erreichbar. Details zur Verarbeitung stehen im jeweiligen `process.log` unter `/var/lib/scansnap/queue/`.

Der HTTPS-Dienst begrenzt die Zahl gleichzeitiger Verbindungen und beendet inaktive Verbindungen nach einem Zeitlimit. systemd startet den Webdienst nach einem Prozessabbruch oder bei ausbleibendem Lebenszeichen der Annahmeschleife automatisch neu. Wenn der Browser den Pi nicht erreicht, prüft `curl -k --max-time 5 https://127.0.0.1:8080/api/session` direkt auf dem Pi, ob der HTTPS-Dienst antwortet. `journalctl -u scansnap-web -b -1` zeigt das Dienstprotokoll des vorherigen Startvorgangs, wenn das Journal dauerhaft gespeichert wird.

Lokale Queue- und HTTPS-Tests ohne Scanner und ohne Upload: `python3 -m unittest discover -s tests -v`. Der HTTPS-Test benötigt `requests` aus [requirements.txt](requirements.txt) und `openssl`. Syntaxprüfungen: `python3 -m py_compile scansnap/web.py scansnap/process.py scansnap/scan_queue.py` und `bash -n deploy/install.sh deploy/uninstall.sh scansnap/scan.sh`.
Der Button-Name im Filter (`^scan.*`) in [scanbd.conf](deploy/scanbd.conf) kann je nach Backend abweichen (`scanimage -A` zeigt Optionen).

## Hinweis

Mit `LLM_URL` wird der OCR-Text an die konfigurierte API gesendet – nur nutzen, wenn das okay ist.
Hardwaretest am Pi: SANE erkennt den iX500 und `scanbd` hat einen physischen Tastendruck erkannt. Nach einem anfänglichen `sane_start: Error during device I/O` wurden zwei Seiten erfolgreich gescannt, per OCR verarbeitet und nach Nextcloud hochgeladen.
