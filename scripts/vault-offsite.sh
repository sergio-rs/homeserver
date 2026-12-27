#!/usr/bin/env bash
# The off-server copy of the password vault, kept on this PC (docs/runbook.md, "Passwords
# (Vaultwarden)"). The PC pulls over Tailscale; the server has no way into the PC.
#
#   scripts/vault-offsite.sh install   once: a password for the copy, its restic repository and a
#                                      daily user timer (it catches up when the PC was off)
#   scripts/vault-offsite.sh pull      what the timer runs: fetch the server's consistent copies
#                                      and attachments, save a restic snapshot, prune old ones
#   scripts/vault-offsite.sh drill     restore test: the newest snapshot into a throwaway
#                                      Vaultwarden on http://localhost:18190, compared with the
#                                      server (counts and checksums only). --keep leaves it running
#                                      to log in; `scripts/vault-offsite.sh drill-stop` removes it.
#   scripts/vault-offsite.sh server-counts   the live vault's users, items by type, folders and
#                                      attachments (numbers only), to check an import
#
# Everything copied is the server's own files: the vault items in them are encrypted with the
# master password, which never passes through here. The restic password is in
# ~/.config/homeserver/vault-restic-password: keep it on the paper recovery sheet as well, never
# only inside the vault it protects.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)

# The server's name on the tailnet: VAULT_SERVER, from the environment or this checkout's .env.
SERVER=${VAULT_SERVER:-$(sed -n 's/^VAULT_SERVER=//p' "$ROOT/.env" 2>/dev/null | tr -d '"' || true)}
SERVER=${SERVER:-homeserver}
REMOTE=${VAULT_REMOTE_DIR:-/srv/appdata/vaultwarden}
REPO=${VAULT_OFFSITE_REPO:-$HOME/Backups/vaultwarden-restic}
PASSWORD_FILE=${VAULT_OFFSITE_PASSWORD_FILE:-$HOME/.config/homeserver/vault-restic-password}
CACHE=${XDG_CACHE_HOME:-$HOME/.cache}/homeserver
RESTIC_IMAGE=restic/restic:0.19.1
DRILL=vaultwarden-drill
DRILL_PORT=18190

tailnet() { sed -n 's/^TS_TAILNET=//p' "$ROOT/.env" 2>/dev/null | tr -d '"'; }

notify() {  # priority title message: the Problems topic; "working again" replaces the alert
  local net; net=$(tailnet)
  [[ -n $net ]] || return 0
  local topic; topic=$(sed -n 's/^NTFY_TOPIC=//p' "$ROOT/.env" | tr -d '"')
  curl -fsS -m 15 -o /dev/null -H 'Content-Type: application/json' \
    -d "{\"topic\":\"${topic:-homeserver}\",\"priority\":$1,\"title\":\"$2\",\"message\":\"$3\",\"sequence_id\":\"vault-offsite\"}" \
    "https://ntfy.$net/" || echo "Couldn't reach ntfy" >&2
}

restic() {
  mkdir -p "$CACHE/restic"
  docker run --rm -i -u "$(id -u):$(id -g)" \
    -e RESTIC_REPOSITORY=/repo -e RESTIC_PASSWORD_FILE=/password -e RESTIC_CACHE_DIR=/cache \
    -v "$REPO:/repo" -v "$PASSWORD_FILE:/password:ro" -v "$CACHE/restic:/cache" \
    ${RESTIC_MOUNT:+-v "$RESTIC_MOUNT"} "$RESTIC_IMAGE" "$@"
}

vaultwarden_image() { sed -n 's/^ *image: \(vaultwarden\/server:.*\)$/\1/p' "$ROOT/stacks/vault/compose.yaml" | head -1; }

# Counts only, never contents: users, items by type, trash, folders, attachments of one database.
COUNTS_PY='
import json, sqlite3, sys
db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
q = lambda sql: db.execute(sql).fetchall()
print(json.dumps({
    "users": q("select count(*) from users")[0][0],
    "items by type": dict(q("select atype, count(*) from ciphers where deleted_at is null group by atype")),
    "items in trash": q("select count(*) from ciphers where deleted_at is not null")[0][0],
    "folders": q("select count(*) from folders")[0][0],
    "attachments": q("select count(*) from attachments")[0][0],
}, sort_keys=True))
'
counts() { python3 -I -c "$COUNTS_PY" "$1"; }
server_counts() { ssh "$SERVER" python3 -I - "$REMOTE/data/db.sqlite3" <<< "$COUNTS_PY"; }

install() {
  umask 077
  mkdir -p "$(dirname "$PASSWORD_FILE")" "$REPO"
  if [[ ! -s $PASSWORD_FILE ]]; then
    openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c 40 > "$PASSWORD_FILE"
    echo "New password for the copy in $PASSWORD_FILE: write it on the recovery sheet."
  fi
  [[ -f $REPO/config ]] || restic init
  local units=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
  mkdir -p "$units"
  cat > "$units/homeserver-vault-offsite.service" <<EOF
[Unit]
Description=Off-server copy of the password vault (homeserver)
After=network-online.target

[Service]
Type=oneshot
ExecStart=$ROOT/scripts/vault-offsite.sh pull
EOF
  cat > "$units/homeserver-vault-offsite.timer" <<'EOF'
[Unit]
Description=Daily off-server copy of the password vault

[Timer]
OnCalendar=daily
RandomizedDelaySec=1h
Persistent=true

[Install]
WantedBy=timers.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now homeserver-vault-offsite.timer
  systemctl --user list-timers homeserver-vault-offsite.timer --no-pager
}

