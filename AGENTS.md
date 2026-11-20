# Agent Guide

## Project
ScanSnap Pi is a Raspberry Pi OS/Debian appliance for a Fujitsu ScanSnap iX500. A button or the authenticated web UI starts the same scan pipeline: `scanbd` -> `scansnap/scan.sh` -> OCR/PDF processing -> optional Nextcloud WebDAV upload.

## Pi access
- For updates from this checkout, use `bash deploy/update.sh`. Use `bash deploy/update.sh --check` to verify readiness. The updater transfers the working copies of Git-tracked runtime files, checks the queue, and holds the scan lock on the Pi.
- From this Mac, connect using the SSH alias `scansnap-pi`: `ssh -o BatchMode=yes scansnap-pi`. The alias is configured in the local SSH configuration; do not copy credentials or key material into this repository.
- The web UI is at `https://scansnap-pi:8080/`; installed application files are under `/opt/scansnap`.
- Passwordless `sudo -n` was available during deployment. Verify access before making privileged changes; never request passwords through agent tools.
- Before restarting services or deploying, check `/var/lib/scansnap/scan.lock` using `sudo -n flock -n /var/lib/scansnap/scan.lock -c true`. If busy, do not interrupt the scan without user confirmation. Hold the lock throughout deployment to prevent a new scan from starting.

## Scanner architecture
- Use SANE's built-in `fujitsu` backend; this project does not need a proprietary driver or firmware file.
- `scanbd` opens the scanner directly using `/etc/scanbd/dll.conf`. Keep it on `fujitsu`.
- Local SANE clients, including the web service, must use the `net` backend with `localhost`; Debian's `scanbm` proxy on `inetd` releases the scanner while a client scans. Do not bypass this with direct USB access from the web app.
- The iX500 USB rule is deliberately limited to vendor/product ID `04c5:132b` and group `scanner`.
- `scanbd` runs as Debian's `saned` account; the web service runs as `scansnap`. Both need the `scanner` group for the shared device/lock workflow.

## Configuration and secrets
- Runtime configuration is `/etc/scansnap/config.env`; web authentication is `/etc/scansnap/web.env`. Never commit, log, or print their contents or passwords.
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
- Keep scan temporary files under the `scansnap-pi-scan.*` prefix so uninstall only removes this application's leftovers.

## Installer lifecycle
- `deploy/install.sh` records original service/config state and package provenance before changing the Pi. Preserve this backup bookkeeping when adding installation steps.
- `deploy/uninstall.sh` restores backed-up SANE, inetd, udev, and service state. Package purging is opt-in; do not invoke uninstall or `--purge-packages` without an explicit user request.
- Use `sudo bash deploy/install.sh` and `sudo bash deploy/uninstall.sh` because synced filesystems may not preserve executable bits.
- Update `README.md` when installation behavior, ports, services, tests, or hardware status changes. Do not claim a scan works unless a real scan completes.

## Validation
Run focused checks after edits:

```sh
python3 -m py_compile scansnap/web.py scansnap/process.py
bash -n deploy/install.sh deploy/uninstall.sh scansnap/scan.sh
git diff --check
```

On the Pi, use `scanimage -L` as `scansnap` to verify the `net:localhost:fujitsu:...` path and inspect `systemctl status scansnap-web scanbd inetd`. Only run paper-feed tests with user confirmation and report hardware results separately from local UI tests.

## Agent skills

### Issue tracker

Issues and specs live in GitHub Issues for `daphink/Scansnap-Pi`. See `docs/agents/issue-tracker.md`.

### Domain docs

This is a single-context repository. See `docs/agents/domain.md`.
