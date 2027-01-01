#!/bin/sh
# After a restore from a snapshot, puts the consistent copies of the SQLite databases
# (scripts/database-copies.sh) in the place of the files that were copied while their app wrote to
# them. Run it with the app stopped (docs/runbook.md, "The general recipe"):
#
#   sudo scripts/database-restore.sh <folder with the copies> <restored folder>
#
# Both have the same layout. Each database keeps the owner and mode of the file it replaces, and
# the write-ahead log of that file goes: it belongs to the old one, and would damage the new one.
# The copy is written whole beside that file before it takes its place, so a full disk changes nothing.
# A link isn't followed: it could lead out of the restored folder.
# A copy from an earlier day (<name>.old) is named and left for you to decide. Nothing put back is an
# error.
set -eu
umask 077
[ $# = 2 ] || { echo "Usage: $0 <folder with the copies> <restored folder>" >&2; exit 2; }
[ -d "$1" ] && [ -d "$2" ] || { echo "Both must be folders: $1, $2" >&2; exit 2; }
target=$(CDPATH='' cd -- "$2" && pwd -P)
CDPATH='' cd -- "$1"

list=$(mktemp)
new=$list
trap 'rm -f "$list" "$new"' EXIT
trap 'exit 1' HUP INT TERM
find . -type f \( -name '*.db' -o -name '*.db3' -o -name '*.sqlite' -o -name '*.sqlite3' -o -name '*.old' \) > "$list"
count=0
while IFS= read -r copy; do
    file=$target/${copy#./}
    folder=$(dirname "$file")
    case $copy in *.old)
        if [ -e "${copy%.old}" ]; then
            echo "Its copy couldn't be checked; if the app can't open it, the one before is in $copy: ${file%.old}"
            continue
        fi
        echo "Not put back, its copy is from an earlier day: ${file%.old}"
        continue ;;
    esac
    [ -d "$folder" ] || { echo "Skipped, its folder isn't there: $file"; continue; }
    [ "$(CDPATH='' cd -- "$folder" && pwd -P)" = "$folder" ] || { echo "Skipped, its folder is a link: $file"; continue; }
    new=$(mktemp "$folder/.database-restore.XXXXXX")
    cat "$copy" > "$new" || { echo "Not put back, and left as it was: $file" >&2; exit 1; }
    if [ -f "$file" ] && [ ! -L "$file" ]; then
        chown --reference="$file" "$new"
        chmod --reference="$file" "$new"
    else
        chown --reference="$folder" "$new"
    fi
    rm -f "$file-wal" "$file-shm" "$file-journal"
    mv -fT "$new" "$file"
    echo "Put back: $file"
    count=$((count + 1))
done < "$list"
[ "$count" -gt 0 ] || { echo "Nothing was put back." >&2; exit 1; }
