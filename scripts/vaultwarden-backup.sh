#!/bin/sh
# Consistent copies of Vaultwarden's database, for Backrest and the PC's off-server copy
# (docs/runbook.md, "Passwords (Vaultwarden)"). Runs in the vaultwarden-backup container, on
# Vaultwarden's own image, so `vaultwarden backup` (SQLite's VACUUM INTO: a whole, consistent copy,
# never the live file) always matches the database's version.
#
#   /backup.sh        a copy now, then every BACKUP_INTERVAL seconds (default 6 hours)
#   /backup.sh once   one copy now, e.g. before an update:
#                     docker exec vaultwarden-backup /backup.sh once
set -u
umask 077
backups=/backups
keep_days=${BACKUP_KEEP_DAYS:-14}
interval=${BACKUP_INTERVAL:-21600}

# One ntfy message on the Problems topic; the "working again" one replaces it (same sequence id).
notify() {
  curl -fsS -m 10 -H 'Content-Type: application/json' -o /dev/null \
    -d "{\"topic\":\"${NTFY_TOPIC:-homeserver}\",\"priority\":$1,\"title\":\"$2\",\"message\":\"$3\",\"sequence_id\":\"vaultwarden-backup\"}" \
    "${NTFY_URL:-http://ntfy:8080}/" || echo "Couldn't reach ntfy"
}

backup() {
  out=$(/vaultwarden backup 2>&1) || { echo "$out"; return 1; }
  file=$(printf '%s\n' "$out" | sed -n "s/^Backup to '\(.*\)' was successful$/\1/p")
  [ -s "$file" ] || { echo "$out"; return 1; }
  mv "$file" "$backups/" || return 1
  # The key that signs logins, and settings saved from the admin page (if it was ever used).
  for f in /data/rsa_key*.pem /data/config.json; do
    if [ -f "$f" ]; then cp -p "$f" "$backups/" || return 1; fi
  done
  find "$backups" -name 'db_*.sqlite3' -mtime +"$keep_days" -delete
  echo "Saved $backups/$(basename "$file")"
}

if [ "${1:-}" = once ]; then
  backup
  exit
fi

trap 'exit 0' TERM INT
failing=0
while :; do
  if backup; then
    if [ "$failing" = 1 ]; then
      notify 2 "Password backups work again" "Vaultwarden's database is being copied again."
      failing=0
    fi
  elif [ "$failing" = 0 ]; then
    notify 4 "Password backups are failing" "The vault works, but no new copy of it is being made. docker logs vaultwarden-backup"
    failing=1
  fi
  sleep "$interval" &
  wait $!
done
