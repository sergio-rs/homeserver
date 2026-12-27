#!/usr/bin/env bash
# One-time Backrest setup: renders config/backrest/config.template.json into
# $APPDATA_DIR/backrest/config/config.json with fresh passwords, and records them in .env.
# Does nothing if the config already exists (Backrest owns it after that).
set -euo pipefail
cd "$(dirname "$0")/.."

# ./homeserver, which saves the passwords, refuses root, and the folders would be root's.
[[ $(id -u) != 0 ]] || { echo "Run it as your normal user, without sudo." >&2; exit 1; }

set -a; . ./.env; set +a
config="$APPDATA_DIR/backrest/config/config.json"

mkdir -p "$APPDATA_DIR"/backrest/{config,data,cache,tmp,databases} "$BACKUP_DIR"/{restic,restores}

if [[ -e $config ]]; then
  echo "Backrest config already exists at $config, leaving it alone."
  exit 0
fi

gen() { openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c "$1"; }
ui_user=${BACKREST_USER:-$(id -un)}
ui_pass=${BACKREST_PASSWORD:-$(gen 24)}
repo_pass=${RESTIC_REPO_PASSWORD:-$(gen 40)}

# Backrest stores the UI password as base64(bcrypt).
ui_hash=$(printf '%s' "$ui_pass" \
  | docker run --rm -i httpd:2.4-alpine htpasswd -niBC 12 "$ui_user" 2>/dev/null \
  | cut -d: -f2- | tr -d '\n' | base64 -w0)

umask 077
# The passwords go to python in its environment and to ./homeserver on its standard input: a command's
# arguments are readable by every user of the machine while it runs. The config gets its name last, once
# .env has the passwords: a run that is cut off before leaves no config, and the next one does it all again.
repo_pass=$repo_pass ui_user=$ui_user ui_hash=$ui_hash python3 - "$config.new" <<'PY'
import os, sys
s = open("config/backrest/config.template.json").read()
for mark, name in ("__REPO_PASSWORD__", "repo_pass"), ("__UI_USER__", "ui_user"), ("__UI_HASH__", "ui_hash"):
    s = s.replace(mark, os.environ[name])
open(sys.argv[1], "w").write(s)
PY

./homeserver env set BACKREST_USER "$ui_user" >/dev/null
printf %s "$ui_pass" | ./homeserver env set BACKREST_PASSWORD - >/dev/null
printf %s "$repo_pass" | ./homeserver env set RESTIC_REPO_PASSWORD - >/dev/null
mv "$config.new" "$config"

echo "Backrest config written to $config"
echo "Login and repository passwords saved in .env (BACKREST_*, RESTIC_REPO_PASSWORD)."