pull() {
  local stage=$CACHE/vault-stage state=$CACHE/vault-offsite-failing
  umask 077
  mkdir -p "$stage"
  # The consistent database copies, keys and config, and the files items point to. Never the live
  # database.
  rsync -a --delete --include='/backups/***' --include='/data/' --include='/data/attachments/***' \
    --include='/data/sends/***' --exclude='*' "$SERVER:$REMOTE/" "$stage/" \
    || fail "Couldn't fetch the copies from $SERVER."
  ls "$stage"/backups/db_*.sqlite3 >/dev/null 2>&1 || fail "The server has no database copy yet."
  RESTIC_MOUNT="$stage:/vault:ro" restic backup --host "$SERVER" --tag vaultwarden /vault \
    || fail "restic couldn't save the snapshot."
  restic forget --host "$SERVER" --tag vaultwarden --keep-daily 30 --keep-monthly 12 --prune --quiet \
    || fail "restic couldn't prune old snapshots."
  rm -rf "$stage"
  if [[ -e $state ]]; then
    rm -f "$state"
    notify 2 "The vault's off-server copy works again" "The PC saved a new copy of the password vault."
  fi
}

fail() {
  echo "$1" >&2
  rm -rf "$CACHE/vault-stage"
  if [[ ! -e $CACHE/vault-offsite-failing ]]; then
    touch "$CACHE/vault-offsite-failing"
    notify 4 "The vault's off-server copy failed" "The vault works; only the PC's copy of it is out of date. $1 journalctl --user -u homeserver-vault-offsite"
  fi
  exit 1
}

drill_stop() { docker rm -f "$DRILL" >/dev/null 2>&1 || true; rm -rf "$CACHE/vault-drill"; }

drill() {
  local dir=$CACHE/vault-drill keep=${1:-}
  drill_stop
  umask 077
  mkdir -p "$dir/restore" "$dir/data"
  RESTIC_MOUNT="$dir/restore:/target" restic restore latest --host "$SERVER" --tag vaultwarden --target /target
  local src=$dir/restore/vault newest
  newest=$(ls "$src"/backups/db_*.sqlite3 | sort | tail -1)
  echo "Snapshot's newest database copy: $(basename "$newest")"
  cp "$newest" "$dir/data/db.sqlite3"
  cp "$src"/backups/rsa_key*.pem "$dir/data/"
  [[ -f $src/backups/config.json ]] && cp "$src/backups/config.json" "$dir/data/"
  [[ -d $src/data ]] && cp -a "$src"/data/. "$dir/data/"

  docker run -d --name "$DRILL" -u "$(id -u):$(id -g)" -p "127.0.0.1:$DRILL_PORT:8080" \
    -e ROCKET_PORT=8080 -e DOMAIN="http://localhost:$DRILL_PORT" -e SIGNUPS_ALLOWED=false \
    -v "$dir/data:/data" "$(vaultwarden_image)" >/dev/null

  for _ in $(seq 30); do curl -fsS "http://localhost:$DRILL_PORT/alive" >/dev/null 2>&1 && break; sleep 1; done
  curl -fsS "http://localhost:$DRILL_PORT/alive" >/dev/null || { docker logs "$DRILL" | tail -20; drill_stop; exit 1; }
  echo "Restored Vaultwarden answers on http://localhost:$DRILL_PORT ($(vaultwarden_image))"

  echo "Restored: $(counts "$dir/data/db.sqlite3")"
  echo "Server:   $(server_counts)"
  local here there
  # One checksum over every attachment and send file (either folder may not exist yet).
  local sums='for d in attachments sends; do [ -d "$d" ] && find "$d" -type f -exec sha256sum {} +; done | sort -k2 | sha256sum'
  here=$(cd "$dir/data" && sh -c "$sums")
  # shellcheck disable=SC2029 # $REMOTE and $sums are meant to expand here
  there=$(ssh "$SERVER" "cd $REMOTE/data && $sums")
  [[ $here == "$there" ]] && echo "Attachments and sends: identical to the server" \
    || echo "Attachments and sends: DIFFERENT from the server (changed since the copy, or lost)"

  if [[ $keep == --keep ]]; then
    echo "Left running: log in at http://localhost:$DRILL_PORT, then: scripts/vault-offsite.sh drill-stop"
  else
    drill_stop
    echo "Removed the throwaway copy."
  fi
}

case ${1:-pull} in
  install) install ;;
  pull) pull ;;
  drill) drill "${2:-}" ;;
  drill-stop) drill_stop ;;
  counts) counts "$2" ;;
  server-counts) server_counts ;;
  *) sed -n '2,16p' "$0"; exit 2 ;;
esac
