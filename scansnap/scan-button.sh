#!/bin/bash
# Let scanbd finish its button action before scanbm requests the scanner.
export SANE_CONFIG_DIR=/etc/sane.d
case "${SCANBD_DEVICE:-}" in
  fujitsu:*) export SCANBD_DEVICE="net:localhost:$SCANBD_DEVICE" ;;
esac
exec /usr/bin/setsid --fork /opt/scansnap/scan.sh "$@"
