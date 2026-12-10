#!/usr/bin/env bash
# Serve the LLM at https://llm.local. Run with sudo.
#   sudo bash scripts/setup-https.sh
# Safe to rerun: it keeps the CA, so devices that trust it still do, and issues
# a new server certificate. Rerun before that expires (the date is printed).
# The name itself is advertised by the va-mdns user service.
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo." >&2
  exit 1
fi
REPO="$(cd "$(dirname "$0")/.." && pwd)"
NAME=llm.local
CERT_DIR=/etc/ssl/llm-local

echo "==> Installing nginx and avahi-utils"
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
  nginx avahi-utils openssl

echo "==> Creating certificates"
install -d -m 755 "${CERT_DIR}"
WORK="$(mktemp -d)"
trap 'rm -rf "${WORK}"' EXIT
umask 077

# The name constraints mean devices that trust this CA trust it for llm.local
# only, so a leaked key could not be used to impersonate other sites.
if [[ ! -s "${CERT_DIR}/ca.key" || ! -s "${CERT_DIR}/ca.crt" ]]; then
  cat > "${WORK}/ca.cnf" <<CNF
[req]
distinguished_name = dn
x509_extensions = ext
prompt = no
[dn]
CN = ${NAME} local CA
[ext]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
nameConstraints = critical,permitted;DNS:${NAME},excluded;IP:0.0.0.0/0.0.0.0,excluded;IP:0:0:0:0:0:0:0:0/0:0:0:0:0:0:0:0
CNF
  openssl req -x509 -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \
    -nodes -sha256 -days 3650 -config "${WORK}/ca.cnf" \
    -keyout "${WORK}/ca.key" -out "${WORK}/ca.crt"
  install -m 600 "${WORK}/ca.key" "${CERT_DIR}/ca.key"
  install -m 644 "${WORK}/ca.crt" "${CERT_DIR}/ca.crt"
fi

# Apple devices reject server certificates valid for more than 825 days.
cat > "${WORK}/server.ext" <<EXT
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = DNS:${NAME}
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
EXT
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
  -subj "/CN=${NAME}" -keyout "${WORK}/server.key" -out "${WORK}/server.csr"
openssl x509 -req -sha256 -days 820 -in "${WORK}/server.csr" \
  -CA "${CERT_DIR}/ca.crt" -CAkey "${CERT_DIR}/ca.key" \
  -set_serial "0x$(openssl rand -hex 16)" \
  -extfile "${WORK}/server.ext" -out "${WORK}/server.crt"
openssl verify -CAfile "${CERT_DIR}/ca.crt" "${WORK}/server.crt"
install -m 600 "${WORK}/server.key" "${CERT_DIR}/server.key"
install -m 644 "${WORK}/server.crt" "${CERT_DIR}/server.crt"

echo "==> Configuring nginx"
# nginx sends the API key for clients on the LAN (see nginx-llm.conf), so it
# keeps a copy. Rerun this after changing LLAMA_API_KEY in .env.
key="$(sed -n 's/^LLAMA_API_KEY=//p' "${REPO}/.env" 2>/dev/null | tail -n 1)"
key="${key%\"}"; key="${key#\"}"; key="${key%\'}"; key="${key#\'}"
if [[ -z "${key}" || "${key}" == change-me ]]; then
  echo "Set LLAMA_API_KEY in ${REPO}/.env first." >&2
  exit 1
fi
if [[ ! "${key}" =~ ^[A-Za-z0-9._~+/=-]+$ ]]; then
  echo "LLAMA_API_KEY may only use letters, digits and ._~+/=- here." >&2
  exit 1
fi
printf '1 "Bearer %s";\n' "${key}" > "${WORK}/llm-local-key.conf"
install -m 600 "${WORK}/llm-local-key.conf" /etc/nginx/llm-local-key.conf
install -m 644 "${REPO}/config/nginx-llm.conf" /etc/nginx/sites-available/llm-local
ln -sfn ../sites-available/llm-local /etc/nginx/sites-enabled/llm-local
# The packaged welcome page; only the link goes, the file stays.
if [[ -L /etc/nginx/sites-enabled/default ]]; then
  rm /etc/nginx/sites-enabled/default
fi
nginx -t
systemctl enable nginx
systemctl restart nginx

echo "==> Done"
openssl x509 -in "${CERT_DIR}/server.crt" -noout -enddate
echo "CA to trust on each device: http://${NAME}/ca.crt"
openssl x509 -in "${CERT_DIR}/ca.crt" -noout -fingerprint -sha256
