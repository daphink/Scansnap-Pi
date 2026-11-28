# ScanSnap Pi

ScanSnap Pi turns a Raspberry Pi and a USB-connected Fujitsu ScanSnap iX500 into a self-hosted document scanner. The web interface, scanner button service, SANE, and OCR worker run together in a Docker container.

## Features

- Start scans from the physical button or the authenticated web interface.
- Scan the next batch while OCR and uploads run in the background. A persistent queue processes one document at a time.
- Scan in duplex with automatic, black-and-white, grayscale, or color profiles. Automatic paper sizing also supports receipts and other nonstandard formats.
- Create searchable PDFs and derive document dates and titles from recognized text.
- Upload PDFs to Nextcloud over WebDAV. Test scans stay on the Pi.
- Manage settings, check scanner status and logs, and cancel an active scan from the web interface.
- Use the web interface in German, English, or Polish. It picks the first supported browser language and falls back to English. Reload the page after changing the browser language. Choose the OCR language separately in the scan profile.

[VERSION](VERSION) defines the version reported by the web server.

## Version history

### 1.4.1

- Added Docker Hub publication for ARM64. The Pi installer pulls the image matching the checked-out release, and the SSH updater builds the working checkout.
- Added GitHub Actions checks for pull requests and releases, including an image smoke test with synthetic OCR.
- Improved paper background whitening in color and grayscale scans.

### 1.4.0

- Moved the web interface, scanner button service, SANE proxy, and OCR worker into one Docker Compose service.
- Added a Docker installer for Raspberry Pi OS and Debian 13. It configures the iX500 USB rule, builds the image, and verifies HTTPS after startup. If the scanner is connected, it also verifies detection through SANE.
- Kept settings, credentials, certificates, and scan data on the host so they survive container replacement. The updater requires an idle scanner and queue and tries to restore the previous Docker release if verification fails.
- Removed the native ScanSnap systemd services and translated the project documentation into English.

### 1.3.0

- Added German, English, and Polish localization based on browser preferences.
- Standardized new diagnostic messages in English.
- Added an SSH updater that checks whether the scanner and queue are idle before deploying.

### 1.2.0

- Enabled HTTPS with an automatically generated self-signed certificate.
- Added an Apple Touch icon for browser bookmarks and home screens.

### 1.1.0

- Separated paper capture from OCR and upload so the scanner is available immediately after each batch.
- Added a persistent FIFO queue and worker that resume interrupted jobs after restart.
- Added job status to the web interface. Failed jobs retain their raw pages while later jobs continue.
- Updated the installer and uninstaller to handle the worker and queue. Updates preserve credentials and scan profiles.

## Scan workflow

`scanbd` handles the physical button. [scan.sh](scansnap/scan.sh) captures pages using the saved profile and hands them to the queue. [process.py](scansnap/process.py) removes blank pages, runs OCR with OCRmyPDF, and creates a searchable PDF. It uses the first plausible date in the text or today’s date. It generates a title from the sender and document type, with optional LLM-based title generation, and can upload the result via WebDAV.

The scan script stores raw pages and a snapshot of the active settings in `/var/lib/scansnap/queue/scansnap-pi-scan.*`, then releases the scanner. The worker processes batches in order. Each batch becomes a separate document. The web interface shows queued, active, completed, and failed jobs.

The queue survives restarts. Interrupted jobs run again, so an interruption immediately after an upload can leave a duplicate in Nextcloud. Failed jobs keep their raw pages, settings snapshot, and `process.log` for inspection. Incomplete and cancelled captures also remain available for inspection. A processing timeout of 30 minutes applies to each job.

Successful jobs discard their raw pages and settings snapshots. At startup and about once an hour, the worker removes status records and processing logs for successful jobs completed at least 30 days ago. The scan log, latest local test PDF, and uploaded PDFs remain available. Settings snapshots can contain credentials and are restricted to the service accounts.

## Install on a Raspberry Pi

Connect the iX500 by USB and run these commands on a Pi with 64-bit Raspberry Pi OS or Debian 13 (Trixie). Published images are available for `linux/arm64`.

```sh
sudo apt update
sudo apt install -y git
git clone --branch v1.4.1 https://github.com/daphink/Scansnap-Pi.git
cd Scansnap-Pi
sudo bash deploy/install.sh
```

