FROM debian:trixie-slim

LABEL org.opencontainers.image.source="https://github.com/daphink/Scansnap-Pi" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONUNBUFFERED=1

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates dbus dbus-bin jbig2 ocrmypdf openbsd-inetd openssl pngquant poppler-utils procps \
        python3-img2pdf python3-pil python3-requests python3-venv sane-utils scanbd \
        sudo tesseract-ocr-deu tesseract-ocr-eng tini util-linux \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/scansnap
COPY requirements.txt ./
RUN python3 -m venv --system-site-packages venv && venv/bin/pip install --no-cache-dir -r requirements.txt

COPY scansnap/*.py scansnap/*.sh ./
COPY ui/ ./ui/
COPY LICENSE VERSION ./
COPY deploy/scanbd.conf /etc/scanbd/scanbd.conf
COPY deploy/config.env.example ./config.env.example
COPY deploy/scansnap-reset.py /usr/local/sbin/scansnap-reset
COPY deploy/scansnap-reset.sudoers /etc/sudoers.d/scansnap-reset
COPY docker/entrypoint.sh /usr/local/sbin/scansnap-entrypoint
COPY docker/usb-monitor.py /usr/local/lib/scansnap/usb-monitor.py
RUN chmod 755 /opt/scansnap ui ui/locales /usr/local/lib/scansnap \
    && chmod 644 *.py LICENSE VERSION config.env.example ui/*.* ui/locales/*.json /etc/scanbd/scanbd.conf /usr/local/lib/scansnap/usb-monitor.py \
    && chmod 755 scan.sh scan-button.sh /usr/local/sbin/scansnap-reset /usr/local/sbin/scansnap-entrypoint \
    && chmod 440 /etc/sudoers.d/scansnap-reset && visudo -cf /etc/sudoers.d/scansnap-reset \
    && rm -f /var/lib/dbus/machine-id /etc/machine-id \
    && printf 'fujitsu\n' > /etc/scanbd/dll.conf \
    && printf 'net\n' > /etc/sane.d/dll.conf \
    && printf 'connect_timeout = 3\nlocalhost\n' > /etc/sane.d/net.conf \
    && printf '127.0.0.1:sane-port stream tcp nowait saned:scanner /usr/sbin/scanbm scanbm\n' > /etc/inetd.conf

EXPOSE 8080
HEALTHCHECK --interval=20s --timeout=6s --start-period=20s --retries=3 \
    CMD ["/usr/bin/python3", "-c", "import json, ssl, urllib.request; response = urllib.request.urlopen('https://127.0.0.1:8080/api/session', context=ssl._create_unverified_context(), timeout=4); assert 'authenticated' in json.load(response)"]
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/sbin/scansnap-entrypoint"]
