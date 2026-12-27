#!/usr/bin/env bash
# Run the torznab-torrentio adapter on this worktree's own port. The full Compose stack is not
# started here: it uses fixed container names and the live appdata, so it would replace the
# running homeserver.
set -euo pipefail
cd "$(dirname "$0")/.."
port="$(./scripts/dev-port.sh)"
if [[ -f .env ]]; then set -a; . ./.env; set +a; fi
export PORT="$port" PYTHONUNBUFFERED=1
echo "Open http://localhost:$port/api?t=caps"
echo $$ >.dev-server.pid
exec python3 services/torznab-torrentio/app.py
