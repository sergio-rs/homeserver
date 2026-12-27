#!/usr/bin/env python3
"""Score real release names with the custom formats in scripts/arr-init.py, to see what a rule
change does before it reaches the server.

    scripts/release-history.py --export [--out FILE]   # on the server: refresh the fixture
    scripts/release-history.py --rescore               # accept the current rules' results

The fixture (local/tests/fixtures/release-history.json) holds the names Sonarr and Radarr grabbed and
the library's file names, each with what the *arr parsed from it (languages, resolution, source,
group, the show's original language), the formats the *arr matched at export, and the formats and
score these rules gave it then and whether that score was accepted. tests/test_release_history.py scores every name with the rules as
they are now and lists each one whose formats, score or acceptance changed. Names only: no paths.

--export reads Sonarr's and Radarr's APIs (keys from .env, addresses from Docker) and reports
where this evaluator and the *arrs disagree, which is a bug here. --rescore needs no server.
"""
import argparse
import json
import re
import runpy
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "local/tests/fixtures/release-history.json"
rules = runpy.run_path(str(ROOT / "scripts/arr-init.py"))
SPANISH_LANGUAGE = 3
PROFILES = {rules["PROFILE"]: "spanish", rules["PROFILE_ANIME"]: "anime"}
SCORES = {"spanish": rules["SPANISH_SCORES"], "anime": rules["ANIME_SCORES"]}
# The *arrs' enums, by the names their parse API gives.
SONARR_SOURCES = {"unknown": 0, "television": 1, "televisionRaw": 2, "web": 3, "webRip": 4, "dvd": 5,
                  "bluray": 6, "blurayRaw": 7}
RADARR_SOURCES = {"unknown": 0, "cam": 1, "telesync": 2, "telecine": 3, "workprint": 4, "dvd": 5, "tv": 6,
                  "webdl": 7, "webrip": 8, "bluray": 9}
RADARR_MODIFIERS = {"none": 0, "regional": 1, "screener": 2, "rawhd": 3, "brdisk": 4, "remux": 5}
ORIGINAL, UNKNOWN = -2, 0


def spec_matches(spec, release):
    value = next(f["value"] for f in spec["fields"] if f["name"] == "value")
    kind = spec["implementation"]
    if kind == "ReleaseTitleSpecification":
        hit = bool(re.search(value, release["title"], re.I))
    elif kind == "ReleaseGroupSpecification":
        hit = bool(re.search(value, release.get("group") or "", re.I))
    elif kind == "LanguageSpecification":
        languages = release.get("languages") or [UNKNOWN]
        # A name with no language in it is taken to be in the title's original language.
        if languages == [UNKNOWN] and release.get("original") is not None:
            languages = [release["original"]]
        hit = (release.get("original") if value == ORIGINAL else value) in languages
    elif kind == "ResolutionSpecification":
        hit = release.get("resolution") == value
    elif kind == "SourceSpecification":
        sources = SONARR_SOURCES if release["app"] == "sonarr" else RADARR_SOURCES
        hit = sources.get(release.get("source")) == value
    elif kind == "QualityModifierSpecification":
        hit = release["app"] == "radarr" and RADARR_MODIFIERS.get(release.get("modifier")) == value
    else:
        raise ValueError(f"no evaluator for {kind}")
    return hit != spec["negate"]


def format_matches(specs, release):
    """The *arrs' rule: per kind of condition, every required one holds and, if there are optional
    ones, at least one of them does."""
    kinds = {}
    for spec in specs:
        kinds.setdefault(spec["implementation"], []).append(spec)
    for group in kinds.values():
        required = [s for s in group if s["required"]]
        optional = [s for s in group if not s["required"]]
        if not all(spec_matches(s, release) for s in required):
            return False
        if optional and not any(spec_matches(s, release) for s in optional):
            return False
    return True


def evaluate(release, group_lists):
    """(sorted format names, score) for a release under the current rules. The release-group
    formats take the lists recorded with the fixture."""
    formats = rules["format_specs"](release["app"], SPANISH_LANGUAGE)
    for name, pattern in group_lists.items():
        formats[name] = [rules["spec"]("Release group", "ReleaseGroupSpecification", pattern)]
    scores = SCORES[release["profile"]]
    matched = sorted(name for name, specs in formats.items() if name in scores and format_matches(specs, release))
    return matched, sum(scores[name] for name in matched)


def accepted(score):
    return score >= rules["MIN_FORMAT_SCORE"]


def changes(fixture):
    """What the current rules do differently from the fixture's recorded results."""
    found = []
    for release in fixture["releases"]:
        matched, score = evaluate(release, fixture["groupLists"])
        before, after = release["accepted"], accepted(score)
        if matched == release["formats"] and score == release["score"] and before == after:
            continue
        verdict = ("now REFUSED" if before and not after else "now ACCEPTED" if after and not before
                   else f"score {release['score']} -> {score}")
        added, gone = sorted(set(matched) - set(release["formats"])), sorted(set(release["formats"]) - set(matched))
        found.append((verdict, release["title"], release["profile"], release.get("outcome"),
                      ", ".join([f"+{n}" for n in added] + [f"-{n}" for n in gone])))
    return found


