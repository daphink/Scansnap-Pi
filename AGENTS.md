# Agent Guide

## Project
ScanSnap Pi runs in a Docker Compose container on Raspberry Pi OS/Debian with a USB-connected Fujitsu ScanSnap iX500. The scanner button and authenticated web UI start the same scan pipeline: `scanbd` -> `scansnap/scan.sh` -> OCR/PDF processing -> optional Nextcloud WebDAV upload.

## Pi access
- For managed development deployments from this checkout, use `bash deploy/update.sh`. Use `bash deploy/update.sh --check` to verify readiness. The updater transfers the working copies of Git-tracked runtime files, checks the queue, and holds the scan lock on the Pi.
- The updater manages Docker releases and attempts to restore the previous release on a failed update. Configuration, credentials, queue and scan lock use persistent host bind mounts.
- From this Mac, connect using the SSH alias `scansnap-pi`: `ssh -o BatchMode=yes scansnap-pi`. The alias is configured in the local SSH configuration; do not copy credentials or key material into this repository.
- The web UI is at `https://scansnap-pi/` on host port 443. The web service listens on container port 8080, and application files are under `/opt/scansnap`.
- Passwordless `sudo -n` was available during deployment. Verify access before making privileged changes; never request passwords through agent tools.
- Before restarting the container or deploying, use `sudo -n flock -n <host-scan-lock> -c true` and check that the queue is idle. The host lock is `data/scan.lock` under the standalone Compose project or `/var/lib/scansnap/scan.lock` for a managed development deployment. If busy, do not interrupt the scan without user confirmation. Hold the lock throughout deployment to prevent a new scan from starting.

## Scanner architecture
- Use SANE's built-in `fujitsu` backend; this project does not need a proprietary driver or firmware file.
- `scanbd` opens the scanner directly using `/etc/scanbd/dll.conf`. Keep it on `fujitsu`.
- Local SANE clients, including the web service, must use the `net` backend with `localhost`; Debian's `scanbm` proxy on `inetd` releases the scanner while a client scans. Do not bypass this with direct USB access from the web app.
- The host udev rule is limited to the iX500 USB ID `04c5:132b` and group `scanner`. Preserve the host scanner GID inside the container. Compose mounts `/dev/bus/usb` and permits USB character devices with major 189 so re-enumerated nodes are visible.
- Inside the container, `scanbd` uses Debian’s `saned` account and the web service uses `scansnap`. Both need the `scanner` group for the shared device/lock workflow.

## Configuration and secrets
- Inside the container, runtime configuration is `/etc/scansnap/config.env` and web authentication is `/etc/scansnap/web.env`. Never commit, log, or print their contents or passwords.
- `scansnap/web.py` owns the authenticated API and serves `/opt/scansnap/ui/index.html` plus `/app.js`. Keep its Content-Security-Policy aligned with CDN/import-map changes.
- `ui/app.js` is the React/HTM application, loaded from the Tailwind CDN and ESM CDN. Keep the UI's single Geist font family and test saved settings/API flows when changing it.
- OCR text is sent to an LLM only when explicitly configured with `LLM_URL`; preserve that opt-in behavior.

## Web UI languages
- Keep German, English and Polish UI and API text in `ui/locales/de.json`, `en.json` and `pl.json`. Give each message a stable key and use the same named placeholders in every catalog. Include tooltips, accessibility labels, errors and the no-JavaScript message.
- Use `t(key, values)` in `ui/app.js` and `Message(key, **values)` in `scansnap/web.py`. Resolve shared job and scanner messages when serving the request. Keep raw diagnostic output, configuration values, folder names and OCR language codes intact.
- Write new scan and service diagnostics in English. When changing scan subprocess output, check the event prefixes used by `scan_progress` and `run_scan` in `scansnap/web.py`.
- Select the display language from the browser's ordered `Accept-Language` preferences, including regional variants. Use English as the fallback. Use the selected locale for date/time display and sorting.
- To add a language, copy a complete catalog, register its base language code in `LANGUAGES` in `scansnap/web.py`, and include the new file in Git so the updater packages it. Run `python3 -m unittest discover -s tests -v` to check catalog parity, negotiation and localized API responses.

## Scan safety
- Button scans and web scans share `/opt/scansnap/scan.sh` and its `flock` lock. Keep test scans on the no-upload path.
- A physical scan feeds paper. Do not start a test or upload scan unless the user has asked for it and confirmed paper is ready.
- Keep scan temporary files under the `scansnap-pi-scan.*` prefix.

## Installer lifecycle
- Install published releases with the standalone Compose file as documented in `README.md`. Use `sudo bash deploy/install.sh --build` for managed development deployments. Keep managed host USB configuration, package provenance and Docker release bookkeeping under `/var/lib/scansnap-install`. Preserve these records across upgrades.
- Use `sudo bash deploy/uninstall.sh` only for a managed development deployment and when the user explicitly requests removal. Keep purge of application data and packages opt-in.
- Update `README.md` when installation behavior, ports, services, tests, or hardware status changes. Do not claim a scan works unless a real scan completes.

## Validation
Run focused checks after edits:

```sh
python3 -m py_compile scansnap/web.py scansnap/process.py scansnap/scan_queue.py docker/usb-monitor.py
for file in deploy/*.sh docker/*.sh scansnap/*.sh tests/*.sh; do bash -n "$file" || exit 1; done
python3 -m unittest discover -s tests -v
git diff --check
```

On the Pi, inspect Docker health and use `sudo -n docker exec scansnap-pi-scansnap-1 runuser -u scansnap -- scanimage -L` to verify the `net:localhost:fujitsu:...` path. `tests/docker-smoke.sh IMAGE` validates a built image using synthetic input and temporary storage. Only run paper-feed tests with user confirmation and report hardware results separately from local UI tests.

## Agent skills

### Issue tracker

Issues and specs live in GitHub Issues for `daphink/Scansnap-Pi`. When the user confirms the outcome of `grill-with-docs`, publish the agreed tasks directly to GitHub. See `docs/agents/issue-tracker.md`.

### Domain docs

This is a single-context repository. See `docs/agents/domain.md`.
