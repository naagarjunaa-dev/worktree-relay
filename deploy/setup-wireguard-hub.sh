#!/usr/bin/env bash
set -euo pipefail

# Generates WireGuard hub-and-spoke configs for:
#   - Tiny public VPS relay hub : 10.100.0.254/24
#   - Laptop (Worktree Relay)   : 10.100.0.1/24
#   - Phone (mobile PWA client) : 10.100.0.2/32
#
# Output files live strictly in /tmp/worktree-relay-wg (never inside this repo).

if [[ $# -lt 1 || -z "${1:-}" ]]; then
  echo "Usage: $0 <VPS_PUBLIC_IP> [WG_PORT=51820]" >&2
  exit 1
fi

VPS_IP="$1"
WG_PORT="${2:-51820}"
OUT_DIR="/tmp/worktree-relay-wg"

if ! command -v wg >/dev/null 2>&1; then
  echo "ERROR: wireguard-tools ('wg') not installed." >&2
  exit 1
fi

umask 077
mkdir -p "${OUT_DIR}"

vps_priv="$(wg genkey)"
vps_pub="$(printf '%s' "${vps_priv}" | wg pubkey)"

laptop_priv="$(wg genkey)"
laptop_pub="$(printf '%s' "${laptop_priv}" | wg pubkey)"

phone_priv="$(wg genkey)"
phone_pub="$(printf '%s' "${phone_priv}" | wg pubkey)"

cat > "${OUT_DIR}/vps-wg0.conf" <<EOF
[Interface]
Address = 10.100.0.254/24
ListenPort = ${WG_PORT}
PrivateKey = ${vps_priv}
PostUp = sysctl -w net.ipv4.ip_forward=1
PostDown = sysctl -w net.ipv4.ip_forward=0

# Laptop (Worktree Relay Host)
[Peer]
PublicKey = ${laptop_pub}
AllowedIPs = 10.100.0.1/32

# Phone (Mobile Browser)
[Peer]
PublicKey = ${phone_pub}
AllowedIPs = 10.100.0.2/32
EOF

cat > "${OUT_DIR}/laptop-wg0.conf" <<EOF
[Interface]
Address = 10.100.0.1/24
PrivateKey = ${laptop_priv}

[Peer]
PublicKey = ${vps_pub}
Endpoint = ${VPS_IP}:${WG_PORT}
AllowedIPs = 10.100.0.0/24
PersistentKeepalive = 25
EOF

cat > "${OUT_DIR}/phone-wg0.conf" <<EOF
[Interface]
Address = 10.100.0.2/32
PrivateKey = ${phone_priv}

[Peer]
PublicKey = ${vps_pub}
Endpoint = ${VPS_IP}:${WG_PORT}
AllowedIPs = 10.100.0.0/24
PersistentKeepalive = 25
EOF

chmod 600 "${OUT_DIR}"/*.conf

echo "Generated WireGuard hub configs (mode 0600) in ${OUT_DIR}:"
echo "  1) Copy ${OUT_DIR}/vps-wg0.conf    -> /etc/wireguard/wg0.conf on VPS (open UDP ${WG_PORT}) & run: sudo wg-quick up wg0"
echo "  2) Copy ${OUT_DIR}/laptop-wg0.conf -> /etc/wireguard/wg0.conf on Laptop & run: sudo wg-quick up wg0"
echo "  3) Import ${OUT_DIR}/phone-wg0.conf into the WireGuard mobile app"

if command -v qrencode >/dev/null 2>&1; then
  echo ""
  echo "Phone WireGuard QR Code:"
  qrencode -t ansiutf8 < "${OUT_DIR}/phone-wg0.conf"
fi
