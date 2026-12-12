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

### 1.6.1

- Restarted the scan button service when the iX500 reconnects so it can find the new USB device. The web service and OCR worker keep running.

### 1.6.0

- Published the web interface on standard HTTPS port 443 in both Compose configurations.
- Required a source build for managed development installations and updates.
- Reported a localized capture error when the scan script exits without a queue job ID.

### 1.5.0

- Added a standalone Compose file that pulls a published image and keeps settings and scan data under the project directory.
- The web interface requires the user to choose a password on first use. Existing installations keep their login.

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

`scanbd` handles the physical button. [scan.sh](scansnap/scan.sh) captures pages using the saved profile and hands them to the queue. [process.py](scansnap/process.py) removes blank pages, runs OCR with OCRmyPDF, and creates a searchable PDF. Tesseract reads a separate OCR image of each page ([ocr_image.py](scansnap/ocr_image.py): grayscale, at least 300 dpi, light noise smoothing, a 10 px white border, Sauvola binarisation) with the tessdata_best models for German and English; the PDF stores only the page image with the recognised text as an invisible layer. It uses the first plausible date in the text or today’s date. It generates a title from the sender and document type, with optional LLM-based title generation, and can upload the result via WebDAV.

The scan script stores raw pages and a snapshot of the active settings in `/var/lib/scansnap/queue/scansnap-pi-scan.*`, then releases the scanner. The worker processes batches in order. Each batch becomes a separate document. The web interface shows queued, active, completed, and failed jobs.

The queue survives restarts. Interrupted jobs run again, so an interruption immediately after an upload can leave a duplicate in Nextcloud. Failed jobs keep their raw pages, settings snapshot, and `process.log` for inspection. Incomplete and cancelled captures also remain available for inspection. A processing timeout of 30 minutes applies to each job.

