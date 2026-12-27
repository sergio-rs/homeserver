#!/usr/bin/env bash
# The firewall rule for the read-only Docker API on port 2375, for a system scripts/bootstrap-host.sh
# isn't made for (it writes the same rule on Debian 13). Any distribution with nftables:
#
#   sudo scripts/docker-api-firewall.sh
#
# It writes /etc/homeserver-docker-api.nft from config/firewall/docker-api.nft, loads it, and where
# systemd runs, loads it at every boot. Safe to run again. To undo it:
#   sudo nft delete table ip homeserver_docker_api; sudo rm /etc/homeserver-docker-api.nft
#   sudo systemctl disable --now homeserver-docker-api.service
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
rules=${HOMESERVER_DOCKER_API_RULES:-/etc/homeserver-docker-api.nft}

[[ $(id -u) == 0 ]] || { echo "Run it with sudo: sudo scripts/docker-api-firewall.sh" >&2; exit 2; }
user=${SUDO_USER:-}
[[ -n $user && $user != root ]] || { echo "Run it with sudo from your own user, not as root: the rule lets that user in." >&2; exit 2; }
nft=$(PATH="$PATH:/usr/sbin:/sbin" command -v nft) || {
  echo "nftables isn't installed, so the rule can't be loaded. Install it (the package is called nftables on Debian, Ubuntu, Fedora, Arch and openSUSE), then run this again." >&2
  exit 3
}

# The apps' user (PUID in .env) reads the API too, when it is another user than you.
puid=$(sed -n 's/^PUID=//p' "$repo/.env" 2>/dev/null | tail -n 1 | tr -d "\"'")
[[ $puid =~ ^[0-9]+$ && $puid != "$(id -u "$user")" ]] || puid=

{
  echo "# Written by scripts/docker-api-firewall.sh."
  echo "define docker_api_users = { 0, $(id -u "$user")${puid:+, $puid} }"
  cat "$repo/config/firewall/docker-api.nft"
} > "$rules"
"$nft" -f "$rules"
echo "Only root and $user${puid:+ and user $puid} reach the Docker API on port 2375 now."

if [[ -d /run/systemd/system && $rules == /etc/homeserver-docker-api.nft ]]; then
  cat > /etc/systemd/system/homeserver-docker-api.service <<EOF
[Unit]
Description=Homeserver: only root and the server's user reach the Docker API on port 2375
Before=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=$nft -f $rules

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable --quiet homeserver-docker-api.service
  systemctl restart homeserver-docker-api.service  # active says the rule is loaded, which ./homeserver doctor asks
  echo "It loads at every boot (homeserver-docker-api.service)."
else
  echo "This system doesn't run systemd, so the rule lasts until the next boot. To load it at boot, run this then: $nft -f $rules"
fi
