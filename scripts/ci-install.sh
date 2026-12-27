#!/usr/bin/env bash
# CI only (.github/workflows/install.yml): a real install of one preset on a throwaway runner, the
# way a person does it, then a wait until every container runs and is healthy. Never on a server.
#
#   scripts/ci-install.sh <preset>   # .env, init with every default, up, the wait
#   scripts/ci-install.sh wait       # only the wait (after ./homeserver update)
set -euo pipefail
cd "$(dirname "$0")/.."
[[ -n ${CI:-} ]] || { echo "ci-install.sh runs only in CI: it makes the data folder and starts containers." >&2; exit 2; }

HEALTHY='
import json, sys
text = sys.stdin.read().strip()
rows = json.loads(text) if text.startswith("[") else [json.loads(line) for line in text.splitlines() if line]
ok = lambda r: (r["State"] == "running" and r.get("Health") in ("", "healthy", None)) or (
    r["State"] == "exited" and r.get("ExitCode") == 0)
bad = [r["Service"] + ": " + r["State"] + " " + (r.get("Health") or "") for r in rows
       if r["Service"] != "tsdproxy" and not ok(r)]
print("waiting for: " + ", ".join(bad) if bad else str(len(rows)) + " containers up")
sys.exit(1 if bad or not rows else 0)
'

wait_healthy() {
  # Up to 5 minutes. TSDProxy can't join a tailnet with CI's fake key, so it's left out.
  for _ in $(seq 60); do
    if docker compose ps -a --format json | python3 -c "$HEALTHY"; then return 0; fi
    sleep 5
  done
  docker compose ps -a
  docker compose logs --tail 40
  return 1
}

if [[ ${1:-} == wait ]]; then wait_healthy; exit; fi
preset=${1:?usage: scripts/ci-install.sh <preset>|wait}

./homeserver --json init --preset "$preset" --no-setup >/dev/null   # a new .env, with this runner's user
./homeserver env set TS_TAILNET ci-test.ts.net
./homeserver env set MEDIA_LANGUAGE en
mkdir -p "$(./homeserver env get APPDATA_DIR)/tsdproxy"
echo "tskey-ci-not-real" > "$(./homeserver env get APPDATA_DIR)/tsdproxy/authkey"
# The disks a person has (the backup disk, a folder outside the data folder that a
# compose.override.yaml mounts): every folder doctor says is missing, as its fix says.
{ ./homeserver --json doctor || true; } | python3 -c '
import json, sys
print("\n".join(p["path"] for p in json.load(sys.stdin)["problems"] if "path" in p))' | while read -r folder; do
  [[ -n $folder ]] || continue   # no folder missing: the join prints one empty line
  mkdir -p "$folder" 2>/dev/null || { sudo mkdir -p "$folder" && sudo chown "$(id -u):$(id -g)" "$folder"; }
done
./homeserver doctor
./homeserver --json init --preset "$preset" >/dev/null   # now with the prepare steps
./homeserver up
wait_healthy