Successful jobs discard their raw pages and settings snapshots, except for test scans kept for [comparing processing](#compare-processing-on-a-reference-set). At startup and about once an hour, the worker removes status records and processing logs for successful jobs completed at least 30 days ago. The scan log, latest local test PDF, and uploaded PDFs remain available. Settings snapshots can contain credentials and are restricted to the service accounts.

## Install on a Raspberry Pi

Use a Pi running 64-bit Raspberry Pi OS or Debian 13 (Trixie) with Docker Engine and Docker Compose installed. Published images are available for `linux/arm64`.

1. [Set up USB access](#usb-access) once on the Pi.
2. Save [the release Compose file](deploy/compose.release.yaml) as `~/docker/scansnap-pi/compose.yaml`. In the same directory, create a `.env` file with `SCANNER_GID` set to the numeric group ID from `getent group scanner`. If you use a different Pi hostname, set `TLS_HOST` in the same file.
3. In `~/docker/scansnap-pi/`, run `docker compose up -d`. Docker pulls the versioned image from [Docker Hub](https://hub.docker.com/r/daphink/scansnap-pi) and creates `config/` and `data/` if needed.
4. Open `https://<pi-hostname>/` on your trusted local network and set a web password immediately. The first visitor chooses it. ScanSnap Pi generates a self-signed TLS certificate on startup, so your browser may show a certificate warning.
5. Under **Settings**, enter the Nextcloud URL, user, and app password if you want to upload scans. The Nextcloud connection test checks the target folder with a temporary file. Use the scanner check to verify device detection before loading paper.

### USB access

As an administrator on the Pi, create the `scanner` group if it is missing. Save the [iX500 udev rule](deploy/99-scansnap-iX500.rules) as `/etc/udev/rules.d/99-scansnap-iX500.rules`, run `sudo udevadm control --reload-rules`, then connect or reconnect the scanner. Use the numeric group ID from `getent group scanner` in the Compose `.env` file.

The rule grants the group access to USB device `04c5:132b`. Docker mounts `/dev/bus/usb` so the container can handle changing device numbers. When the iX500 USB device changes, the container restarts `scanbd` once the scan lock is free. The SANE proxy listens on the container’s loopback interface.

**Cancel scan** asks for confirmation, then stops the registered process group for the current capture. Remove any remaining paper from the feeder by hand. The privileged helper is limited to this action. Jobs already in the queue continue processing.

SANE uses the built-in `fujitsu` backend. Clients connect through `net:localhost` so `scanbm` can pause button polling and release the device during a scan. The web and button workflows use the same source, profile, resolution, page size, storage level, OCR language, and blank-page threshold. Blank pages are judged after paper smoothing and show-through removal, before black-and-white conversion: a page is dropped only when practically no mark remains. Faint pencil notes, small stamps and single handwritten marks keep a page; dust specks, fold creases, punch holes and a 2 mm band along the sheet edges do not count. The blank-page threshold is the largest total mark area a dropped page may have (threshold / 12 mm², 0.5 mm² by default; 0 keeps every page). Each dropped page is logged as `Dropped blank page N` (capture order) in the job's processing log. If every page is blank, the job fails with "No pages found." Auto mode captures in color and chooses the page mode per page on the prepared page, so one PDF can mix color, grayscale and black-and-white pages. A page stays in color when it has colored paper or a colored detail of about 0.2 mm² or more, such as a small stamp, a pale mark or a blue signature; colored fringes along black text (misaligned color channels) do not count. It becomes grayscale when it has visible neutral midtones away from the edges of ink, such as a gray table grid, graphite or a grayscale picture. Only clearly printed black content on plain paper becomes black and white; uncertain pages keep more information. Automatic sizing uses the scanner’s edge cropping, straightening and length detection (`--swcrop --swdeskew=yes --ald` of the `fujitsu` backend), so each page keeps the sheet's real size and comes out straight; it can take longer when a full page must be buffered. The worker does not crop or straighten pages itself. Manual sizing uses the saved width and height. Auto is the default scan mode. Color and grayscale pages, including those classified as color or grayscale in Auto mode, always get paper smoothing: uneven shading and grain become an even paper tone (white paper becomes white, colored paper keeps its tone), fold creases (shadow bands across nearly the whole sheet that darken gradually over a few millimetres and end crisply at the fold line, such as on a folded letter) and the shading along the sheet edges (a curl shadow band and a dark line right at the edge) become plain paper, faint blurred show-through from the reverse side is removed, ink is normalized to a solid dark tone and lightly sharpened. Only paper-like areas change. Sharp faint marks such as pencil strokes and pale rules, also along or across a crease, highlighter, colored details and photos keep their tones, and these pages are never binarized. Black-and-white mode captures grayscale. The worker smooths the paper and converts each page, like the black-and-white pages of Auto mode, with an adaptive (Sauvola) threshold over about 2 mm: faint pencil marks and pale rules on plain paper stay black, and every tone darker than the former fixed threshold (150) stays black too.

The storage level trades file size against image detail: compact, balanced (the default) or maximum store color and grayscale pages as JPEG with quality 70, 85 or 95. OCRmyPDF keeps images lossless, so this JPEG encoding is the only lossy step. The resolution is the same in every level, and black-and-white pages are always stored as lossless JBIG2 (`jbig2enc`, no symbol coding). On the first start after an upgrade from 1.6 or earlier, the web service migrates `config.env`: it removes the former paper smoothing setting (`SCAN_SMOOTH_BACKGROUND`, `SCAN_REMOVE_BACKGROUND`), sets the balanced storage level and switches Color to Auto; deliberately chosen Gray and Lineart modes are kept. Queued documents keep the settings saved with them.

The web interface shows up to 120 timestamped entries from button and web scans, sorted newest first by default. The scan log is limited to 1 MiB. The self-signed certificate can trigger a browser warning on first use. Keep port 443 on a trusted local network. The System, Light, and Dark themes are stored per browser.

## Docker bind mounts

The [release Compose file](deploy/compose.release.yaml) uses these bind mounts. The relative paths are resolved from the directory containing `compose.yaml`.

| Host path | Container path | Access | Purpose |
| --- | --- | --- | --- |
| `./config` | `/etc/scansnap` | Read/write | Scan and Nextcloud settings (`config.env`), web password hash (`web.env`), and TLS files (`tls/`) |
| `./data` | `/var/lib/scansnap` | Read/write | Scan queue, logs, latest test PDF, kept raw test scans (`raw/`), and the shared scan lock |
| `/dev/bus/usb` | `/dev/bus/usb` | Read/write | USB device nodes for the scanner, including after it reconnects |
| `/etc/localtime` | `/etc/localtime` | Read-only | Host time zone |

Mount the entire configuration and data directories so the container can write settings and replace files. Keep the USB device cgroup rule `c 189:* rw` and the fixed service IDs for the lifetime of the installation.

## Update

In the web interface, check that the scanner is idle and the queue has no waiting or processing jobs. Change the image tag in `compose.yaml` and run `docker compose up -d` from the project directory. The two mounted folders persist. To roll back, select the previous release tag and run the same command. Docker Hub retains the two newest stable releases.

When updating a standalone installation from 1.5.0, change the saved Compose port mapping from `"8080:8080"` to `"443:8080"` before running `docker compose up -d`. Check that port 443 is available on the Pi. After the update, open `https://<pi-hostname>/`. If another service uses port 443, keep your existing host port and include it in the URL.

Docker Hub also provides `daphink/scansnap-pi:latest`, which follows the newest stable release. If you choose it, run `docker compose up -d --pull always` to fetch updates yourself, or use an external image updater. An external updater controls the restart timing and can interrupt an active scan.

### Deploy a development checkout

The managed installer requires `--build` for installations and updates. Run `sudo bash deploy/install.sh --build` for a fresh installation or `sudo bash deploy/install.sh --update --build` to update an existing managed deployment. From a Mac checkout, use the following commands with an SSH alias named `scansnap-pi` and passwordless `sudo -n` on the Pi.

```sh
bash deploy/update.sh --check
bash deploy/update.sh
```

The SSH updater copies the working versions of Git-tracked deployment and application files and builds them on the Pi. Both update paths hold the shared scan lock and defer the update while paper is feeding or a job is waiting or being processed.

## Uninstall

Run `docker compose down` in the project directory to remove the Compose container and network. Keep `config/` and `data/` if you want to reinstall with your existing settings and scans.

For a managed development deployment, `sudo bash deploy/uninstall.sh` removes the container, restores the previous USB rule, and keeps settings and scan data. Its optional `--purge-data` and `--purge-packages` flags remove persistent data and eligible Docker packages, respectively.

## Diagnostics and tests

Run these commands on the Pi. Listing the device leaves paper in the feeder.

```sh
sudo docker ps --filter name=scansnap-pi-scansnap-1
sudo docker logs --tail 100 scansnap-pi-scansnap-1
sudo docker exec scansnap-pi-scansnap-1 runuser -u scansnap -- scanimage -L
curl -k --max-time 5 https://127.0.0.1/api/session
```

Docker regularly checks the HTTPS endpoint. The per-job `process.log` under `data/queue/` shows processing details. The web interface displays raw diagnostic entries as recorded and translates queue statuses into the selected language. The web service accepts up to 16 simultaneous connections. The TLS handshake and HTTP headers share a five-second timeout.

Run the isolated image test from a checkout on the Pi to check D-Bus, device selection by the button script, HTTPS login, and OCR on a synthetic document. It also runs the page processing pipeline tests inside the image.

```sh
sudo bash tests/docker-smoke.sh "$(sudo docker inspect -f '{{.Image}}' scansnap-pi-scansnap-1)"
```

For local tests, create a Python virtual environment, install `requirements.txt`, and run `python3 -m unittest discover -s tests -v`. The suite covers queue behavior, paper smoothing, settings validation and migration, translation, and HTTPS. The HTTPS tests use OpenSSL, a loopback port, and temporary credentials.

The pipeline tests (`tests/test_pipeline*.py`) generate synthetic raw pages, run the page processing worker on them without uploading, and check the resulting PDF: page count and size, image encoding and page mode, JPEG quality per storage level, lossless JBIG2 for black-and-white pages, text layer, bytes per page, and measurements on the rendered page. A baseline test prints the current output for text, grayscale, color and mixed pages in each scan mode. `tests/test_pipeline_page_image.py` checks paper smoothing on shaded, grained, colored and show-through paper, and that faint marks, stamps and photos survive. `tests/test_pipeline_page_mode.py` checks the page mode Auto chooses for black text, gray grids, graphite, small stamps, blue signatures, colored paper, color fringes and a mixed batch, and that black and white keeps faint marks. These tests need Tesseract, OCRmyPDF, Poppler and pikepdf, so they skip locally when those are missing. The image smoke test runs them with the image's tools and fails instead of skipping.

### Compare processing on a reference set

Processing changes are judged on identical raw input instead of feeding paper again. The **Keep raw test scans** profile setting (`SCAN_KEEP_RAW=1`, off by default) copies the unprocessed pages of each *test* scan, with their capture settings in `settings.json`, to `/var/lib/scansnap/raw/YYYYMMDD-HHMMSS-XXXXXX/` (`data/raw/` on the host). The copy is outside the queue and its cleanup, and normal scans are never kept. Kept scans contain personal data: they stay on the Pi, never enter Git, and are deleted by hand.

[tests/compare.py](tests/compare.py) runs one or more page processing worker variants over a set of raw pages through the worker's no-upload path, one page per run, and reports per page the PDF bytes, Page mode and image encoding, OCR word accuracy against corrected ground-truth text, and processing time. For each page it writes a side-by-side view of the raw page and each variant's result at the same scale. Run `python3 tests/compare.py --help` for the options. `tests/test_pipeline_compare.py` exercises it on synthetic pages in the image smoke test.

To build the private reference set once (3–5 sheets, ideally a letter or invoice, a page with colour or a stamp, and a thin double-sided sheet; add typical documents later):

1. Enable **Keep raw test scans**, confirm paper is in the feeder, and start a **test scan** for each sheet in the web interface. Disable the setting afterwards.
2. On the Pi, rename the kept directories under `data/raw/` (for example `letter`, `stamp`, `thin-duplex`). For each page whose text should be measured, write the corrected text into `pNNNN.txt` next to `pNNNN.pnm`.
3. Copy the script into the container and compare, for example the installed worker with a modified `scansnap/process.py` copied to `/tmp/compare/` the same way:

```sh
tar -C tests -cf - pipeline.py compare.py | sudo docker exec -i scansnap-pi-scansnap-1 \
  sh -c 'mkdir -p /tmp/compare && tar -C /tmp/compare -xf - && chmod -R a+rX /tmp/compare'
sudo docker exec -w /tmp scansnap-pi-scansnap-1 runuser -u scansnap -- /opt/scansnap/venv/bin/python \
  /tmp/compare/compare.py /var/lib/scansnap/raw --output /var/lib/scansnap/comparison \
  --variant before /opt/scansnap/process.py --variant after /tmp/compare/process.py SCAN_MODE=Auto
```

The report is in `data/comparison/report.md` and `report.json`, the views in `data/comparison/views/`. Times measured on the Pi are the ones that count.

The button pattern in [scanbd.conf](deploy/scanbd.conf) is `^scan.*`. Use `scanimage -A` in the container to inspect the backend’s available options.

## Publish a release

The [Docker image workflow](.github/workflows/docker.yml) runs the source tests and the synthetic image smoke test on an ARM64 runner for pull requests and pushes to `main`. A stable tag in the form `vX.Y.Z` on `main` triggers publication after the same checks pass.

Create the public Docker Hub repository `daphink/scansnap-pi` and save a Docker Hub personal access token with **Read & Write** permissions as the GitHub Actions repository secret `DOCKERHUB_TOKEN`. On `main`, update `VERSION`, the release notes, and the default image tag in [the release Compose file](deploy/compose.release.yaml). Tag that commit and push the tag.

```sh
version=$(cat VERSION)
git tag -a "v$version" -m "ScanSnap Pi $version"
git push origin "v$version"
```

The workflow publishes `daphink/scansnap-pi:X.Y.Z`, moves `latest` to the newest published version, and deletes stable version tags older than the two newest. Give the cleanup step a Docker Hub personal access token with **Read, Write, Delete** permissions through the `DOCKERHUB_CLEANUP_TOKEN` repository secret. If the publishing token already has delete permission, the cleanup step can use `DOCKERHUB_TOKEN`.

To preview retention without publishing an image, run the **Docker image** workflow on `main` from GitHub Actions. Enable **Delete older Docker Hub release tags** to apply the policy manually.

## Privacy and hardware testing

When `LLM_URL` is configured, the application sends OCR text to that endpoint to generate a title.

On an ARM64 Raspberry Pi with Debian 13, the container detected the iX500 through `net:localhost:fujitsu`. A duplex test through the authenticated web API captured two pages. The worker produced a searchable two-page PDF that was downloaded through the web interface.

On 1.6.0, the SANE proxy found the iX500 after a USB disconnect and reconnect. The physical scan button required a container restart to work again. After the restart, a physical button test using the no-upload path produced a searchable one-page PDF. [USB reconnection follow-up](https://github.com/daphink/Scansnap-Pi/issues/16)

On 1.6.1, `scanbd` opened the new USB device after reconnecting the iX500, and SANE listed it through the loopback proxy. The container, web service, and OCR worker kept running. A physical button press after reconnecting produced a searchable one-page PDF using the no-upload path.

The backend straightening (`--swdeskew=yes`) replaces the worker's paper crop from the 1.7.0 development builds, which found no sheet edge on the iX500's white background, so a 3° skewed sheet stayed skewed. The option is offered by the iX500's backend, but straightening has not yet been checked on a real skewed sheet.

## License

The ScanSnap Pi project code is licensed under the [MIT License](LICENSE). Packages included in the Docker image retain their respective licenses.
