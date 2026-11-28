# Distribute versioned ScanSnap Pi images on Docker Hub

Users install a **Published release** from its Git tag, and the Pi installer pulls the matching versioned image from the public Docker Hub repository so Raspberry Pis can install and update without building OCR dependencies. The installer assigns the downloaded image its own local tag before switching the container, which lets it recover the previous **Pi deployment** even when Docker Hub is unavailable. A **Development deployment** still builds the working checkout so unreleased changes can be tested on the Pi.

[ADR 0002](0002-install-published-releases-with-compose.md) replaces the installation path for new Pi deployments.
