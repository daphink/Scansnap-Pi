# Install published ScanSnap Pi releases with Docker Compose

A new **Pi deployment** uses a standalone `compose.yaml` to pull a **Published release** directly from Docker Hub on a Pi with Docker and Compose. The recommended layout is `~/docker/scansnap-pi/` with `./config` and `./data` as separate bind mounts so settings, credentials, and scan data survive container replacement.

The managed installer is reserved for **Development deployments** and requires `--build` when installing or updating. It can still update an existing managed deployment in place using its saved identity mapping and application data.

The host needs a one-time `scanner` group and a udev rule that grants it access to the iX500 (`04c5:132b`). The Compose file uses the host's scanner group ID and mounts `/dev/bus/usb` so changing USB device numbers are visible, while the scanner services can keep running under their dedicated accounts without privileged container mode.

The documented update uses `docker compose up -d` after changing a fixed image tag and checking that the scanner and queue are idle. A fixed tag makes it possible to select the previous release again. The `latest` tag follows the newest stable release for users who opt into automatic updates, whose timing is controlled by their updater.

On a fresh installation, the first visitor to the web interface must set a password before accessing scans or settings. The server accepts this setup once and stores a salted password hash in the configuration mount. Existing web passwords still work.
