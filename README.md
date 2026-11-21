# Scansnap-Pi

## Projektüberblick

ScanSnap-Pi digitalisiert Dokumente mit einem per USB angeschlossenen Fujitsu ScanSnap iX500. Weboberfläche, Button-Dienst, SANE und OCR-Worker laufen gemeinsam in einem Docker-Container auf dem Raspberry Pi.

### Funktionen

- Scannen per Gerätetaste oder Weboberfläche mit demselben Ablauf.
- Persistente Warteschlange: Nach dem Einzug direkt den nächsten Stapel scannen, während OCR und Upload im Hintergrund weiterlaufen.
- Duplex-Scan und Profile für Automatik, Schwarzweiß, Graustufen und Farbe.
- Automatische Papiergrößenerkennung, auch für Bons und Sonderformate.
- OCR und Erstellung durchsuchbarer PDFs mit automatisch ermitteltem Datum und Titel.
- Ablage fertiger Scans in Nextcloud per WebDAV; Testscans bleiben lokal.
- Weboberfläche zum Verwalten der Einstellungen, für Scannerstatus und Scanprotokoll sowie zum sicheren Abbrechen laufender Scans.
- Die Weboberfläche verwendet die erste unterstützte Sprache aus den Spracheinstellungen des Browsers: Deutsch, Englisch oder Polnisch. Ohne Treffer erscheint sie auf Englisch. Nach einer Änderung der Browsersprache die Seite neu laden. Die OCR-Sprache lässt sich separat im Scanprofil einstellen.

Die Projektversion steht zentral in [VERSION](VERSION) und wird im Webserver-Header verwendet.

## Version 1.3.0

- Die Weboberfläche unterstützt Deutsch, Englisch und Polnisch. Die Sprache richtet sich nach den Browsereinstellungen.
- Neue Diagnosemeldungen erscheinen auf Englisch.
- Der SSH-Updater prüft vor der Installation, ob Scanner und Warteschlange frei sind.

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

Nach dem Einzug legt das Scanskript die Rohseiten und die zu diesem Zeitpunkt gültigen Einstellungen in `/var/lib/scansnap/queue/scansnap-pi-scan.*` ab und gibt den Scanner frei. Der Queue-Worker im Container verarbeitet immer genau einen Auftrag in Eingangsreihenfolge, unabhängig vom Webdienst. Jeder Stapel bleibt ein eigenes Dokument. Sobald der Scanner wieder bereit ist, kann der nächste Stapel per Taste oder Weboberfläche eingelesen werden. Die Weboberfläche zeigt wartende, laufende, fertige und fehlgeschlagene Aufträge.

Die Queue übersteht einen Neustart. Unterbrochene Verarbeitungen werden erneut gestartet; bei einem Abbruch unmittelbar nach dem Upload kann dabei ein Duplikat in Nextcloud entstehen. Fehlgeschlagene Aufträge blockieren die folgenden nicht und behalten Rohseiten, Einstellungskopie und `process.log` im Auftragsordner; sie werden nicht automatisch wiederholt. Unvollständige oder abgebrochene Einzüge bleiben zur manuellen Prüfung liegen und werden nicht verarbeitet. Nach erfolgreicher Verarbeitung werden Rohseiten und Einstellungskopie entfernt. Fehlgeschlagene und unvollständige Aufträge belegen weiterhin Speicherplatz. Die Einstellungskopie enthält Zugangsdaten und ist nur für die Dienstkonten zugänglich. Ein Auftrag wird nach 30 Minuten Verarbeitung abgebrochen.

Der Worker prüft beim Start und danach ungefähr stündlich, ob erfolgreiche Aufträge seit mindestens 30 Tagen abgeschlossen sind. Er löscht dann ihre Statusdatei und das zugehörige Verarbeitungsprotokoll aus der Warteschlange. Das allgemeine Scanprotokoll, das letzte lokale Test-PDF und die hochgeladenen PDFs bleiben erhalten. Fehlgeschlagene, abgebrochene und unvollständige Aufträge bleiben zur manuellen Prüfung verfügbar.

## Installation auf dem Raspberry Pi

Auf Raspberry Pi OS oder Debian 13 (Trixie) den Scanner anschließen und auf dem Pi die Docker-Version aus dem Branch `umbau` installieren.

```sh
sudo apt update
sudo apt install -y git
git clone --branch umbau https://github.com/daphink/Scansnap-Pi.git
cd Scansnap-Pi
sudo bash deploy/install.sh
```

