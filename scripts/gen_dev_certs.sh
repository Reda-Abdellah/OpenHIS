#!/usr/bin/env bash
# ── gen_dev_certs.sh ──────────────────────────────────────────────────────────
# Generates a self-signed TLS certificate + key for the public address of the
# platform. nginx serves HTTPS with it; the production override
# (compose/overrides/production.yml) also mounts it into Keycloak.
#
# Usage:  scripts/gen_dev_certs.sh [name or IPv4 address]   (default: localhost)
# Output: infra/ssl/tls.crt and infra/ssl/tls.key (gitignored), REPLACING the
#         ones already there. `opm init` and `opm set-address` call this script
#         only when there are none.
#
# ⚠️  Browsers warn about a self-signed certificate. Use one issued by a
#     recognised authority, or the hospital's own, in production.
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SSL_DIR="${SSL_DIR:-${REPO_ROOT}/infra/ssl}"
HOST="${1:-localhost}"

if [[ "${HOST}" =~ ^[0-9.]+$ ]]; then
    SAN="IP:${HOST}"
else
    SAN="DNS:${HOST}"
fi

mkdir -p "${SSL_DIR}"

# umask: the key is never readable by others, not even for an instant.
(umask 077; openssl req -x509 -newkey rsa:2048 -nodes \
    -days 365 \
    -keyout "${SSL_DIR}/tls.key" \
    -out "${SSL_DIR}/tls.crt" \
    -subj "/CN=OpenHIS (self-signed)" \
    -addext "subjectAltName=${SAN},DNS:localhost")
chmod 644 "${SSL_DIR}/tls.crt"

echo "Generated:"
echo "  ${SSL_DIR}/tls.crt"
echo "  ${SSL_DIR}/tls.key (mode 600)"
echo "Valid for 365 days — ${SAN}, DNS:localhost"
