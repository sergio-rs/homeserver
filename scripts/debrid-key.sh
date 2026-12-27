#!/usr/bin/env bash
# Store a debrid API key in .env without echoing it, after checking it against the provider.
#   scripts/debrid-key.sh [torbox] [--clipboard]
#     Real-Debrid by default (https://real-debrid.com/apitoken), TorBox with `torbox`
#     (https://torbox.app/settings). --clipboard takes it from the Wayland clipboard, then clears it.
set -euo pipefail
cd "$(dirname "$0")/.."

provider=realdebrid
[[ ${1:-} == torbox ]] && { provider=torbox; shift; }
if [[ $provider == torbox ]]; then
  name=TorBox var=TORBOX_API_KEY pattern='^[A-Za-z0-9-]{32,64}$'
  url=https://api.torbox.app/v1/api/user/me
else
  name=Real-Debrid var=REAL_DEBRID_API_KEY pattern='^[A-Za-z0-9]{40,64}$'
  url=https://api.real-debrid.com/rest/1.0/user
fi

if [[ ${1:-} == --clipboard ]]; then
  key=$(wl-paste -n | tr -d '[:space:]')
else
  read -rsp "$name API key: " key; echo
fi
[[ $key =~ $pattern ]] || { echo "That doesn't look like a $name key (got ${#key} chars)."; exit 1; }

# Check it against the API before saving. The key goes to curl and to ./homeserver on their standard
# input: a command's arguments are readable by every user of the machine while it runs.
user=$(curl -fsS -H @- "$url" <<<"Authorization: Bearer $key") || { echo "$name rejected the key."; exit 1; }
printf %s "$key" | ./homeserver env set "$var" - >/dev/null
[[ ${1:-} == --clipboard ]] && wl-copy --clear
if [[ $provider == torbox ]]; then
  python3 -c 'import json,sys; u=json.load(sys.stdin)["data"]; print("Saved. TorBox plan:", {0:"free",1:"essential",2:"pro",3:"standard"}.get(u.get("plan"), u.get("plan")), "| premium until:", (u.get("premium_expires_at") or "?")[:10])' <<<"$user"
else
  python3 -c 'import json,sys; u=json.load(sys.stdin); print("Saved. Account:", u["username"], "| type:", u["type"], "| premium until:", u.get("expiration","?")[:10])' <<<"$user"
fi
