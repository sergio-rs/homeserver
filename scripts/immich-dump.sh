#!/bin/sh
# Run by Backrest before the appdata snapshot. A failed dump fails the backup.
set -eu
# shellcheck disable=SC3040  # Backrest runs it in Alpine, whose sh has pipefail.
set -o pipefail
umask 077
# The other apps' databases first. From here, as this is the script that the configuration of every
# Backrest already set up names. It never fails the backup: it says what it couldn't copy.
/hooks/database-copies.sh || true
mkdir -p /database-backups
# Immich is off (its compose profile isn't on): its database hasn't changed since the last dump.
if ! PGCONNECT_TIMEOUT=5 psql -qtAc 'select 1' >/dev/null 2>&1; then
    echo "immich-dump: Immich's database isn't running; keeping the last dump"
    exit 0
fi
backup_tmp=$(mktemp /database-backups/.immich.XXXXXX)
trap 'rm -f "$backup_tmp"' EXIT HUP INT TERM
pg_dump --clean --if-exists --no-owner --no-privileges | gzip > "$backup_tmp"
mv "$backup_tmp" /database-backups/immich.sql.gz