The installer adds any missing Docker packages, configures USB access, pulls the matching image from [Docker Hub](https://hub.docker.com/r/daphink/scansnap-pi), and starts the container. On first startup the container generates a web password and a self-signed TLS certificate.

1. As an administrator on the Pi, read the password in `/etc/scansnap/web.env` and sign in at `https://<pi-hostname>:8080/`. Under **Settings**, enter the Nextcloud URL, user, and app password. The Nextcloud connection test checks the target folder with a temporary file.
2. Use the scanner check to verify that the container can see the iX500. Load paper for a test scan to create a local PDF with OCR. Use the Nextcloud scan action to upload the finished document.

The host’s udev rule grants group access to USB device `04c5:132b`. Docker mounts `/dev/bus/usb` so the container can handle changing device numbers. The container watches for the iX500 to reconnect and asks `scanbd` to discover it again. HTTPS is exposed on port 8080. The SANE proxy listens on the container’s loopback interface.

**Cancel scan** asks for confirmation, then stops the registered process group for the current capture. Remove any remaining paper from the feeder by hand. The privileged helper is limited to this action. Jobs already in the queue continue processing.

SANE uses the built-in `fujitsu` backend. Clients connect through `net:localhost` so `scanbm` can pause button polling and release the device during a scan. The web and button workflows use the same source, profile, resolution, page size, background smoothing, OCR language, and blank-page threshold. Blank-page detection uses pixel darkness and an OCR check. Auto mode captures in color, classifies each page, and crops to the content with a 6 mm margin. Uncertain pages stay grayscale. Automatic sizing uses the scanner’s edge cropping and length detection and can take longer when a full page must be buffered. Manual sizing uses the saved width and height. With paper smoothing enabled (the default), color and grayscale pages use the estimated paper tone to turn light, nearly neutral texture white before OCR. This also applies to pages classified as color or grayscale in Auto mode. Turn smoothing off to preserve faint pencil marks and photographic highlights. Black-and-white mode uses a slightly higher line-art threshold. Color and grayscale PDFs use JPEG quality 82. Black-and-white PDFs use lossless compression.

The web interface shows up to 120 timestamped entries from button and web scans, sorted newest first by default. The scan log is limited to 1 MiB. The self-signed certificate can trigger a browser warning on first use. Keep port 8080 on a trusted local network. The System, Light, and Dark themes are stored per browser.

## Docker bind mounts

The installer applies these bind mounts from [compose.yaml](compose.yaml).

| Host path | Container path | Access | Purpose |
| --- | --- | --- | --- |
| `/etc/scansnap` | `/etc/scansnap` | Read/write | Persistent scan and Nextcloud settings (`config.env`), web login (`web.env`), and TLS files (`tls/`) |
| `/var/lib/scansnap` | `/var/lib/scansnap` | Read/write | Persistent scan queue, logs, latest test PDF, and the shared scan lock |
| `/dev/bus/usb` | `/dev/bus/usb` | Read/write | USB device nodes for the scanner, including after it reconnects |
| `/etc/localtime` | `/etc/localtime` | Read-only | Host time zone |

Mount the entire configuration and data directories so the container can write settings and replace files. For a manual Compose setup, set `SCANNER_GID` to the host's `scanner` group ID and keep the USB device cgroup rule `c 189:* rw`. The installer configures the host USB rule and keeps file ownership consistent across updates.

## Update

On the Pi, fetch tags and check out the release you want to install. Use the matching Git tag for the installer and image.

```sh
git fetch --tags
git switch --detach v1.4.1
sudo bash deploy/install.sh --update
```

A failed image download leaves the running container in service. After switching, the installer checks HTTPS and, if connected, verifies discovery of the iX500 through `net:localhost:fujitsu:`. If verification fails, it tries to restore the previous local image. Settings, credentials, and certificates live in `/etc/scansnap` on the host. The queue, logs, and latest test PDF live under `/var/lib/scansnap`.

### Deploy a development checkout

Use `sudo bash deploy/install.sh --build` for a fresh installation built from source, or `sudo bash deploy/install.sh --update --build` for an existing installation. From a Mac checkout, use the following commands with an SSH alias named `scansnap-pi` and passwordless `sudo -n` on the Pi.

```sh
bash deploy/update.sh --check
bash deploy/update.sh
```

The SSH updater copies the working versions of Git-tracked deployment and application files and builds them on the Pi. Both update paths hold the shared scan lock and defer the update while paper is feeding or a job is waiting or being processed.

### Moving from a native installation

Version 1.4.0 supports updates for existing Docker installations. If you run an older version with native systemd services, plan a fresh Docker installation. Before retiring the native setup, let the scan queue finish and back up `/etc/scansnap` and `/var/lib/scansnap`. Keep those backups outside the live directories. They contain credentials and may contain raw scans. On the same Pi, stop the native ScanSnap services and free HTTPS port 8080 and the scanner before installing the container.

The installer requires the original Docker user and group mapping to reuse populated data directories. For a fresh Docker installation, start with clean live directories and re-enter your settings in the web interface. Keep the native backup for historical scans and logs.

## Uninstall

Run `sudo bash deploy/uninstall.sh` from the project directory on the Pi. The default uninstall removes the container, restores the previous USB rule, and keeps settings, credentials, and scan data. `--purge-data` deletes the live ScanSnap settings and scan data, including raw pages and the latest test PDF. Separate backups are retained. `--purge-packages` also removes eligible Docker packages installed by the installer if the engine is unused by other containers. `--yes` skips the confirmation prompt.

## Diagnostics and tests

Run these commands on the Pi. Listing the device leaves paper in the feeder.

```sh
sudo docker ps --filter name=scansnap-pi-scansnap-1
sudo docker logs --tail 100 scansnap-pi-scansnap-1
sudo docker exec scansnap-pi-scansnap-1 runuser -u scansnap -- scanimage -L
curl -k --max-time 5 https://127.0.0.1:8080/api/session
```

Docker regularly checks the HTTPS endpoint. The per-job `process.log` under `/var/lib/scansnap/queue/` shows processing details. The web interface displays raw diagnostic entries as recorded and translates queue statuses into the selected language. The web service accepts up to 16 simultaneous connections. The TLS handshake and HTTP headers share a five-second timeout.

Run the isolated image test from a checkout on the Pi to check D-Bus, device selection by the button script, HTTPS login, and OCR on a synthetic document.

```sh
sudo bash tests/docker-smoke.sh "$(sudo docker inspect -f '{{.Image}}' scansnap-pi-scansnap-1)"
```

For local tests, create a Python virtual environment, install `requirements.txt`, and run `python3 -m unittest discover -s tests -v`. The suite covers queue behavior, color classification, paper whitening, translation, and HTTPS. The HTTPS tests use OpenSSL, a loopback port, and temporary credentials.

The button pattern in [scanbd.conf](deploy/scanbd.conf) is `^scan.*`. Use `scanimage -A` in the container to inspect the backend’s available options.

## Publish a release

The [Docker image workflow](.github/workflows/docker.yml) runs the source tests and the synthetic image smoke test on an ARM64 runner for pull requests and pushes to `main`. A stable tag in the form `vX.Y.Z` on `main` triggers publication after the same checks pass.

Create the public Docker Hub repository `daphink/scansnap-pi` and save a Docker Hub personal access token with **Read & Write** permissions as the GitHub Actions repository secret `DOCKERHUB_TOKEN`. Update `VERSION` and the release notes on `main`, then tag that commit and push the tag.

```sh
version=$(cat VERSION)
git tag -a "v$version" -m "ScanSnap Pi $version"
git push origin "v$version"
```

The workflow publishes `daphink/scansnap-pi:X.Y.Z` and moves `latest` to the newest published version. The installer uses the versioned tag.

## Privacy and hardware testing

When `LLM_URL` is configured, the application sends OCR text to that endpoint to generate a title.

On an ARM64 Raspberry Pi with Debian 13, the container detected the iX500 through `net:localhost:fujitsu`. A duplex test through the authenticated web API captured two pages. The worker produced a searchable two-page PDF that was downloaded through the web interface. Hardware testing of the physical scan button and scanner reconnection inside a running container is pending.

## License

The ScanSnap Pi project code is licensed under the [MIT License](LICENSE). Packages included in the Docker image retain their respective licenses.