Der Installer ergänzt fehlende Docker-Pakete, richtet die USB-Rechte ein, baut das Image und startet den Container. Bei der ersten Installation erzeugt er Web-Passwort und TLS-Zertifikat.

1. Auf dem Pi das Passwort in `/etc/scansnap/web.env` als Administrator nachsehen und unter `https://<pi-hostname>:8080/` anmelden. Unter „Einstellungen“ Nextcloud-URL, Benutzer und App-Passwort speichern. „Nextcloud testen“ prüft den Zielordner mit einer temporären Datei.
2. „Scanner prüfen“ zeigt, ob der Container den iX500 erkennt. Für „Testscan erstellen“ Papier einlegen. Dieser Scan erzeugt ein lokales PDF mit OCR. „Scannen & nach Nextcloud senden“ lädt das fertige Dokument hoch.

Die udev-Regel auf dem Host vergibt Gruppenrechte für den iX500 mit der USB-Kennung `04c5:132b`. Docker bindet `/dev/bus/usb` ein und erlaubt für USB-Geräte wechselnde Gerätenummern. Der Container überwacht das Ab- und Anstecken des iX500 und veranlasst `scanbd` zur erneuten Gerätesuche. Der Webdienst ist über HTTPS auf Port 8080 erreichbar. Der SANE-Proxy lauscht nur auf der Loopback-Adresse im Container.

Ein laufender Web- oder Tastenscan kann über „Scan abbrechen“ beendet werden. Die Schaltfläche fragt vor dem Abbruch nach und beendet ausschließlich die registrierte Scan-Prozessgruppe; danach eventuell verbliebene Blätter manuell aus dem Einzug nehmen. Der privilegierte Helfer ist auf diese eine Aktion beschränkt.
Bereits eingereihte Dokumente werden dadurch nicht abgebrochen und weiterverarbeitet.

SANE verwendet das eingebaute `fujitsu`-Backend; eine separate Firmwaredatei ist nicht erforderlich. Lokale SANE-Clients greifen über `net:localhost` zu, damit `scanbm` den Scanner während eines Scans vom Button-Polling freigeben kann. Scanquelle, Scanprofil (Automatik, Schwarzweiß, Graustufen oder Farbe), automatische Papiergrößenerkennung, Papierglättung, Auflösung, OCR-Sprache und Leerseiten-Schwelle werden in der Weboberfläche gespeichert und auch beim Druck auf den Scannerknopf verwendet. Leerseiten werden anhand dunkler Bildpixel und einer OCR-Prüfung entfernt. Automatik scannt in Farbe, klassifiziert jede Seite nach Farbanteil und Tonwerten und beschneidet Außenränder mit 6 mm Sicherheitsrand; unsichere Seiten bleiben Graustufen. Die automatische Papiererkennung nutzt den Fujitsu-Randbeschnitt und die Längenautomatik; sie kann durch vollständiges Puffern etwas langsamer sein. Bei ausgeschalteter Papiererkennung gelten die manuell eingestellte Breite und Höhe. Das Farbprofil wählt einen weißen Scannerhintergrund; die iX500-Glättung kann feine Details abschwächen. Das Schwarzweißprofil verwendet eine leicht erhöhte Lineart-Schwelle, um schwache Striche zu erhalten. Farb- und Graustufen-PDFs werden mit JPEG-Qualität 82 komprimiert; Schwarzweiß bleibt verlustfrei.

Das Scanprotokoll in der Weboberfläche zeigt die letzten 120 mit Datum und Uhrzeit versehenen Einträge von Button- und Webscans; Datum, Uhrzeit und Ereignis sind sortierbar, neue Einträge stehen oben. Der Log wird bei 1 MiB begrenzt. Der Webdienst verwendet HTTPS auf Port 8080 und ist für ein vertrauenswürdiges Heimnetz gedacht. Das automatisch erzeugte Zertifikat ist selbstsigniert, daher kann der Browser beim ersten Aufruf eine Vertrauenswarnung anzeigen. Den Port 8080 nicht ins Internet weiterleiten.
Das Farbschema kann pro Browser auf „System“, „Hell“ oder „Dunkel“ gestellt werden. „System“ folgt automatisch der Farbpräferenz von Betriebssystem und Browser.

## Update vom Mac

Für einen bereits mit Docker eingerichteten Pi prüfen diese Befehle im lokalen Checkout die Betriebsbereitschaft und aktualisieren den Container.

```sh
bash deploy/update.sh --check
bash deploy/update.sh
```

