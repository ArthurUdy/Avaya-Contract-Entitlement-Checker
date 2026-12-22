#!/usr/bin/env bash
set -euo pipefail

# Generate a self-signed TLS certificate valid for intranet IP access (no domain needed).
CERT_DIR="${1:-./certs}"
DEFAULT_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
IP_ADDR="${2:-${DEFAULT_IP:-127.0.0.1}}"
DAYS="${3:-825}"

mkdir -p "$CERT_DIR"
chmod 700 "$CERT_DIR"

CONF_FILE="$(mktemp)"
trap 'rm -f "$CONF_FILE"' EXIT

cat > "$CONF_FILE" <<EOF
[req]
default_bits = 2048
prompt = no
default_md = sha256
distinguished_name = dn
x509_extensions = v3_req

[dn]
CN = ${IP_ADDR}
O = Avaya GSS Internal Demo

[v3_req]
subjectAltName = @alt_names
keyUsage = digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth

[alt_names]
IP.1 = ${IP_ADDR}
IP.2 = 127.0.0.1
DNS.1 = localhost
EOF

openssl req -x509 -nodes -newkey rsa:2048 \
  -days "$DAYS" \
  -keyout "$CERT_DIR/server.key" \
  -out "$CERT_DIR/server.crt" \
  -config "$CONF_FILE"

chmod 600 "$CERT_DIR/server.key"
chmod 644 "$CERT_DIR/server.crt"

echo "Generated self-signed TLS certificate in $CERT_DIR for IP=${IP_ADDR}, 127.0.0.1, localhost"
openssl x509 -in "$CERT_DIR/server.crt" -noout -subject -dates -ext subjectAltName
