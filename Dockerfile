# BRIDGE server image, for hosting it on the web (Render, Fly.io, any Docker host).
#
# Ubuntu 24.04 because its python3-louis package (liblouis 3.29) is built for the same
# Python 3.12 that BRIDGE is developed and tested on. liblouis has no pip wheel, so the
# venv is created with --system-site-packages to see the apt-installed bindings.
#
# A hosted server has no braille display plugged into it, so this image uses only the
# virtual braille board. Braille readers use their own screen reader and display
# (VoiceOver, JAWS, NVDA) through the web page. For a kiosk with a display on USB,
# run BRIDGE directly on Linux with BRLTTY instead (see docs/HARDWARE.md).
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      python3 python3-venv python3-louis liblouis-data ffmpeg ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN python3 -m venv --system-site-packages /venv \
 && /venv/bin/pip install --no-cache-dir -r requirements.txt

COPY bridge ./bridge
COPY static ./static

# Run as an unprivileged user
RUN useradd --system --uid 10001 bridge
USER bridge

ENV BRIDGE_HOST=0.0.0.0 \
    BRIDGE_BRAILLE_ADAPTERS=simulator \
    FORWARDED_ALLOW_IPS=*
# Render and most hosts set PORT; BRIDGE reads it. 8000 when run locally.
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python3 -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/api/health')" || exit 1
CMD ["/venv/bin/python", "-m", "bridge"]
