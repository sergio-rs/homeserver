#!/usr/bin/env bash
# Print this worktree's dev-server port, reserving a free one on first use.
# Reservations live outside the repo so parallel worktrees never pick the same port:
# one file per port, holding the path of the worktree that owns it.
set -euo pipefail
#   scripts/dev-port.sh [WORKTREE]   WORKTREE: its path, for a worktree manager's hook that has it; default: this one
worktree="${1:-$(git rev-parse --show-toplevel)}"
dir="${XDG_STATE_HOME:-$HOME/.local/state}/homeserver/ports"
mkdir -p "$dir"

for f in "$dir"/*; do
  [[ -f $f && $(<"$f") == "$worktree" ]] && { basename "$f"; exit 0; }
done

in_use() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
for port in $(seq 18080 18179); do
  f="$dir/$port"
  # Drop reservations whose worktree was deleted without archiving.
  [[ -f $f && ! -d $(<"$f") ]] && rm -f "$f"
  in_use "$port" && continue
  # noclobber makes the reservation atomic if two setups race.
  (set -o noclobber; echo "$worktree" >"$f") 2>/dev/null && { echo "$port"; exit 0; }
done
echo "No free port in 18080-18179" >&2
exit 1
