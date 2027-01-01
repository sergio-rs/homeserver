#!/bin/sh
# A consistent copy of each app's SQLite database, made just before the appdata snapshot
# (docs/runbook.md, "Backups"). A file copied while its app writes to it may not open: a restore of
# Home Assistant's history came back "malformed" that way.
#
# Runs in the backrest container, from scripts/immich-dump.sh. SQLite's own backup writes the copies to
# APPDATA_DIR/backrest/databases/<path of the database>, which the snapshot takes with the rest of
# appdata. The live files stay in the snapshot too, so a database that can't be copied still has what
# it had before this script. It costs the repository little: a copy has the live file's pages, and
# restic keeps equal data once.
#
# A copy that no longer matches its database is <name>.old until there is a new one, so one without
# that ending is always today's: scripts/database-restore.sh never puts an old one over a newer file.
# A copy that can't be checked here keeps its .old, the copy before it.
#
# It never fails the backup. What couldn't be copied goes to databases/failed.txt, one line each, and
# scripts/backup-watch.py tells the phone. It is about the last run alone: when that one worked, the
# newest copy is good, whatever the run before it said.
set -u
umask 077
sources=${SOURCES:-/sources/appdata}
copies=${COPIES:-/databases}
lock_wait=${LOCK_WAIT:-30}     # seconds to wait for an app that holds its database
time_limit=${TIME_LIMIT:-600}  # seconds for one database
keep_free=${KEEP_FREE_KB:-2097152}  # what a copy must leave free on the disk

cd "$copies" || exit 0
exec 9> .lock
flock 9  # two plans can start at once
rm -f .copy.tmp* .failed.tmp
trap 'rm -f .copy.tmp* .failed.tmp .found .changed' EXIT
trap 'exit 1' HUP INT TERM
: > .failed.tmp

failed() {
  echo "database-copies: $1: $2"
  printf '%s: %s\n' "$1" "$2" >> .failed.tmp
}

# The file with the latest writes: the database, or its log.
newest() {
  if [ -s "$1-wal" ]; then set -- "$1" "$1-wal"; else set -- "$1"; fi
  TZ=UTC stat -c '%y %n' "$@" | sort | tail -n 1 | cut -d ' ' -f 4-
}

# A copy has the date of that file. Another date, older too (a file put back from a backup keeps
# its own), is another database.
changed() {
  [ ! -e "$2" ] || [ "$(stat -c %y "$(newest "$1")")" != "$(stat -c %y "$2")" ]
}

set_aside() {
  [ ! -e "$1" ] || mv "$1" "$1.old"
}

# The open read transaction gives one moment of the database however long it takes. In WAL mode, which
# most apps use, they go on writing meanwhile; in the other modes a write waits for it.
backup() {
  timeout "$time_limit" sqlite3 -batch -bail -readonly "$1" > /dev/null 2> .copy.tmp.said <<SQL
.timeout ${lock_wait}000
BEGIN;
SELECT count(*) FROM sqlite_schema;
.backup main .copy.tmp
SQL
}

# A stopped app's database in WAL mode has no -wal file, and SQLite can't make one: appdata is read
# only here. Nothing writes to such a file, and if its app starts meanwhile the copy isn't used.
backup_stopped() {
  if [ -e "$1-wal" ] || [ -e "$1-journal" ] || grep -q locked .copy.tmp.said; then return 1; fi
  before=$(stat -c '%s %Y' "$1")
  backup "file:$(printf '%s' "$1" | sed 's/%/%25/g; s/?/%3f/g; s/#/%23/g')?immutable=1" || return 1
  [ ! -e "$1-wal" ] && [ ! -e "$1-journal" ] && [ "$(stat -c '%s %Y' "$1")" = "$before" ]
}

copy() {
  rm -f .copy.tmp*
  size=$(($(stat -c %s "$1") / 1024))
  free=$(df -Pk . | awk 'NR == 2 {print $4}')
  if [ $((free - size)) -lt "$keep_free" ]; then
    failed "$2" "no room for a copy ($((size / 1024)) MB, $((free / 1024)) MB free)"
    return
  fi
  touch -r "$(newest "$1")" .copy.tmp.date  # before the copy: what is written meanwhile makes it differ
  if ! backup "$1" && ! backup_stopped "$1"; then
    failed "$2" "$(grep . .copy.tmp.said | head -n 1 | grep . || echo "not copied in $time_limit seconds")"
    return
  fi
  said=$(timeout "$time_limit" sqlite3 -batch 'file:.copy.tmp?immutable=1' 'PRAGMA integrity_check(1)' 2>&1)
  checked=yes
  case $said in
    ok) ;;
    # An app's own sorting or search code, which only the app has: that part can't be checked here, and a
    # damaged one would pass. So the copy before it stays.
    *"no such collation"* | *"no such module"* | *"no such function"* | *"unknown tokenizer"*) checked=no ;;
    *) failed "$2" "damaged: $(printf '%s' "${said:-the check took too long}" | tr '\n' ' ' | cut -c 1-120)"
       return ;;
  esac
  touch -r .copy.tmp.date .copy.tmp
  if ! mkdir -p "$(dirname "$2")" || ! mv .copy.tmp "$2"; then
    failed "$2" "its copy couldn't be saved"
  elif [ "$checked" = yes ]; then
    rm -f "$2.old"
  fi
}

# Vaultwarden, Immich and Sure make their own dumps.
find "$sources" \( -path "$sources/backrest" -o -path "$sources/immich" -o -path "$sources/sure" \
    -o -path "$sources/vaultwarden" -o -path "$sources/decypharr-cache" -o -name cache \) -prune \
  -o -type f \( -name '*.db' -o -name '*.db3' -o -name '*.sqlite' -o -name '*.sqlite3' \) -print > .found 2>/dev/null
# Every changed one's copy is set aside before the first is made, in case this is stopped halfway.
: > .changed
while IFS= read -r database; do
  name=${database#"$sources"/}
  if [ "$(head -c 15 "$database" 2>/dev/null)" != "SQLite format 3" ]; then  # empty, or of another kind
    [ -e "$name" ] || [ -e "$name.old" ] || continue
    set_aside "$name"
    failed "$name" "damaged: it no longer starts as a SQLite database"
  elif changed "$database" "$name"; then
    set_aside "$name"
    printf '%s\n' "$name" >> .changed
  fi
done < .found
if command -v sqlite3 > /dev/null; then
  while IFS= read -r name; do
    [ ! -e "$sources/$name" ] || copy "$sources/$name" "$name" < /dev/null  # its app may have just removed it
  done < .changed
else
  failed "every database" "sqlite3 isn't in Backrest's image (docker compose build backrest)"
fi
# The copy of a database that is gone goes too: the older snapshots have it.
find . -type f ! -name '.*' ! -name failed.txt | while IFS= read -r name; do
  [ -e "$sources/${name%.old}" ] || rm -f "$name"
done
echo "database-copies: $(wc -l < .changed) changed since the last copy, $(wc -l < .failed.tmp) not copied"
chmod 755 .
chmod 644 .failed.tmp
mv .failed.tmp failed.txt
exit 0
