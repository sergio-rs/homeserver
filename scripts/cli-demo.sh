#!/usr/bin/env bash
# Try ./homeserver's terminal UI without touching anything: a copy of the repo in a temporary folder,
# with fake docker and make that only print and wait. Nothing is started, written or configured
# outside that folder, which is deleted at the end.
#
#   scripts/cli-demo.sh                 # the tour: init (pick modules), doctor, up, setup, status
#   scripts/cli-demo.sh doctor          # one command in the sandbox: ./homeserver doctor
#   DEMO_FAIL=arr-init scripts/cli-demo.sh   # that make target fails, to see a failed step
#   DEMO_PRESET=jellyfin scripts/cli-demo.sh # the tour without the preset choice (CI runs every preset)
# Exits 1 if any command of the tour failed.
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
sandbox=$(mktemp -d "${TMPDIR:-/tmp}/homeserver-demo.XXXXXX")
trap 'rm -rf "$sandbox"' EXIT

mkdir -p "$sandbox/repo" "$sandbox/bin"
# The working tree as it is, new files included (not .env or anything else git ignores).
git -C "$repo" ls-files -z --cached --others --exclude-standard |
  (cd "$repo" && xargs -0 cp --parents -t "$sandbox/repo" 2>/dev/null || true)

cat > "$sandbox/bin/docker" <<'EOF'
#!/usr/bin/env bash
# Fake docker: enough for ./homeserver, prints what a real run would.
pace() { [[ -n ${CI:-} ]] || sleep "$1"; }  # the waits are for a person watching
args=" $* "
case $args in
  *" network inspect "*) exit 1 ;;
  *" network create "*) echo "demo-network-id" ;;
  *" compose version"*) echo "Docker Compose version v5.7.0" ;;
  *" config -q "*) exit 0 ;;
  *" config --format json "*)
    if [[ $args == *"--profile *"* ]]; then echo '{"services":{"tsdproxy":{},"homepage":{},"jellyfin":{},"sure-web":{}}}'
    else echo '{"services":{"tsdproxy":{},"homepage":{}}}'; fi ;;
  *" ps "*)
    echo '[{"Service":"tsdproxy","State":"running","Health":""},{"Service":"homepage","State":"running","Health":"healthy"},{"Service":"sure-web","State":"running","Health":"healthy"},{"Service":"sure-postgres","State":"running","Health":"healthy"}]' ;;
  *" up "*|*" rm "*)
    for c in tsdproxy homepage sure-postgres sure-redis sure-web sure-worker; do
      pace 0.4; echo " Container $c  Started"
    done ;;
  *) echo "(demo) docker $*" ;;
esac
EOF

cat > "$sandbox/bin/make" <<'EOF'
#!/usr/bin/env bash
# Fake make: each setup target prints a few lines over a couple of seconds.
pace() { [[ -n ${CI:-} ]] || sleep "$1"; }  # the waits are for a person watching
target=${1:-}
case $target in
  *-key)
    read -r -s -p "(demo) ${target%-key} API key (input hidden): " _; echo; echo "Saved in .env (demo: not really)." ;;
  *)
    for line in "Connecting to the API" "Applying settings" "Checking the result"; do
      pace 0.7; echo "(demo) $target: $line"
    done
    if [[ ${DEMO_FAIL:-} == "$target" ]]; then echo "(demo) $target: HTTP 503 from the service"; exit 3; fi ;;
esac
EOF
chmod +x "$sandbox/bin/docker" "$sandbox/bin/make"

cd "$sandbox/repo"
export PATH="$sandbox/bin:$PATH"
failed=0
hs() { ./homeserver "$@" || failed=1; }
quiet() { local out; out=$(./homeserver "$@" 2>&1) || { echo "$out" >&2; exit 1; }; }
pause() { [[ -t 0 ]] && read -r -p $'\n(Enter for the next step) ' _ || true; }

# No .env yet: init makes it and asks what a first install asks, the data folder included. Enter
# there takes a folder inside the sandbox, where a real install offers /srv or ~/homeserver-data.
export HOMESERVER_DATA_DEFAULT="$sandbox/data"

if [[ $# -gt 0 ]]; then
  [[ $1 == init ]] || quiet init --no-setup
  ./homeserver "$@"
  exit
fi

echo "🧪 Demo mode: fake docker and make in a throwaway folder. Nothing real changes."
if [[ -n ${DEMO_PRESET:-} ]]; then hs init --preset "$DEMO_PRESET"
elif [[ -t 0 ]]; then hs init
else hs init --preset everything; fi
# Whatever init's questions were left empty, so the rest of the tour can run.
[[ $(./homeserver env get TS_TAILNET 2>/dev/null) == *XXXX* ]] && quiet env set TS_TAILNET tail1234.ts.net
authkey=$(./homeserver env get APPDATA_DIR)/tsdproxy/authkey
[[ -s $authkey ]] || { mkdir -p "$(dirname "$authkey")" && echo "tskey-demo" > "$authkey"; }
[[ -n $(./homeserver env get TORBOX_API_KEY 2>/dev/null) ]] || printf 'demo-key' | quiet env set TORBOX_API_KEY -
[[ -n $(./homeserver env get MEDIA_LANGUAGE 2>/dev/null) ]] || quiet env set MEDIA_LANGUAGE en
# The disks a person plugs in (the backup disk): every folder doctor says is missing.
{ ./homeserver --json doctor || true; } | python3 -c '
import json, sys
print("\n".join(p["path"] for p in json.load(sys.stdin)["problems"] if "path" in p))' | while read -r folder; do
  [[ -z $folder ]] || mkdir -p "$folder"
done
pause
echo; echo "\$ ./homeserver doctor"
hs doctor
pause
echo; echo "\$ ./homeserver up"
hs up
pause
echo; echo "\$ ./homeserver setup --all"
hs setup --all
pause
echo; echo "\$ ./homeserver status"
hs status
hs urls
# Every --json answer has the shape docs/cli-standard.md sets.
scripts/cli-conformance.py ./homeserver "" modules doctor status urls "setup --list" "env get" "env get NO_SUCH_KEY" \
  "up --dry-run" "update --check" phone "panel --offline" "env set 'not a name' x" >&2 || failed=1
if [[ $failed == 1 ]]; then echo "(demo) a command above failed" >&2; fi
exit $failed
