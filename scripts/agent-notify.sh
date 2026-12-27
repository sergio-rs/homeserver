#!/usr/bin/env bash
# Send a short update to the agents' ntfy topic (the phone app), from the server or the PC.
#
#   scripts/agent-notify.sh "<title>" "<message>" [priority 1-5, default 3]
#
# On the server it posts to the ntfy container; elsewhere to https://ntfy.<tailnet>. The topic is
# NTFY_AGENTS_TOPIC (default homeserver-agents), apart from the server's own alerts so it can be
# muted on its own.
set -euo pipefail
(($# >= 2)) || { echo "usage: $0 <title> <message> [priority]" >&2; exit 2; }
repo="$(cd "$(dirname "$0")/.." && pwd)"
# A worktree may have no .env of its own; the main checkout's has the same values.
main="$(dirname "$(git -C "$repo" rev-parse --path-format=absolute --git-common-dir)")"
env_get() { for file in "$repo/.env" "$main/.env"; do sed -n "s/^$1=//p" "$file" 2>/dev/null | tail -n1; done | head -n1 || true; }

topic="$(env_get NTFY_AGENTS_TOPIC)"
ip="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' ntfy 2>/dev/null || true)"
if [[ -n $ip ]]; then url="http://$ip:8080"
else
  tailnet="$(env_get TS_TAILNET)"
  [[ -n $tailnet ]] || { echo "agent-notify: no ntfy container and no TS_TAILNET in .env" >&2; exit 1; }
  url="https://ntfy.$tailnet"
fi
curl -fsS -m 15 -H "Title: $1" -H "Priority: ${3:-3}" -H "Tags: robot" -d "$2" \
  "$url/${topic:-homeserver-agents}" >/dev/null
