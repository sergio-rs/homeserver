#!/usr/bin/env bash
# Tag the newest commit CI passed on main (`deployable`) as the next release and push the tag.
# .github/workflows/release.yml then checks it, publishes the release notes and moves the branches
# servers follow: `beta` to every release, `stable` to the final ones only, so a beta or a release
# candidate never reaches a server on the default channel. The tag is signed with the release key
# (scripts/public-export.py says how to make it): servers refuse a release without it.
#
# The version comes from the last release (scripts/version.py), the usual one first: after the dated
# releases it is v1.0.0, or a beta or release candidate of it; after v1.0.0-beta.1 it is
# v1.0.0-beta.2, or the first release candidate, or v1.0.0 itself; after v1.0.0 it is v1.0.1, v1.1.0,
# or a beta or release candidate of v1.1.0.
#
#   scripts/release.sh            # lists the kinds the next release can be, asks which, then asks to publish
#   scripts/release.sh rc         # that kind (beta, rc, final, patch or minor), then asks to publish
#   scripts/release.sh --yes      # the first kind listed (or the one named), without asking
set -euo pipefail
cd "$(dirname "$0")/.."

kind="" yes=""
for arg in "$@"; do
  case $arg in
    --yes) yes=1 ;;
    beta | rc | final | patch | minor) kind=$arg ;;
    *) echo "Usage: scripts/release.sh [beta|rc|final|patch|minor] [--yes]" >&2; exit 2 ;;
  esac
done

git fetch -q --tags origin deployable
target=$(git rev-parse FETCH_HEAD)
last=$(scripts/version.py newest)
if [[ -n $last ]] && git merge-base --is-ancestor "$target" "$last"; then
  # A beta or a release candidate that proved good becomes the next kind as it is, on the same commit.
  scripts/version.py prerelease "$last" || { echo "Nothing new: $last already has every commit CI passed."; exit 0; }
  echo "No commit since $last: the release gives the same files their next name."
fi
key=$(scripts/public-export.py key "$target")
if [[ -z $kind && -z $yes ]]; then
  echo "The release after ${last:-none} can be:"
  scripts/version.py choices | awk '{ printf "  %-6s %s%s\n", $1, $2, NR == 1 ? "   (Enter)" : "" }'
  read -r -p "Which kind? " kind
fi
tag=$(scripts/version.py next ${kind:+"$kind"})
if [[ $(scripts/version.py channels "$tag") == *stable* ]]; then
  reach="Every server on the releases channel updates to it, and those on beta too."
else
  reach="Only servers on the beta channel update to it: the releases channel waits for the final version."
fi

echo "$tag, on $(git log -1 --format='%h %s' "$target")"
git log --format='  %s' "${last:+$last..}$target"
echo "$reach"
if [[ -z $yes ]]; then
  read -r -p "Publish $tag? [y/N] " answer
  [[ $answer == [yY]* ]] || exit 1
fi
git -c gpg.format=ssh -c user.signingkey="$key" tag -s "$tag" -m "$tag" "$target"
git push -q origin "$tag"
echo "Pushed $tag. The Release workflow publishes it: gh run watch, or the Actions tab."
