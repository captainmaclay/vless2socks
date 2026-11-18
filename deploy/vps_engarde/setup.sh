#!/usr/bin/env bash
# Packet duplication through your VPS (engarde + WireGuard) for vless2socks.
# Installs on a Debian/Ubuntu VPS (amd64): WireGuard server wg0, engarde-server in front of it, NAT, systemd units.
#
# Keys come from the client: on Windows run
#   python -m vless2socks.dup_vps_model gen-keys
#   python -m vless2socks.dup_vps_model wg-server --wan eth0   > wg0.conf
#   python -m vless2socks.dup_vps_model engarde-yml           > engarde.yml
# copy both files next to this script on the VPS and run:  sudo bash setup.sh
# Without wg0.conf the script generates server keys itself and prints what to put into dup_vps.json.
#
# Env overrides: ENGARDE_PORT (59401), WG_PORT (51820), WAN (auto), WG_NET (10.77.0.1/24), CLIENT_IP (10.77.0.2),
#                CLIENT_PUB (client public key, when wg0.conf is not given)
set -euo pipefail

ENGARDE_URL="https://porech.github.io/engarde/master/linux/amd64/engarde-server"
ENGARDE_PORT="${ENGARDE_PORT:-59401}"
WG_PORT="${WG_PORT:-51820}"
WG_NET="${WG_NET:-10.77.0.1/24}"
CLIENT_IP="${CLIENT_IP:-10.77.0.2}"
WAN="${WAN:-$(ip -4 route show default | awk '{for(i=1;i<=NF;i++) if($i=="dev"){print $(i+1); exit}}')}"
HERE="$(cd "$(dirname "$0")" && pwd)"

[ "$(id -u)" = 0 ] || { echo "run as root (sudo bash setup.sh)"; exit 1; }
[ -n "$WAN" ] || { echo "cannot find the internet interface: set WAN=eth0"; exit 1; }

echo "== packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq wireguard-tools iptables curl ca-certificates >/dev/null

echo "== engarde-server"
curl -fsSL "$ENGARDE_URL" -o /usr/local/bin/engarde-server.new
chmod 755 /usr/local/bin/engarde-server.new
mv -f /usr/local/bin/engarde-server.new /usr/local/bin/engarde-server
mkdir -p /etc/engarde
if [ -f "$HERE/engarde.yml" ]; then
    install -m 644 "$HERE/engarde.yml" /etc/engarde/engarde.yml
else
    cat > /etc/engarde/engarde.yml <<YML
server:
  description: "vless2socks dup"
  listenAddr: "0.0.0.0:${ENGARDE_PORT}"
  dstAddr: "127.0.0.1:${WG_PORT}"
  clientTimeout: 30
  writeTimeout: 10
YML
fi

echo "== WireGuard wg0"
mkdir -p /etc/wireguard
chmod 700 /etc/wireguard
if [ -f "$HERE/wg0.conf" ]; then
    install -m 600 "$HERE/wg0.conf" /etc/wireguard/wg0.conf
elif [ ! -f /etc/wireguard/wg0.conf ]; then
    [ -n "${CLIENT_PUB:-}" ] || { echo "no wg0.conf next to the script and no CLIENT_PUB=<client public key>"; exit 1; }
    umask 077
    SERVER_PRIV="$(wg genkey)"
    SERVER_PUB="$(printf '%s' "$SERVER_PRIV" | wg pubkey)"
    cat > /etc/wireguard/wg0.conf <<WG
[Interface]
Address = ${WG_NET}
ListenPort = ${WG_PORT}
PrivateKey = ${SERVER_PRIV}
MTU = 1280
PostUp = iptables -t nat -A POSTROUTING -s ${CLIENT_IP}/32 -o ${WAN} -j MASQUERADE
PostUp = iptables -I INPUT -p udp --dport ${WG_PORT} ! -i lo -j DROP
PostDown = iptables -t nat -D POSTROUTING -s ${CLIENT_IP}/32 -o ${WAN} -j MASQUERADE
PostDown = iptables -D INPUT -p udp --dport ${WG_PORT} ! -i lo -j DROP

[Peer]
PublicKey = ${CLIENT_PUB}
AllowedIPs = ${CLIENT_IP}/32
WG
    echo "server public key (put into dup_vps.json \"server_public_key\"): ${SERVER_PUB}"
fi

echo "== forwarding"
echo "net.ipv4.ip_forward = 1" > /etc/sysctl.d/90-vless2socks-dup.conf
sysctl -q -p /etc/sysctl.d/90-vless2socks-dup.conf
# WireGuard itself is reached only through engarde (127.0.0.1): wg0.conf PostUp drops its port from outside
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
    ufw allow "${ENGARDE_PORT}/udp" >/dev/null
    sed -i 's/^DEFAULT_FORWARD_POLICY=.*/DEFAULT_FORWARD_POLICY="ACCEPT"/' /etc/default/ufw
    ufw reload >/dev/null
fi

echo "== systemd"
cat > /etc/systemd/system/engarde-server.service <<UNIT
[Unit]
Description=engarde-server (vless2socks packet duplication)
After=network-online.target wg-quick@wg0.service
Wants=network-online.target wg-quick@wg0.service

[Service]
ExecStart=/usr/local/bin/engarde-server /etc/engarde/engarde.yml
Restart=always
RestartSec=2
DynamicUser=yes
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now wg-quick@wg0 >/dev/null
systemctl restart wg-quick@wg0
systemctl enable --now engarde-server >/dev/null
systemctl restart engarde-server

echo "== status"
wg show wg0 | sed -n '1,6p'
systemctl --no-pager --lines=0 status engarde-server | sed -n '1,3p'
PUBIP="$(curl -fsS4 --max-time 5 https://api.ipify.org || echo '<VPS IP>')"
echo
echo "done: engarde-server on udp ${PUBIP}:${ENGARDE_PORT} -> wg0 127.0.0.1:${WG_PORT}, NAT via ${WAN}"
echo "dup_vps.json on the client: \"vps_host\": \"${PUBIP}\", \"engarde_port\": ${ENGARDE_PORT}"
