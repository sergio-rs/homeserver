#!/usr/bin/env python3
"""Writes app-languages.json and arr-languages.json beside it: the language and country codes each
app takes, read from its source at the version stacks/*/compose.yaml pins. tests/test_language.py
checks every row of scripts/language.py against them.

    python3 tests/fixtures/app-languages.py     # after an image moves to a version with new languages

Set each app's tag below to the release the image holds (Sonarr's and Radarr's carry a build number).
"""
import json
import re
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
RAW = "https://raw.githubusercontent.com"
SOURCES = {
    "sonarr": ("Sonarr/Sonarr", "v4.0.20.3014", ["src/NzbDrone.Core/Languages/Language.cs"]),
    "radarr": ("Radarr/Radarr", "v6.4.4.10685", ["src/NzbDrone.Core/Languages/Language.cs"]),
    "bazarr": ("morpheus65535/bazarr", "v1.6.2", ["libs/pycountry/databases/iso639-3.json", "bazarr/languages/custom_lang.py"]),
    "seerr": ("seerr-team/seerr", "v3.5.1", ["server/types/languages.ts"]),
    "jellyfin": ("jellyfin/jellyfin", "v12.4", ["Emby.Server.Implementations/Localization/iso6392.txt",
                                                "Emby.Server.Implementations/Localization/countries.json"]),
}


def source(app):
    """(origin, [text of each file]) of an app's files at its tag."""
    repo, tag, paths = SOURCES[app]
    urls = [f"{RAW}/{repo}/{tag}/{path}" for path in paths]
    texts = []
    for url in urls:
        with urllib.request.urlopen(url, timeout=60) as response:
            texts.append(response.read().decode())
    return {"version": tag, "from": urls}, texts


def arr(app):
    """{name: id} of Sonarr's or Radarr's Language enum, which GET /language serves."""
    origin, (enum,) = source(app)
    return origin, {name: int(number) for number, name in re.findall(r'new Language\((-?\d+), "([^"]+)"\)', enum)}


def bazarr():
    """code2 of Bazarr's languages table: every ISO 639-3 language with two letters, and its own variants."""
    origin, (iso, custom) = source("bazarr")
    codes = {entry["alpha_2"] for entry in json.loads(iso)["639-3"] if "alpha_2" in entry}
    return origin, sorted(codes | set(re.findall(r'^    alpha2 = "(\w+)"', custom, re.M)))


def jellyfin():
    """Jellyfin's cultures as {the code its metadata setting takes: its three-letter codes}, and its countries."""
    origin, (cultures, countries) = source("jellyfin")
    languages = {}
    for line in cultures.splitlines():
        three, bibliographic, two = line.split("|")[:3]
        if two:
            languages[two] = [three] + [bibliographic] * bool(bibliographic)
    return origin, {"languages": languages, "countries": sorted(c["TwoLetterISORegionName"] for c in json.loads(countries))}


def main():
    origins, found = {}, {}
    for app, read in (("sonarr", lambda: arr("sonarr")), ("radarr", lambda: arr("radarr")), ("bazarr", bazarr), ("jellyfin", jellyfin)):
        origins[app], found[app] = read()
    origins["seerr"], (locales,) = source("seerr")
    found["seerr"] = re.findall(r"'([\w-]+)'", locales.split("]")[0])
    for name, apps in (("arr-languages.json", ("radarr", "sonarr")), ("app-languages.json", ("bazarr", "seerr", "jellyfin"))):
        content = {"origin": {app: origins[app] for app in apps}, **{app: found[app] for app in apps}}
        (HERE / name).write_text(json.dumps(content, ensure_ascii=False, indent=1) + "\n")


if __name__ == "__main__":
    main()
