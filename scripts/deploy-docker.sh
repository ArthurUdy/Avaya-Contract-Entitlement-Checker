#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

HOST_IP="${HOST_IP:-$(hostname -I 2>/dev/null | awk '{print $1}')}"
HOST_IP="${HOST_IP:-127.0.0.1}"

if [[ ! -f "./certs/server.crt" || ! -f "./certs/server.key" ]]; then
  echo "TLS cert not found, generating self-signed cert for ${HOST_IP}..."
  ./scripts/gen-cert.sh ./certs "${HOST_IP}"
fi

mkdir -p ./data
chown "${APP_UID:-1000}:${APP_GID:-1000}" ./data 2>/dev/null || chmod 775 ./data || true

echo "==> Building and starting avaya-contract-checker Docker container..."
docker compose up -d --build --wait

echo "==> Container status:"
docker compose ps

echo "==> Health check (https://127.0.0.1:8443/health):"
curl -sk https://127.0.0.1:8443/health
echo ""
echo ""
echo "Ready! Open https://${HOST_IP}:8443/ in your browser."
echo "If colleagues on the intranet cannot connect, ensure firewall allows 8443/tcp:"
echo "  sudo ufw allow 8443/tcp"
