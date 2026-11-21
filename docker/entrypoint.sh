#!/bin/bash
set -euo pipefail
umask 0027

# Match the numeric owners of bind-mounted files and the host's USB device.
# shadow-utils rejects IDs already assigned to another account.
: "${SCANNER_GID:?The host scanner group ID is required}"
groupmod -g "$SCANNER_GID" scanner
if [ -n "${SANED_GID:-}" ]; then groupmod -g "$SANED_GID" saned; fi
if [ -n "${SANED_UID:-}" ]; then usermod -u "$SANED_UID" saned; fi
if ! getent group scansnap >/dev/null; then
  groupadd --system ${SCANSNAP_GID:+--gid "$SCANSNAP_GID"} scansnap
fi
if ! id scansnap >/dev/null 2>&1; then
  useradd --system ${SCANSNAP_UID:+--uid "$SCANSNAP_UID"} --gid scansnap --groups scanner \
    --no-create-home --home-dir /var/lib/scansnap --shell /usr/sbin/nologin scansnap
fi
usermod -aG scanner saned

as_app=(setpriv --reuid=scansnap --regid=scanner --groups=scansnap,scanner)
config=/etc/scansnap
data=/var/lib/scansnap
# Initialize credentials only on the first start with an empty config mount.
if [ -z "$(ls -A "$config")" ]; then
  install -o scansnap -g scanner -m 640 /opt/scansnap/config.env.example "$config/config.env"
  install -d -m 750 -o root -g scansnap "$config/tls"
  (umask 077; printf 'SCANSNAP_WEB_PASSWORD=%s\n' "$(openssl rand -hex 24)" > "$config/web.env")
  openssl req -x509 -newkey rsa:2048 -nodes -days 825 -subj "/CN=${TLS_HOST:-scansnap-pi}" \
    -addext "subjectAltName=DNS:${TLS_HOST:-scansnap-pi},DNS:${TLS_HOST:-scansnap-pi}.local" \
    -keyout "$config/tls/web.key" -out "$config/tls/web.crt"
  chown root:scansnap "$config/web.env" "$config/tls/"web.{crt,key}
  chmod 640 "$config/web.env" "$config/tls/"web.{crt,key}
  chown scansnap:scanner "$config"
  chmod 2750 "$config"
fi
if [ -z "$(ls -A "$data")" ]; then
  chown scansnap:scanner "$data"
  chmod 2770 "$data"
fi
# On managed installations the deployer already holds this inode during startup.
# Create missing children as the service user; never replace an existing lock.
(umask 0007; exec "${as_app[@]}" bash -ec '
  mkdir -p /var/lib/scansnap/test /var/lib/scansnap/queue
  test -e /var/lib/scansnap/scan.lock || : >> /var/lib/scansnap/scan.lock
')

# A dedicated bus coordinates scanbd and scanbm without using the host bus.
install -d -m 755 /run/dbus
rm -f /run/dbus/pid /run/dbus/system_bus_socket
dbus-uuidgen --ensure=/etc/machine-id
dbus-daemon --system --nofork --nopidfile &
bus_pid=$!
for _ in {1..50}; do
  [ -S /run/dbus/system_bus_socket ] && break
  sleep 0.1
done
runuser -u saned -- dbus-send --system --print-reply --dest=org.freedesktop.DBus / org.freedesktop.DBus.ListNames >/dev/null
SANE_CONFIG_DIR=/etc/scanbd /usr/sbin/scanbd -f -c /etc/scanbd/scanbd.conf &
scanner_pid=$!
/usr/sbin/inetd -i /etc/inetd.conf &
inetd_pid=$!
python3 /usr/local/lib/scansnap/usb-monitor.py "$scanner_pid" &
monitor_pid=$!
"${as_app[@]}" /opt/scansnap/venv/bin/python /opt/scansnap/web.py &
web_pid=$!
(umask 0007; exec "${as_app[@]}" /opt/scansnap/venv/bin/python /opt/scansnap/scan_queue.py worker) &
worker_pid=$!
services=("$bus_pid" "$scanner_pid" "$inetd_pid" "$monitor_pid" "$web_pid" "$worker_pid")
trap 'kill "${services[@]}" 2>/dev/null || true; wait || true' EXIT
trap 'exit 0' TERM INT
wait -n "${services[@]}" || true
echo "A ScanSnap service exited. Restarting the container." >&2
exit 1