Der Updater überträgt die Arbeitskopien der von Git erfassten Installations- und Anwendungsdateien an den SSH-Alias `scansnap-pi`. Er benötigt auf dem Pi passwortloses `sudo -n`. Während der Umstellung hält er die gemeinsame Scan-Sperre. Bei laufendem Einzug, wartenden Dokumenten oder aktiver Verarbeitung muss das Update später erneut gestartet werden.

Direkt auf dem Pi aktualisiert `sudo bash deploy/install.sh --update` die bestehende Docker-Installation. Schlägt die Prüfung eines neuen Containers fehl, versucht der Installer das vorherige Docker-Release wieder zu starten.

Konfiguration, Zugangsdaten und Zertifikat liegen auf dem Host in `/etc/scansnap`. Die Warteschlange, Protokolle und das letzte Test-PDF liegen in `/var/lib/scansnap`. Der Container bindet beide Verzeichnisse ein und verwendet sie auch nach einem Image-Wechsel. Nach dem Start prüft der Installer HTTPS und bei angeschlossenem iX500 die Erkennung über `net:localhost:fujitsu:`.

## Deinstallation

Auf dem Pi im Projektverzeichnis `sudo bash deploy/uninstall.sh` ausführen. Die Standard-Deinstallation erhält Konfiguration, Zugangsdaten und Scan-Daten. `--purge-data` löscht die beiden Live-Verzeichnisse `/etc/scansnap` und `/var/lib/scansnap` einschließlich etwaiger Rohseiten und Test-PDFs. Separat angelegte Sicherungen bleiben erhalten. `--purge-packages` entfernt die vom Installer hinzugefügten Pakete, sofern keine anderen Container den Docker-Host nutzen. Mit `--yes` entfällt die Bestätigungsfrage.

## Diagnose und Tests

Diese Befehle laufen auf dem Pi. Die Geräteabfrage zieht kein Papier ein.

```sh
sudo docker ps --filter name=scansnap-pi-scansnap-1
sudo docker logs --tail 100 scansnap-pi-scansnap-1
sudo docker exec scansnap-pi-scansnap-1 runuser -u scansnap -- scanimage -L
curl -k --max-time 5 https://127.0.0.1:8080/api/session
```

Docker prüft regelmäßig den HTTPS-Endpunkt. Details zur Verarbeitung eines Dokuments stehen im jeweiligen `process.log` unter `/var/lib/scansnap/queue/`. Die Weboberfläche zeigt gespeicherte Diagnosezeilen im Original. Statusmeldungen zur Warteschlange verwenden die Browsersprache. Der Webdienst nimmt bis zu 16 Verbindungen gleichzeitig an. Für den TLS-Verbindungsaufbau und die HTTP-Header stehen zusammen fünf Sekunden zur Verfügung.

Ein isolierter Image-Test prüft den internen D-Bus, die Geräteübergabe des Button-Skripts, die HTTPS-Anmeldung und die OCR mit einem künstlichen Textdokument. Er lässt sich auf dem Pi aus einem Checkout gegen das installierte Image ausführen.

```sh
sudo bash tests/docker-smoke.sh "$(sudo docker inspect -f '{{.Image}}' scansnap-pi-scansnap-1)"
```

Für die lokalen Tests in einer virtuellen Python-Umgebung `python3 -m pip install -r requirements.txt` ausführen. `python3 -m unittest discover -s tests -v` prüft unter anderem Warteschlange, Farbklassifizierung, Übersetzungen und HTTPS ohne Scanner oder Upload. Die HTTPS-Tests verwenden `openssl`, einen lokalen Testport und temporäre Zugangsdaten.

Der Button-Name im Filter (`^scan.*`) in [scanbd.conf](deploy/scanbd.conf) kann je nach Backend abweichen (`scanimage -A` zeigt Optionen).

## Datenschutz und Hardwaretest

Wenn `LLM_URL` gesetzt ist, sendet die Anwendung OCR-Text zur Titelermittlung an die konfigurierte API.

Auf einem ARM64-Pi mit Debian 13 erkannte der Container den iX500 über `net:localhost:fujitsu`. Ein lokaler Duplex-Testscan über die authentifizierte Web-API lieferte zwei Seiten. Der Worker verarbeitete die Rohseiten zu einem zweiseitigen PDF mit extrahierbarem OCR-Text. Der Download über die Weboberfläche funktionierte mit dem bestehenden Passwort. Ein physischer Tastendruck und erneutes Anstecken bei laufendem Container stehen als Hardwaretests aus.
