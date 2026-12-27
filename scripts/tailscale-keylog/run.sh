#!/usr/bin/env bash
# Proves that Tailscale Serve, at the version kavita-tailscale runs, writes no Kavita Auth Key to a log
# when a request with one in its URL succeeds, fails to reach Kavita, or is cut off by the client.
# Run it after changing that image. Needs git and Go; downloads Tailscale's source into a temp folder.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
compose="$here/../../stacks/reading/compose.yaml"
version="$(grep -oE 'image: tailscale/tailscale:v[0-9.]+' "$compose" | head -1 | cut -d: -f3)"
[ -n "$version" ] || { echo "no tailscale/tailscale image in $compose" >&2; exit 1; }
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
git -c advice.detachedHead=false clone -q --depth 1 --branch "$version" https://github.com/tailscale/tailscale.git "$work/tailscale"
cp "$here/keylog_test.go" "$work/tailscale/ipn/ipnlocal/kavita_keylog_test.go"
cd "$work/tailscale"
echo "Tailscale $version"
go test ./ipn/ipnlocal -run TestKavitaKeyNotLogged -count=1 -v