def write(fixture, path):
    """One release per line, so a re-export's diff reads name by name."""
    lines = [json.dumps(r, ensure_ascii=False, sort_keys=True) for r in fixture["releases"]]
    head = json.dumps({k: v for k, v in fixture.items() if k != "releases"}, ensure_ascii=False, indent=1, sort_keys=True)
    path.write_text(head[:-2] + ',\n "releases": [\n' + ",\n".join(lines) + "\n]}\n")


# --- export (on the server) ---

def load_env():
    env = {}
    for line in (ROOT / ".env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            value = value.strip()  # ./homeserver writes '…' around a value with a space
            env[key.strip()] = value[1:-1] if len(value) > 1 and value[0] == value[-1] == "'" else value.strip('"')
    return env


def container_ip(name):
    return subprocess.run(["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}", name],
                          capture_output=True, text=True, check=True).stdout.split()[0]


def api(base, key):
    def call(path):
        request = urllib.request.Request(f"{base}/api/v3/{path}", headers={"X-Api-Key": key})
        with urllib.request.urlopen(request, timeout=300) as response:
            return json.loads(response.read())
    return call


def history(call, event):
    page, records = 1, []
    while True:
        result = call(f"history?page={page}&pageSize=1000&eventType={event}&sortKey=date&sortDirection=descending")
        records += result.get("records", [])
        if page * 1000 >= result.get("totalRecords", 0):
            return records
        page += 1


def names(app, call):
    """{release name: outcome} of every grab, then the library's file names ("in library")."""
    outcomes = {}
    for event, outcome in ((3, "imported"), (4, "failed")):
        for x in history(call, event):
            if x.get("downloadId"):
                outcomes.setdefault(x["downloadId"], outcome)
    found = {}
    for x in history(call, 1):
        found.setdefault(x["sourceTitle"], outcomes.get(x.get("downloadId"), "removed or open"))
    if app == "sonarr":
        for series in call("series"):
            for f in call(f"episodefile?seriesId={series['id']}"):
                if f.get("sceneName"):
                    found.setdefault(f["sceneName"], "in library")
    else:
        for movie in call("movie"):
            f = movie.get("movieFile") or {}
            if f.get("sceneName"):
                found.setdefault(f["sceneName"], "in library")
    return found


def export(out):
    env = load_env()
    apps = {"sonarr": api(f"http://{container_ip('sonarr')}:8989", env["SONARR_API_KEY"]),
            "radarr": api(f"http://{container_ip('radarr')}:7878", env["RADARR_API_KEY"])}
    group_lists = {}
    for cf in apps["sonarr"]("customformat"):
        if cf["name"] in rules["GROUP_FORMATS"]:
            group_lists[cf["name"]] = cf["specifications"][0]["fields"][0]["value"]
    releases, disagree, started = [], [], time.time()
    for app, call in apps.items():
        profiles = {p["id"]: PROFILES.get(p["name"]) for p in call("qualityprofile")}
        found = names(app, call)
        print(f"{app}: {len(found)} names", file=sys.stderr)
        for title, outcome in sorted(found.items()):
            parsed = call("parse?" + urllib.parse.urlencode({"title": title}))
            item = parsed.get("series") or parsed.get("movie") or {}
            profile = profiles.get(item.get("qualityProfileId"))
            info = parsed.get("parsedEpisodeInfo") or parsed.get("parsedMovieInfo") or {}
            if not profile or not info:
                continue  # not matched to a title in either profile: nothing to score
            quality = (info.get("quality") or {}).get("quality") or {}
            release = {"title": title, "app": app, "profile": profile,
                       "languages": [lang["id"] for lang in parsed.get("languages") or []],
                       "original": (item.get("originalLanguage") or {}).get("id"),
                       "resolution": quality.get("resolution"), "source": quality.get("source"),
                       "modifier": quality.get("modifier"), "group": info.get("releaseGroup"), "outcome": outcome,
                       "arr": sorted(c["name"] for c in parsed.get("customFormats") or [])}
            release["formats"], release["score"] = evaluate(release, group_lists)
            release["accepted"] = accepted(release["score"])
            scored = sorted(n for n in release["arr"] if n in SCORES[profile])
            if scored != release["formats"]:
                disagree.append((title, scored, release["formats"]))
            releases.append(release)
    fixture = {"exported": time.strftime("%Y-%m-%d"), "groupLists": group_lists,
               "releases": sorted(releases, key=lambda r: (r["app"], r["title"]))}
    write(fixture, Path(out))
    print(f"{len(releases)} releases in {time.time() - started:.0f} s -> {out}", file=sys.stderr)
    print(f"evaluator disagrees with the *arrs on {len(disagree)}", file=sys.stderr)
    for title, arr, ours in disagree[:30]:
        print(f"  {title}\n    *arr: {arr}\n    here: {ours}", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--export", action="store_true", help="read the *arrs and write the fixture")
    mode.add_argument("--rescore", action="store_true", help="record the current rules' results in the fixture")
    ap.add_argument("--out", default=str(FIXTURE))
    args = ap.parse_args()
    if args.export:
        return export(args.out)
    fixture = json.loads(FIXTURE.read_text())
    for verdict, title, profile, outcome, diff in changes(fixture):
        print(f"{verdict:22} [{profile}] {title} ({outcome}) {diff}")
    for release in fixture["releases"]:
        release["formats"], release["score"] = evaluate(release, fixture["groupLists"])
        release["accepted"] = accepted(release["score"])
    write(fixture, FIXTURE)


if __name__ == "__main__":
    main()
