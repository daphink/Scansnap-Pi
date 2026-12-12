#!/bin/bash
# Exercise the built image without a USB device, the host configuration, or a network.
set -euo pipefail
image=${1:?Usage: bash tests/docker-smoke.sh IMAGE}
box=$(docker run -d --network none --hostname scansnap-pi --add-host scansnap-pi:127.0.0.1 --tmpfs /etc/scansnap \
  --tmpfs /var/lib/scansnap -e SCANNER_GID=105 -e SCANSNAP_UID=62000 -e SCANSNAP_GID=62000 \
  -e SANED_UID=62001 -e SANED_GID=62001 "$image")
trap 'docker rm -f "$box" >/dev/null' EXIT
scanbd_registered() {
  docker exec "$box" runuser -u saned -- dbus-send --system --print-reply \
    --dest=org.freedesktop.DBus / org.freedesktop.DBus.ListNames | grep -F 'de.kmux.scanbd.server'
}
for _ in {1..30}; do
  if scanbd_registered >/dev/null 2>&1; then break; fi
  sleep 1
done
scanbd_registered
# Record the scanner arguments of the real scan script with a stand-in scanimage that captures nothing.
docker exec -i "$box" sh -c 'mkdir -p /tmp/fake-sane && cat > /tmp/fake-sane/scanimage && chmod 755 /tmp/fake-sane/scanimage' <<'STUB'
#!/bin/sh
printf '%s\n' "$@" > /tmp/scanimage-args
exit 1
STUB
docker exec "$box" runuser -u scansnap -- env PATH=/tmp/fake-sane:/usr/sbin:/usr/bin:/sbin:/bin \
  /opt/scansnap/scan.sh --test >/dev/null 2>&1 || true
# Automatic sizing: the fujitsu backend crops to the sheet, straightens it and detects its length.
for arg in --swcrop --swdeskew=yes --ald; do
  docker exec "$box" grep -qxF -- "$arg" /tmp/scanimage-args || { echo "scanimage lacks $arg" >&2; exit 1; }
done
# Record the arguments from the real button wrapper in this disposable container.
docker exec -i "$box" sh -c 'cat > /opt/scansnap/scan.sh' <<'STUB'
#!/bin/bash
printf '%s\n' "$SANE_CONFIG_DIR" "$SCANBD_DEVICE" "$@" > /tmp/button-result
STUB
docker exec "$box" runuser -u saned -- env 'SCANBD_DEVICE=fujitsu:ScanSnap iX500:1234' \
  /opt/scansnap/scan-button.sh --test
for _ in {1..30}; do
  if docker exec "$box" test -s /tmp/button-result; then break; fi
  sleep 0.1
done
diff -u <(printf '%s\n' /etc/sane.d 'net:localhost:fujitsu:ScanSnap iX500:1234' --test) \
  <(docker exec "$box" cat /tmp/button-result)

docker exec -i "$box" runuser -u scansnap -- /opt/scansnap/venv/bin/python - <<'PY'
import subprocess
import tempfile
import time
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFont

session = requests.Session()
session.trust_env = False
session.verify = "/etc/scansnap/tls/web.crt"
url = "https://scansnap-pi:8080"
for attempt in range(20):
    try:
        response = session.get(f"{url}/api/session", timeout=3)
        response.raise_for_status()
        assert response.json() == {"authenticated": False, "setup_required": True}
        break
    except requests.ConnectionError:
        if attempt == 19:
            raise
        time.sleep(0.25)

password = "test password chosen on first use"
assert session.post(f"{url}/api/setup", json={"password": ""}, timeout=3).status_code == 400
response = session.post(f"{url}/api/setup", json={"password": password}, timeout=3)
response.raise_for_status()
assert response.json()["authenticated"]
assert session.post(f"{url}/api/setup", json={"password": "replacement"}, timeout=3).status_code == 409
session.post(f"{url}/api/logout", timeout=3).raise_for_status()
session.post(f"{url}/api/login", json={"password": password}, timeout=3).raise_for_status()

with tempfile.TemporaryDirectory() as name:
    directory = Path(name)
    page = Image.new("RGB", (1000, 1000), "white")
    draw = ImageDraw.Draw(page)
    font = ImageFont.load_default(size=40)
    for row in range(6):
        draw.text((80, 80 + 90 * row), "LOCAL DOCUMENT CHECK", font=font, fill="black")
    page.save(directory / "page.pnm", "PPM")
    target = directory / "test.pdf"
    subprocess.run(["/opt/scansnap/venv/bin/python", "process.py", name, "--no-upload", "--output", str(target)], check=True)
    assert target.read_bytes().startswith(b"%PDF-")
    assert "DOCUMENT" in subprocess.check_output(["pdftotext", str(target), "-"], text=True).upper()
PY

# Run the page processing worker end to end on synthetic pages with the image's OCR tools.
(cd "$(dirname "$0")" && tar -cf - pipeline.py compare.py test_pipeline*.py) | docker exec -i "$box" sh -c \
  'mkdir -p /tmp/scansnap-tests && tar -C /tmp/scansnap-tests --no-same-owner --warning=no-unknown-keyword -xf - \
   && chmod -R a+rX /tmp/scansnap-tests'
docker exec -w /tmp "$box" runuser -u scansnap -- env SCANSNAP_PIPELINE_REQUIRED=1 SCANSNAP_WORKER=/opt/scansnap/process.py \
  /opt/scansnap/venv/bin/python -m unittest discover -s /tmp/scansnap-tests -p 'test_pipeline*.py' -v
