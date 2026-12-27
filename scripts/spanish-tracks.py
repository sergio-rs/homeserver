#!/usr/bin/env python3
"""List what to listen to: Movies and Series whose Spanish track doesn't say which Spanish it is.

    scripts/spanish-tracks.py

Read only. arr-recovery reads the same tracks every day and searches again for Latino-only files;
this is the whole list, one line per season. A track titled just "Spanish", or nothing at all,
could be either dub, and only a listen tells. A release whose name says Castellano counts as saying
Castilian (a Spanish site's tracks are titled just "Español"). Tracks with no language at all are
listed too: they are often the Spanish one.
"""
import json
import os
import runpy
import sys
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
jf_user = runpy.run_path(str(ROOT / "scripts/jellyfin-user.py"))
recovery = runpy.run_path(str(ROOT / "services/arr-recovery/app.py"))
FIELDS = recovery["TRACK_FIELDS"]


def label(item):
    """A season for an episode, the title for a film: one listen settles a whole pack."""
    if item.get("Type") == "Episode":
        return f"{item.get('SeriesName')}, S{item.get('ParentIndexNumber') or 0:02d}"
    return item.get("Name") or "?"


def report(items, castilian=frozenset()):
    found = {field: Counter() for field in FIELDS}
    for item in items:
        name = os.path.basename(item.get("Path") or "")
        field = recovery["track_verdict"](item.get("MediaStreams") or [], name in castilian)
        if field:
            found[field][label(item)] += 1
    lines = []
    for field in FIELDS:
        if found[field]:
            lines += [f"{field} ({sum(found[field].values())}):"]
            lines += [f"- {name} ({count})" for name, count in sorted(found[field].items())]
    return lines or ["Every Spanish track says Castilian."]


def arr(kind, port, key):
    def call(path):
        request = urllib.request.Request(f"http://{jf_user['container_ip'](kind)}:{port}/api/v3/{path}",
                                         headers={"X-Api-Key": key})
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.load(response)
    return call


def main():
    env = jf_user["load_env"]()
    jf = jf_user["Jellyfin"](f"http://{jf_user['container_ip']('jellyfin')}:8096", env["JELLYFIN_API_KEY"])
    calls = {"sonarr": arr("sonarr", 8989, env["SONARR_API_KEY"]), "radarr": arr("radarr", 7878, env["RADARR_API_KEY"])}
    items = recovery["library_tracks"](lambda path: jf.call("GET", "/" + path))
    print("\n".join(report(items, recovery["castilian_files"](calls))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
