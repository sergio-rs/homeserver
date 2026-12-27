#!/bin/sh
# After a restore from a snapshot, puts the consistent copies of the SQLite databases
# (scripts/database-copies.sh) in the place of the files that were copied while their app wrote to
# them. Run it with the app stopped (docs/runbook.md, "The general recipe"):
#
#   sudo scripts/database-restore.sh <folder with the copies> <restored folder>
#
# Both have the same layout. Each database keeps the owner and mode of the file it replaces, and
# the write-ahead log of that file goes: it belongs to the old one, and would damage the new one.
# A copy from an earlier day (<name>.old) is named and left for you to decide. Nothing put back is an
# error.
set -eu
[ $# = 2 ] || { echo "Usage: $0 <folder with the copies> <restored folder>" >&2; exit 2; }
[ -d "$1" ] && [ -d "$2" ] || { echo "Both must be folders: $1, $2" >&2; exit 2; }
target=$(CDPATH='' cd -- "$2" && pwd)
CDPATH='' cd -- "$1"

list=$(mktemp)
trap 'rm -f "$list"' EXIT
find . -type f \( -name '*.db' -o -name '*.db3' -o -name '*.sqlite' -o -name '*.sqlite3' -o -name '*.old' \) > "$list"
count=0
while IFS= read -r copy; do
    file=$target/${copy#./}
    folder=$(dirname "$file")
    case $copy in *.old)
        echo "Not put back, its copy is from an earlier day: ${file%.old}"
        continue ;;
    esac
    [ -d "$folder" ] || { echo "Skipped, its folder isn't there: $file"; continue; }
    if [ ! -e "$file" ]; then
        : > "$file"
        chown --reference="$folder" "$file"
    fi
    rm -f "$file-wal" "$file-shm" "$file-journal"
    cat "$copy" > "$file"
    echo "Put back: $file"
    count=$((count + 1))
done < "$list"
[ "$count" -gt 0 ] || { echo "Nothing was put back." >&2; exit 1; }
