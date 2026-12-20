#!/usr/bin/env bash
# Self-signed HTTPS certificate so a phone/tablet/second laptop on your LAN can use its camera.
# Browsers only allow cameras on https:// or http://localhost.
# Usage: scripts/make_cert.sh [LAN-IP]   (defaults to this machine's first LAN address)
set -euo pipefail
IP="${1:-$(hostname -I 2>/dev/null | awk '{print $1}')}"
mkdir -p certs
openssl req -x509 -newkey rsa:2048 -nodes -days 30 \
  -keyout certs/bridge.key -out certs/bridge.crt \
  -subj "/CN=BRIDGE local" \
  -addext "subjectAltName=DNS:localhost,IP:127.0.0.1${IP:+,IP:$IP}"
echo "Created certs/bridge.crt for localhost${IP:+ and $IP}."
echo "Run:  python -m bridge --https --host 0.0.0.0   then open https://${IP:-<this-ip>}:8000 and accept the warning."
