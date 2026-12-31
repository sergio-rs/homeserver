#!/usr/bin/env python3
"""Set up the automation stack through the apps' APIs.

Idempotent: everything is looked up by name first and only created when missing, so it's safe to
re-run after changing something here. Run after `make up`. Parts that need a debrid key
(Decypharr, the debrid search indexers) are skipped until REAL_DEBRID_API_KEY or TORBOX_API_KEY is set
in .env.

Talks to the containers directly on the Docker network (no dependency on the tailnet).
"""
import getpass
import json
import runpy
import secrets
import string
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
language = runpy.run_path(str(ROOT / "scripts/language.py"))["language"]

# Custom-format scores. Language outranks resolution; a Latino-only release is never accepted.
SCORE_CASTELLANO = 1000
# Extra for releases that say "Castellano" outright (the Spanish sites do); a bare "ES"/"Spanish"
# tag on an international release can turn out to be a Latino dub.
SCORE_CASTELLANO_EXPLICIT = 200
# The adapter's [SpaUnverified]: the file's one Spanish track is titled just "Spanish", which was
# Latino as often as not. It still beats original audio (0–120), but loses to any release that
# says Castilian (1200+).
SCORE_SPANISH_UNVERIFIED = -500
SCORE_2160P = 100
# Below 4K, so a Spanish 4K still wins, but enough that a Spanish 1080p replaces a Spanish 720p.
SCORE_1080P = 50
SCORE_MULTI = 20
SCORE_LATINO_ONLY = -10000
# Brazilian Portuguese dubs ("Dublado") get mislabelled Spanish upstream; never accepted either.
SCORE_BRAZILIAN_DUB = -10000
# A dub in a language nobody here watches (Italian, Dutch...) without English or Spanish next to it.
SCORE_FOREIGN_DUB = -10000
SCORE_ANIME_MULTISUBS = 100
# Spanish subtitles read from the file by AIOStreams (the adapter tags them [SubsES]).
SCORE_ANIME_SPANISH_SUBS = 150
# Anime keeps its original audio; a Spanish dub on top of it (MULTI/DUAL) is a bonus for viewers
# who'd rather listen in Spanish: Castilian first, Latino next. Castilian beats Latino even when
# the Latino release also bundles subtitles.
SCORE_ANIME_CASTELLANO_DUB = 300
SCORE_ANIME_LATINO_DUB = 150
# A Spanish remux (600–820) beats original-audio encodes (0–120), but every Spanish encode
# (1000+) beats a 4K remux. Non-Spanish remuxes score below the minimum (MIN_FORMAT_SCORE).
SCORE_4K_REMUX = -500
# Same trick for SD (DVDrips and the like): a Castilian SD release (500+) beats any original-audio
# encode, while an original-audio SD one scores below the minimum and is never grabbed.
SCORE_SD = -500
# A whole disc ("[FullBluRay 1080p]", "[FullUHD 2160p]") arrives as a folder of numbered pieces that
# Radarr can't import: 6 of the 7 grabbed here failed. A last resort in Castilian.
SCORE_FULL_DISC = -500
# Release groups judged by their record in this library: arr-recovery's weekly group_tick fills
# these formats' group lists from the files' real languages and how their grabs ended. arr-init
# only creates them and never resets the lists. A problem group stays a last resort (above the
# minimum), losing to any other release; a proven one wins a tie.
GROUP_FORMATS = {"Proven group (Spanish)": "spanish", "Problem group (Spanish)": "spanish",
                 "Proven group (anime)": "anime", "Problem group (anime)": "anime"}
NO_GROUP = r"^(?!)$"  # matches nothing, until the first weekly record
SCORE_PROVEN_GROUP = 50
SCORE_PROBLEM_GROUP = -50
# Low enough for a problem group's release, high enough that the -500 and -10000 formats are refused.
MIN_FORMAT_SCORE = -100

PROFILE = "ES - 1080p + 4K"
PROFILE_ANIME = "Anime - original audio"

# Qualities accepted, merged into one group so the custom-format score (language first) decides
# between them instead of resolution. Spanish profiles also allow 4K remuxes and SD, both only
# when Castilian (see SCORE_4K_REMUX and SCORE_SD).
QUALITIES = [
    "HDTV-720p", "WEBRip-720p", "WEBDL-720p", "Bluray-720p",
    "HDTV-1080p", "WEBRip-1080p", "WEBDL-1080p", "Bluray-1080p", "Remux-1080p", "Bluray-1080p Remux",
    "HDTV-2160p", "WEBRip-2160p", "WEBDL-2160p", "Bluray-2160p",
]
REMUX_4K_QUALITIES = ["Remux-2160p", "Bluray-2160p Remux"]
SD_QUALITIES = ["SDTV", "DVD", "WEBDL-480p", "WEBRip-480p", "Bluray-480p", "Bluray-576p"]

def load_env():
    env = {}
    for line in ENV_FILE.read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()  # ./homeserver writes '…' around a value with a space
            env[k.strip()] = v[1:-1] if len(v) > 1 and v[0] == v[-1] == "'" else v.strip('"')
    return env


def set_env(key, value):
    if " " in value:  # a folder on "My Passport": in quotes, as ./homeserver writes it, so Compose and bash read it whole
        value = f"'{value}'" if "'" not in value else '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    lines = ENV_FILE.read_text().splitlines()
    for i, line in reversed(list(enumerate(lines))):  # the last line for a key is the one that counts
        if line.startswith(f"{key}="):
            lines[i] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    ENV_FILE.write_text("\n".join(lines) + "\n")
    ENV_FILE.chmod(0o600)


def services_on():
    """The services the modules and extras that are on run (COMPOSE_PROFILES in .env)."""
    return set(subprocess.run(["docker", "compose", "config", "--services"], cwd=ROOT,
                              capture_output=True, text=True, check=True).stdout.split())


def amd_gpu(device, drm="/sys/class/drm"):
    """Whether the render node in QSV_DEVICE is an AMD graphics chip, which transcodes through VA-API.
    Anything else there is Intel, as it always was, and uses Quick Sync."""
    try:
        return Path(drm, Path(device).resolve().name, "device/vendor").read_text().strip() == "0x1002"
    except OSError:
        return False


def container_ip(name):
    result = subprocess.run(
        ["docker", "inspect", "-f", "{{json .NetworkSettings.Networks}}", name],
        capture_output=True, text=True, check=True)
    networks = json.loads(result.stdout)
    # Services such as Immich and Backrest also have an isolated database network.
    candidates = [networks.get("proxy", {})] + list(networks.values())
    for network in candidates:
        if network.get("IPAddress"):
            return network["IPAddress"]
    sys.exit(f"container {name} is not running")


def http(method, url, body=None, headers=None, timeout=120):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {url} -> {e.code}: {e.read().decode(errors='replace')[:400]}") from None
    try:
        return json.loads(raw) if raw else None
    except json.JSONDecodeError:
        return raw.decode(errors="replace")


class Arr:
    """Minimal client for Radarr/Sonarr/Prowlarr."""

    def __init__(self, name, port, api_version, key):
        self.name = name
        self.base = f"http://{container_ip(name)}:{port}/api/{api_version}"
        self.headers = {"X-Api-Key": key}
        for _ in range(60):
            try:
                self.get("system/status")
                return
            except (RuntimeError, urllib.error.URLError, OSError):
                time.sleep(3)
        sys.exit(f"{name} did not become ready")

    def get(self, path):
        return http("GET", f"{self.base}/{path}", headers=self.headers)

    def post(self, path, body):
        return http("POST", f"{self.base}/{path}", body, self.headers)

    def put(self, path, body):
        return http("PUT", f"{self.base}/{path}", body, self.headers)

    def delete(self, path):
        return http("DELETE", f"{self.base}/{path}", headers=self.headers)

    def ensure(self, path, name, build, key="name"):
        """Return the existing item called `name`, or create it from build()."""
        for item in self.get(path):
            if item.get(key) == name:
                return item
        item = self.post(path, build())
        print(f"  {self.name}: created {path} '{name}'")
        return item

    def from_schema(self, path, implementation, fields, **top):
        """Build a provider (download client, indexer, application...) from its schema."""
        schema = next(s for s in self.get(f"{path}/schema") if s["implementation"] == implementation)
        for f in schema["fields"]:
            if f["name"] in fields:
                f["value"] = fields[f["name"]]
        schema.update(top)
        return schema


def spec(name, implementation, value, negate=False, required=True):
    return {"name": name, "implementation": implementation, "negate": negate, "required": required,
            "fields": [{"name": "value", "value": value}]}


# A bare "LAT" token counts too: packs are often named "WEB-DL.LAT.ENG". Latvian is never wanted either.
# Two groups whose "DUAL" Spanish turned out to be Latino are listed by name (one on a cartoon
# series, one on anime BDs whose only Spanish tracks are "Español (Latam)", named as a "[Group]"
# prefix or a "-Group" suffix).
LATINO_TITLE = (r"\[LATINO\]|\blatino\b|\blat(am)?[ ._-]?(spa|esp)\b|\b(spa|esp)[ ._-]?lat(am)?\b"
                r"|(?<![a-z0-9])lat(am)?(?![a-z0-9])|-artdeco\b|[\[-]a&c\b")
# Anime release names that carry a dub next to the original audio: MULTi/DUAL (audio or dub, not
# "Multi.Subs"), or the audio listed with Japanese in it ("ESP-JAP-CAT", "LAT.JAP.ENG").
ANIME_DUB_TITLE = (r"\b(multi|dual)(?![ ._-]?subs?\b)[ ._-]?(audio|dub)?\b"
                   r"|\b(jap|jpn|japanese|japon[eé]s)\b")
# Castilian next to Latino: the adapter's [SPANISH] flag beside [LATINO], or "ES/LAT".
CASTILIAN_TOO = r"castellano|\[SPANISH\]|\bES[ ./-]LAT\b"
# A Spanish audio track in an anime name; "SUB-ESP", "Subs ESP" and "Sub. Español" are subtitles.
SPANISH_DUB_TITLE = (CASTILIAN_TOO + r"|(?<!sub[ ._-])(?<!subs[ ._-])\b(esp|spa|spanish)\b")
# Latino with nothing in the name saying Castilian is there as well.
LATINO_WITHOUT_CASTILIAN = rf"^(?!.*({CASTILIAN_TOO})).*({LATINO_TITLE})"
# "Dublado", and two groups by name: one whose "DUAL" is a Brazilian dub without saying so, and one
# whose releases are Brazilian Portuguese only with nothing in the name.
BRAZILIAN_TITLE = r"\bdublad[oa]\b|-olympus\b|-rarbr\b"
# Anime dubbed into another language, with nothing in the name saying the Japanese audio is there
# too ("Dragon.Ball.GT.S01E01-64.BDMux.1080p.HEVC.AAC.ITA" is Italian only). "SUB ITA" and the
# subtitle lists of multi-subs releases ("[ENG][FRE][GER][ITA]") are subtitles.
FOREIGN_DUB_TITLE = (r"(?<!sub[ ._-])(?<!subs[ ._-])"
                     r"\b(ita|italian[oa]?|ger|german|deu|deutsch|fre|french|truefrench|vff?|rus|russian)\b")
# The same for films and series, where the language words also turn up in titles ("The French
# Dispatch"): a language counts only after the year, resolution or episode ("Gen.V.S02E03.ITA",
# "Film.2021.FRENCH.1080p"), or when it says it's a dub ("NL Gesproken", "German Dub"). Dutch and
# Polish join the list: the Dutch "Legend of Korra 1 tm 4 NL Gesproken" got grabbed.
FOREIGN_LANGUAGE = (r"(ita|italian[oa]?|ger|german|deu|deutsch|fre|french|truefrench|vff?|rus|russian"
                    r"|nl|dutch|nederlands|flemish|polish|lektor|hindi)")
FOREIGN_ONLY_TITLE = (rf"(\b(19|20)\d\d\b|\b\d{{3,4}}[pi]\b|\bS\d{{1,2}}(E\d+)?\b|\b\d{{1,2}}x\d{{2}}\b).*"
                      rf"(?<!sub[ ._-])(?<!subs[ ._-])\b{FOREIGN_LANGUAGE}\b"
                      rf"|\b{FOREIGN_LANGUAGE}[ ._-]?(dub|dubbed|audio)\b|\bgesproken\b")
# Dutch tags the *arrs don't read as a language: to them the release is in an unknown language,
# which they count as the original, so "Foreign dub" lets it through. Nothing here is Dutch-made.
# "NL Subs" is subtitles.
DUTCH_TITLE = (r"(\b(19|20)\d\d\b|\b\d{3,4}[pi]\b|\bS\d{1,2}(E\d+)?\b|\b\d{1,2}x\d{2}\b).*\b(nl|vlaams)\b(?![ ._-]?subs?\b)"
               r"|\b(nl|vlaams)[ ._-]?(dub|dubbed|audio|gesproken)\b|\bgesproken\b")
# English, Japanese or a second track next to it: "ITA.ENG", "Eng.Fre.Ger", "ITA.JAP", the German
# scene's "GERMAN.DL" (not the "DL" of "WEB-DL").
ENGLISH_OR_DUAL_TITLE = r"\b(eng|english|jap|jpn|japanese|multi|dual)\b|(?<!web[ ._-])\bdl\b"


def language_id(arr, name):
    """Sonarr's or Radarr's own id for a language, by its name there (scripts/language.py's arr): the
    two apps number languages apart from 26 up."""
    ids = {entry["name"]: entry["id"] for entry in arr.get("language")}
    if name not in ids:
        sys.exit(f"{arr.name} has no language named {name!r}: update it, or set another MEDIA_LANGUAGE.")
    return ids[name]


def format_specs(app, lang_spanish):
    """{name: specifications} of the language/resolution custom formats, for "sonarr" or "radarr".

    Latino is matched on the release name: the *arrs don't parse "LATINO" as a language (and read
    "LAT" as Latvian), and they report "LAT-SPA" as plain Spanish. Also read by
    scripts/release-history.py, which scores real release names with them.
    """
    formats = {
        "Castellano": [spec("Spanish", "LanguageSpecification", lang_spanish),
                       spec("Not LAT-SPA", "ReleaseTitleSpecification",
                            r"\blat(am|ino)?[ ._-]?(spa|esp)\b|\b(spa|esp)[ ._-]?lat(am|ino)?\b", negate=True)],
        # The adapter's [CASTELLANO] (a track titled so), or a Spanish site's "[Cap.703]".
        "Castellano (explicit)": [spec("Says Castellano", "ReleaseTitleSpecification", r"castellano|\[cap\.\d{3,4}")],
        "Spanish unverified": [spec("Lone Spanish track", "ReleaseTitleSpecification", r"\[SpaUnverified\]")],
        "Latino only": [spec("Latino", "ReleaseTitleSpecification", LATINO_TITLE),
                        spec("Not tagged Castellano", "ReleaseTitleSpecification",
                             r"\[SPANISH\]|castellano", negate=True)],
        "Brazilian dub": [spec("Dublado", "ReleaseTitleSpecification", BRAZILIAN_TITLE)],
        # A film or series in its own language is never a dub: Bicycle Thieves in Italian, Dark in German.
        "Foreign dub": [spec("Foreign language", "ReleaseTitleSpecification", FOREIGN_ONLY_TITLE),
                        spec("Not the original language", "LanguageSpecification", -2, negate=True),
                        spec("No English or second track", "ReleaseTitleSpecification", ENGLISH_OR_DUAL_TITLE,
                             negate=True),
                        spec("No Spanish", "ReleaseTitleSpecification", SPANISH_DUB_TITLE, negate=True),
                        spec("Not multi-subs", "ReleaseTitleSpecification",
                             r"multi(ple)?[ ._-]?sub(title)?s?|\bmsubs\b", negate=True)],
        "Dutch dub": [spec("Dutch", "ReleaseTitleSpecification", DUTCH_TITLE),
                      spec("No English or second track", "ReleaseTitleSpecification", ENGLISH_OR_DUAL_TITLE,
                           negate=True),
                      spec("No Spanish", "ReleaseTitleSpecification", SPANISH_DUB_TITLE, negate=True),
                      spec("Not multi-subs", "ReleaseTitleSpecification",
                           r"multi(ple)?[ ._-]?sub(title)?s?|\bmsubs\b", negate=True)],
        "Multi audio": [spec("Multi", "ReleaseTitleSpecification",
                             r"\b(multi|dual)[ ._-]?(audio)?\b|\bDUAL\b")],
        "2160p": [spec("2160p", "ResolutionSpecification", 2160)],
        "1080p": [spec("1080p", "ResolutionSpecification", 1080)],
        "4K remux fallback": [
            spec("2160p", "ResolutionSpecification", 2160),
            spec("Remux", "QualityModifierSpecification", 5) if app == "radarr"
            else spec("Bluray Raw", "SourceSpecification", 7),
        ],
        "SD": [spec("480p", "ResolutionSpecification", 480, required=False),
               spec("576p", "ResolutionSpecification", 576, required=False),
               # Radarr gives its DVD quality no resolution (0), like a file whose quality it can't tell,
               # which stays out: it can be a 4K one. Sonarr's DVD is 480.
               *([spec("DVD", "ResolutionSpecification", 0, required=False),
                  spec("Known quality", "SourceSpecification", 0, negate=True)] if app == "radarr" else [])],
        "Full disc": [spec("Full disc", "ReleaseTitleSpecification", r"\bfull[ ._-]?(uhd|blu-?ray|bd)\b")],
        "Anime multi-subs": [spec("Multi-subs", "ReleaseTitleSpecification",
                                  r"multi(ple)?[ ._-]?sub(title)?s?|\bmsubs\b|erai-raws")],
        "Anime Spanish subs": [spec("Spanish subtitles", "ReleaseTitleSpecification", r"\[SubsES\]")],
        # Matched on the name only: the *arrs parse "ESP" in "CAT-JAP-ESP" inconsistently, and a
        # format can't say "Spanish language or a Spanish token".
        "Anime Castellano dub": [spec("Dub", "ReleaseTitleSpecification", ANIME_DUB_TITLE),
                                 spec("Spanish", "ReleaseTitleSpecification", SPANISH_DUB_TITLE),
                                 spec("Not Latino alone", "ReleaseTitleSpecification", LATINO_WITHOUT_CASTILIAN,
                                      negate=True)],
        "Anime Latino dub": [spec("Latino", "ReleaseTitleSpecification", LATINO_TITLE),
                             spec("Dub", "ReleaseTitleSpecification", ANIME_DUB_TITLE)],
        # Latino without the original audio next to it: nothing for original-audio viewers.
        "Latino without original audio": [spec("Latino", "ReleaseTitleSpecification", LATINO_TITLE),
                                          spec("No dub", "ReleaseTitleSpecification", ANIME_DUB_TITLE, negate=True),
                                          spec("Not tagged Castellano", "ReleaseTitleSpecification",
                                               r"\[SPANISH\]|castellano", negate=True)],
        "Anime foreign dub": [spec("Foreign language", "ReleaseTitleSpecification", FOREIGN_DUB_TITLE),
                              spec("No original audio", "ReleaseTitleSpecification", ANIME_DUB_TITLE, negate=True),
                              spec("Not multi-subs", "ReleaseTitleSpecification",
                                   r"multi(ple)?[ ._-]?sub(title)?s?|\bmsubs\b|erai-raws", negate=True),
                              spec("No Spanish dub", "ReleaseTitleSpecification", SPANISH_DUB_TITLE, negate=True)],
    }
    formats.update({name: [spec("Release group", "ReleaseGroupSpecification", NO_GROUP)] for name in GROUP_FORMATS})
    return formats


def custom_formats(arr, formats):
    """Create or update the custom formats ({name: specifications}); return {name: id}."""
    existing = {cf["name"]: cf for cf in arr.get("customformat")}
    ids = {}
    for name, specs in formats.items():
        if name in GROUP_FORMATS and name in existing:
            ids[name] = existing[name]["id"]  # its group list is the weekly tick's
            continue
        body = {"name": name, "includeCustomFormatWhenRenaming": False, "specifications": specs}
        if name in existing:
            body["id"] = existing[name]["id"]
            arr.put(f"customformat/{body['id']}", body)
        else:
            body = arr.post("customformat", body)
            print(f"  {arr.name}: created customformat '{name}'")
        ids[name] = body["id"]
    return ids


def quality_profile(arr, name, scores, cf_ids, language=None, allow_remux=False, allow_sd=False):
    """One merged quality group, upgrades until the top custom-format score."""
    def build():
        schema = arr.get("qualityprofile/schema")
        leaves = []

        def walk(items):
            for it in items:
                if it.get("items"):
                    walk(it["items"])
                else:
                    leaves.append(it)
        walk(schema["items"])
        accepted = (QUALITIES + (REMUX_4K_QUALITIES if allow_remux else [])
                    + (SD_QUALITIES if allow_sd else []))
        wanted = [l for l in leaves if l["quality"]["name"] in accepted]
        others = [l for l in leaves if l["quality"]["name"] not in accepted]
        for l in others:
            l["allowed"] = False
        for l in wanted:
            l["allowed"] = True
        group = {"id": 1000, "name": "Accepted", "allowed": True, "items": wanted}
        schema.update({
            "name": name,
            "items": others + [group],
            "cutoff": 1000,
            "upgradeAllowed": True,
            "minFormatScore": MIN_FORMAT_SCORE,
            # The best a release can score: it has one resolution.
            "cutoffFormatScore": max(sum(v for v in scores.values() if v > 0)
                                     - min(scores.get("2160p", 0), scores.get("1080p", 0)), 1),
            "minUpgradeFormatScore": 1,
        })
        for fi in schema["formatItems"]:
            fi["score"] = next((s for n, s in scores.items() if cf_ids[n] == fi["format"]), 0)
        if language is not None:
            schema["language"] = language
        return schema
    for existing in arr.get("qualityprofile"):
        if existing["name"] == name:
            # Refresh allowed qualities as well as scores, so re-runs apply policy changes.
            desired = build()
            for field in ("items", "cutoff", "formatItems", "cutoffFormatScore", "minFormatScore"):
                existing[field] = desired[field]
            if language is not None:
                existing["language"] = language
            return arr.put(f"qualityprofile/{existing['id']}", existing)
    profile = arr.post("qualityprofile", build())
    print(f"  {arr.name}: created qualityprofile '{name}'")
    return profile


SPANISH_SCORES = {"Castellano": SCORE_CASTELLANO, "Castellano (explicit)": SCORE_CASTELLANO_EXPLICIT,
                  "Spanish unverified": SCORE_SPANISH_UNVERIFIED,
                  "Latino only": SCORE_LATINO_ONLY, "Brazilian dub": SCORE_BRAZILIAN_DUB,
                  "Foreign dub": SCORE_FOREIGN_DUB, "Dutch dub": SCORE_FOREIGN_DUB,
                  "Multi audio": SCORE_MULTI, "2160p": SCORE_2160P,
                  "1080p": SCORE_1080P, "4K remux fallback": SCORE_4K_REMUX, "SD": SCORE_SD, "Full disc": SCORE_FULL_DISC,
                  "Proven group (Spanish)": SCORE_PROVEN_GROUP, "Problem group (Spanish)": SCORE_PROBLEM_GROUP}
# Anime: original audio. Releases that bundle subtitles in several languages (usually including
# Spanish) are preferred, and more so ones that also carry a Spanish dub, Castilian over Latino, so
# one file suits both original-audio and dubbed viewers. Spanish subtitles the adapter read in the
# file ([SubsES]) count more than a "Multi-Subs" name; Bazarr fills in Spanish subs otherwise.
# Latino, or a dub in another language, without the original audio is never accepted.
ANIME_SCORES = {"Anime multi-subs": SCORE_ANIME_MULTISUBS, "Anime Spanish subs": SCORE_ANIME_SPANISH_SUBS,
                "Anime Castellano dub": SCORE_ANIME_CASTELLANO_DUB, "Anime Latino dub": SCORE_ANIME_LATINO_DUB,
                "2160p": 10, "Latino without original audio": SCORE_LATINO_ONLY,
                "Anime foreign dub": SCORE_FOREIGN_DUB, "Brazilian dub": SCORE_BRAZILIAN_DUB,
                "Proven group (anime)": SCORE_PROVEN_GROUP, "Problem group (anime)": SCORE_PROBLEM_GROUP}


def spanish_quality_profile(arr, cf):
    return quality_profile(
        arr, PROFILE, SPANISH_SCORES, cf,
        language={"id": -1, "name": "Any"} if arr.name == "radarr" else None,
        allow_remux=True, allow_sd=True)


def anime_quality_profile(arr, cf, scores=ANIME_SCORES):
    film = arr.name == "radarr"
    return quality_profile(arr, PROFILE_ANIME, scores, cf,
                           language={"id": -1, "name": "Any"} if film else None, allow_remux=film)


# Any language but Spanish: the profile prefers releases in it over resolution, as Spanish does,
# with none of Spanish's rules. A preference and not Radarr's profile language, which would refuse
# every other language (a film in its original one too); Sonarr's profiles have no language.
SCORE_LANGUAGE = 1000
# The same language's other variant (Castilian for a Latin American household, Portugal's for a
# Brazilian one): after the household's own, before a release in any other language.
SCORE_LANGUAGE_VARIANT = 500
PLAIN_ANIME_SCORES = {"Anime multi-subs": SCORE_ANIME_MULTISUBS, "2160p": 10}


def plain_scores(lang):
    """The plain profile's scores: the language first when the household watches dubbed (MEDIA_AUDIO),
    resolution alone when it watches the original audio with subtitles."""
    preferred = {"Preferred language": SCORE_LANGUAGE} if lang.dubbed else {}
    variant = {"Preferred language (other variant)": SCORE_LANGUAGE_VARIANT} if lang.dubbed and lang.also else {}
    return {**preferred, **variant, "2160p": SCORE_2160P, "1080p": SCORE_1080P}


def plain_format_specs(arr, lang):
    """The custom formats for a language with no rules of its own (see plain_scores)."""
    specs = format_specs(arr.name, None)
    names = {"Preferred language": lang.arr, "Preferred language (other variant)": lang.also}
    return {**{name: [spec(names[name], "LanguageSpecification", language_id(arr, names[name]))]
               for name in plain_scores(lang) if name in names},
            **{name: specs[name] for name in ("2160p", "1080p", "Anime multi-subs")}}


def quality_profiles(arr, lang):
    """The custom formats and both quality profiles, for the household's language. Spanish watched
    dubbed has its own rules (Castilian over Latino, no foreign dubs); anything else the plain ones."""
    if lang.castilian:
        cf = custom_formats(arr, format_specs(arr.name, language_id(arr, lang.arr)))
        spanish_quality_profile(arr, cf)
        anime_quality_profile(arr, cf)
        return
    cf = custom_formats(arr, plain_format_specs(arr, lang))
    quality_profile(arr, lang.profile, plain_scores(lang), cf,
                    language={"id": -1, "name": "Any"} if arr.name == "radarr" else None)
    anime_quality_profile(arr, cf, PLAIN_ANIME_SCORES)


def anime_auto_tag(arr):
    """Tag every anime series and film, so Bazarr gives it the anime subtitles profile. Radarr has
    no anime type: there it is Japanese animation, and arr-recovery moves those films to the anime
    profile."""
    tag = arr.ensure("tag", ANIME_TAG, lambda: {"label": ANIME_TAG}, key="label")
    specifications = ([spec("Japanese", "OriginalLanguageSpecification", RADARR_JAPANESE),
                       spec("Animation", "GenreSpecification", ["Animation"])] if arr.name == "radarr"
                      else [spec("Anime", "SeriesTypeSpecification", 2)])
    arr.ensure("autotagging", "Anime", lambda: {
        "name": "Anime", "removeTagsAutomatically": True, "tags": [tag["id"]],
        "specifications": specifications})


def qbittorrent_client(arr, category_field, category, arr_url, arr_key):
    """Decypharr poses as qBittorrent; it identifies the calling app by username/password."""
    host = "arr-recovery" if arr.name in ("sonarr", "radarr") else "decypharr"
    body = arr.from_schema(
        "downloadclient", "QBittorrent",
        {"host": host, "port": 8282, "useSsl": False, "username": arr_url, "password": arr_key,
         category_field: category},
        name="Decypharr", enable=True, protocol="torrent", priority=1,
        removeCompletedDownloads=True, removeFailedDownloads=True)
    existing = next((c for c in arr.get("downloadclient") if c["name"] == "Decypharr"), None)
    if existing:
        # Preserve user tuning; only refresh connection/category fields for this client.
        for field in existing["fields"]:
            desired = next((f for f in body["fields"] if f["name"] == field["name"]), None)
            if desired and field["name"] in {"host", "port", "useSsl", "username", "password", category_field}:
                field["value"] = desired.get("value")
        body = existing
    arr.post("downloadclient/test", body)
    if existing:
        arr.put(f"downloadclient/{existing['id']}", body)
    else:
        arr.post("downloadclient", body)


def root_folders(arr, paths):
    existing = {r["path"].rstrip("/") for r in arr.get("rootfolder")}
    for p in paths:
        if p not in existing:
            arr.post("rootfolder", {"path": p})
            print(f"  {arr.name}: root folder {p}")


def media_management(arr):
    cfg = arr.get("config/mediamanagement")
    cfg.update({
        # Let language custom-format scores win over a fallback release's REPACK/PROPER revision.
        "downloadPropersAndRepacks": "doNotPrefer",
        # Imports from the download folder are hardlinks of the symlinks (same filesystem).
        "copyUsingHardlinks": True,
        "skipFreeSpaceCheckWhenImporting": True,
        "importExtraFiles": True,
        "extraFileExtensions": "srt,ass,sub",
        "recycleBin": "",
        "deleteEmptyFolders": True,
        "autoUnmonitorPreviouslyDownloadedMovies": False,
    })
    arr.put(f"config/mediamanagement/{cfg['id']}", cfg)


def info_logging(arr):
    """Log at Info: Debug writes ~1 MB every 20 minutes while stuck downloads are re-checked."""
    cfg = arr.get("config/host")
    if cfg.get("logLevel") == "info":
        return
    cfg["logLevel"] = "info"
    try:
        arr.put(f"config/host/{cfg['id']}", cfg)
        print(f"  {arr.name}: log level set to info")
    except RuntimeError as e:
        print(f"  {arr.name}: could not set the log level ({e}); set it under Settings > General")


def notification(arr, implementation, name, fields, events, test=True):
    """Create or update the connection `name` with only `events` (those the app supports) on.

    With test=False an unchanged connection isn't saved again: saving runs the provider's test,
    which for ntfy pushes a message to the phone on every re-run."""
    body = arr.from_schema("notification", implementation, fields, name=name, tags=[])
    for field in body:
        if field.startswith("on") and isinstance(body[field], bool):
            body[field] = field in events and body.get("supports" + field[0].upper() + field[1:], False)
    existing = next((n for n in arr.get("notification") if n["name"] == name), None)
    if existing:
        body["id"] = existing["id"]
        # Empty values are compared as equal: Sonarr stores an unset list field (ntfy's tags) as [].
        values = lambda item: {f["name"]: f.get("value") or None for f in item["fields"]}
        if not test and values(existing) == values(body) and all(
                existing.get(k) == body[k] for k in body if k.startswith("on")):
            return False
    if test:
        # Validate connectivity before saving; provider validation also runs on create/update.
        arr.post("notification/test", body)
    if existing:
        arr.put(f"notification/{existing['id']}", body)
    else:
        arr.post("notification", body)
    return True


def jellyfin_notification(arr, env):
    """Refresh Jellyfin after imports, upgrades, renames and deletions; update on re-run."""
    key = env.get("JELLYFIN_API_KEY")
    if not key:
        raise RuntimeError("Missing JELLYFIN_API_KEY: run make media-init or add a Jellyfin API key to .env")
    notification(arr, "MediaBrowser", "Jellyfin",
                 {"host": "jellyfin", "port": 8096, "useSsl": False, "urlBase": "", "apiKey": key,
                  "notify": False, "updateLibrary": True, "mapFrom": "", "mapTo": ""},
                 {"onDownload", "onUpgrade", "onImportComplete", "onRename", "onSeriesDelete",
                  "onEpisodeFileDelete", "onMovieDelete", "onMovieFileDelete"})
    print(f"  {arr.name}: Jellyfin library updates enabled")


def no_import_messages(arr):
    """Remove "Phone (ntfy)", the connection that sent a message per import (a thousand a week):
    arr-recovery sends one daily "new in the library" message to NTFY_MEDIA_TOPIC instead."""
    existing = next((n for n in arr.get("notification") if n["name"] == "Phone (ntfy)"), None)
    if existing:
        arr.delete(f"notification/{existing['id']}")
        print(f"  {arr.name}: removed the per-import ntfy messages (now one a day from arr-recovery)")


def radarr(env):
    arr = Arr("radarr", 7878, "v3", env["RADARR_API_KEY"])
    root_folders(arr, [f"{env['LIBRARY_DIR']}/movies", "/media/movies"])
    media_management(arr)
    info_logging(arr)
    naming = arr.get("config/naming")
    naming.update({
        "renameMovies": True,
        "replaceIllegalCharacters": True,
        "colonReplacementFormat": "dash",
        "standardMovieFormat": "{Movie CleanTitle} ({Release Year}) {[Quality Full]}{[MediaInfo VideoDynamicRangeType]}{-Release Group}",
        "movieFolderFormat": "{Movie CleanTitle} ({Release Year}) [tmdbid-{TmdbId}]",
    })
    arr.put(f"config/naming/{naming['id']}", naming)
    lang = language(env)
    quality_profiles(arr, lang)
    anime_auto_tag(arr)
    qbittorrent_client(arr, "movieCategory", "radarr", "http://radarr:7878", env["RADARR_API_KEY"])
    jellyfin_notification(arr, env)
    print("Radarr: configured.")


def sonarr(env):
    arr = Arr("sonarr", 8989, "v3", env["SONARR_API_KEY"])
    lib = env["LIBRARY_DIR"]
    root_folders(arr, [f"{lib}/series", f"{lib}/anime", "/media/series", "/media/anime"])
    media_management(arr)
    info_logging(arr)
    naming = arr.get("config/naming")
    episode = "{Series TitleYear} - S{season:00}E{episode:00} - {Episode CleanTitle} {[Quality Full]}{-Release Group}"
    naming.update({
        "renameEpisodes": True,
        "replaceIllegalCharacters": True,
        "colonReplacementFormat": 4,
        "standardEpisodeFormat": episode,
        "dailyEpisodeFormat": "{Series TitleYear} - {Air-Date} - {Episode CleanTitle} {[Quality Full]}{-Release Group}",
        "animeEpisodeFormat": "{Series TitleYear} - S{season:00}E{episode:00} - {absolute:000} - {Episode CleanTitle} {[Quality Full]}{-Release Group}",
        "seriesFolderFormat": "{Series TitleYear} [tvdbid-{TvdbId}]",
        "seasonFolderFormat": "Season {season:00}",
        "multiEpisodeStyle": 5,
    })
    arr.put(f"config/naming/{naming['id']}", naming)
    quality_profiles(arr, language(env))
    anime_auto_tag(arr)
    qbittorrent_client(arr, "tvCategory", "sonarr", "http://sonarr:8989", env["SONARR_API_KEY"])
    jellyfin_notification(arr, env)
    no_import_messages(arr)
    print("Sonarr: configured.")


def searches_only(arr):
    """The id of the app profile for an indexer with no list of new releases: the *arrs ask it for a
    title, never for its feed, which would come back empty and count as a failure."""
    profile = arr.ensure("appprofile", "Cached searches only", lambda: {
        "name": "Cached searches only", "enableRss": False,
        "enableAutomaticSearch": True, "enableInteractiveSearch": True, "minimumSeeders": 1})
    profile.update(enableRss=False, enableAutomaticSearch=True, enableInteractiveSearch=True)
    arr.put(f"appprofile/{profile['id']}", profile)
    return profile["id"]


def aiostreams_indexer(arr, env):
    if not env.get("AIOSTREAMS_MANIFEST_URL"):
        return
    old = next((i for i in arr.get("indexer") if i["name"] == "AIOStreams"), None)
    item = arr.from_schema("indexer", "Torznab", {
        "baseUrl": "http://torznab-torrentio:8080", "apiPath": "/aiostreams/api"},
        name="AIOStreams", enable=True, appProfileId=searches_only(arr), priority=20, tags=[])
    if old:
        item["id"] = old["id"]
    arr.post("indexer/test", item)
    if old:
        arr.put(f"indexer/{old['id']}", item)
    else:
        arr.post("indexer", item)
    print("Prowlarr: AIOStreams cached searches configured (RSS disabled).")


def add_indexers(arr, names, profile, solver_tag=None):
    """Add each indexer the person named (PROWLARR_INDEXERS) that Prowlarr doesn't have yet. One that
    is there already is left as it is, and none is ever removed."""
    have = {i["name"].casefold() for i in arr.get("indexer")}
    catalogue = {s["name"].casefold(): s for s in arr.get("indexer/schema")}
    for name in names:
        if name.casefold() in have:
            continue
        schema = catalogue.get(name.casefold())
        if schema is None:
            print(f"  prowlarr: '{name}' is not in Prowlarr's list of indexers, skipped: write it as "
                  "Prowlarr > Indexers > Add Indexer spells it")
            continue
        schema.update({"enable": True, "appProfileId": profile, "priority": 25})
        # Prowlarr tests an indexer before it saves it. A site behind a Cloudflare check fails that
        # test, and passes it through FlareSolverr, which only serves indexers with its tag.
        for tags in ([], [solver_tag]) if solver_tag is not None else ([],):
            try:
                arr.post("indexer", {**schema, "tags": tags})
                print(f"  prowlarr: indexer {schema['name']} added" + (" (through FlareSolverr)" if tags else ""))
                break
            except RuntimeError as e:
                error = e
        else:
            print(f"  prowlarr: indexer {schema['name']} failed its test, skipped ({str(error)[-160:]})")


def prowlarr(env):
    arr = Arr("prowlarr", 9696, "v1", env["PROWLARR_API_KEY"])
    tag = arr.ensure("tag", "flaresolverr", lambda: {"label": "flaresolverr"}, key="label")
    solver = "flaresolverr" in services_on()  # its extra, on unless turned off
    if solver:
        arr.ensure("indexerProxy", "FlareSolverr", lambda: arr.from_schema(
            "indexerProxy", "FlareSolverr", {"host": "http://flaresolverr:8191/", "requestTimeout": 60},
            name="FlareSolverr", tags=[tag["id"]]))
    for app, port, key in (("Radarr", 7878, "RADARR_API_KEY"), ("Sonarr", 8989, "SONARR_API_KEY")):
        arr.ensure("applications", app, lambda: arr.from_schema(
            "applications", app,
            {"prowlarrUrl": "http://prowlarr:9696", "baseUrl": f"http://{app.lower()}:{port}", "apiKey": env[key]},
            name=app, syncLevel="fullSync"))

    profile = arr.get("appprofile")[0]["id"]
    names = [n.strip() for n in env.get("PROWLARR_INDEXERS", "").split(",") if n.strip()]
    # Torrentio is not in Prowlarr's list: named like any other, it goes through our Torznab adapter
    # (services/torznab-torrentio), which adds the year and the audio language to release names that
    # lack them, so Radarr and Sonarr can parse them.
    torrentio = any(n.casefold() == "torrentio" for n in names)
    add_indexers(arr, [n for n in names if n.casefold() != "torrentio"], profile, tag["id"] if solver else None)
    existing = {i["name"]: i for i in arr.get("indexer")}
    if torrentio:
        added, searches = existing.get("Torrentio"), searches_only(arr)
        try:
            if not added:
                arr.post("indexer", arr.from_schema(
                    "indexer", "Torznab", {"baseUrl": "http://torznab-torrentio:8080", "apiPath": "/api"},
                    name="Torrentio", enable=True, appProfileId=searches, priority=20, tags=[]))
                print("  prowlarr: indexer Torrentio added")
            elif added["appProfileId"] != searches:
                arr.put(f"indexer/{added['id']}", {**added, "appProfileId": searches})
                print("  prowlarr: indexer Torrentio no longer asked for new releases (it has no list of them)")
        except RuntimeError as e:
            print(f"  prowlarr: indexer Torrentio failed its test ({str(e)[-200:]})")
    aiostreams_indexer(arr, env)
    print("Prowlarr: configured.")


# Subtitle providers that work without an account. OpenSubtitles.com has by far the best Spanish
# coverage but needs a (free) account: add it in Bazarr > Settings > Providers.
BAZARR_PROVIDERS = ["embeddedsubtitles", "yifysubtitles", "gestdown", "supersubtitles"]
# Providers of one language's subtitles only, after the others. SubX (Subdivx) needs an API key from
# subx-api.duckdns.org: with SUBX_API_KEY in .env it is turned on too.
LANGUAGE_PROVIDERS = {"es": ["subtitulamostv", "subx"]}
# Subtitles matched by title alone (no release group), as SubX's mostly are, score in the
# mid-80s and are often from another show or cut: taken at 85 and resynced, Monster's (2026-10)
# matched no speech at all. So series keep Bazarr's minimum of 90 and nothing is resynced; pick
# lower matches by hand in the episode's manual search.
BAZARR_SETTINGS = {("general", "minimum_score"): 90,
                   ("subsync", "use_subsync"): False}
# Sonarr and Radarr tag every anime series and film with this; Bazarr gives them the anime profile.
ANIME_TAG = "anime"
RADARR_JAPANESE = 8  # Radarr's id for the language


def subtitle_profile(profile_id, name, code, audio_exclude, tag=None):
    """A Bazarr language profile for subtitles in one language (its two-letter code)."""
    return {"profileId": profile_id, "name": name, "cutoff": None, "mustContain": [], "mustNotContain": [],
            "originalFormat": False, "tag": tag,
            "items": [{"id": 1, "language": code, "audio_exclude": audio_exclude, "hi": "False",
                       "forced": "False", "audio_only_include": "False"}]}


def bazarr_providers(enabled, subx_key, lang):
    """The providers Bazarr should have: the ones already on (also those added in the UI) and ours."""
    wanted = BAZARR_PROVIDERS + [p for p in LANGUAGE_PROVIDERS.get(lang.code, []) if p != "subx" or subx_key]
    return list(enabled) + [p for p in wanted if p not in enabled]


def bazarr_profiles(profiles, lang):
    """Bazarr's language profiles with ours in place, or None when they already are.

    "Español" (the household's language, by its own name) skips series whose audio is already in
    it. "Español (anime)" always fetches, so whoever watches a dubbed anime in Japanese still has
    subtitles.
    """
    profiles = [dict(p) for p in profiles]
    by_name = {p["name"]: p for p in profiles}
    next_id = max([p["profileId"] for p in profiles], default=0) + 1
    changed = False
    if lang.name not in by_name:
        profiles.append(subtitle_profile(next_id, lang.name, lang.subtitles, "True"))
        next_id += 1
        changed = True
    anime = by_name.get(f"{lang.name} (anime)")
    if anime is None:
        profiles.append(subtitle_profile(next_id, f"{lang.name} (anime)", lang.subtitles, "False", ANIME_TAG))
        changed = True
    elif anime.get("tag") != ANIME_TAG or any(i.get("audio_exclude") != "False" for i in anime["items"]):
        anime["tag"] = ANIME_TAG
        anime["items"] = [dict(i, audio_exclude="False") for i in anime["items"]]
        changed = True
    return profiles if changed else None


def bazarr(env):
    """Connect Bazarr to Sonarr/Radarr, turn on our providers and set up the subtitle profiles."""
    import urllib.parse
    import yaml  # PyYAML, not the standard library: python3-yaml from scripts/bootstrap-host.sh. Bazarr's settings are YAML

    path = Path(env["APPDATA_DIR"]) / "bazarr" / "config" / "config.yaml"
    for _ in range(40):
        if path.exists():
            break
        time.sleep(3)
    cfg = yaml.safe_load(path.read_text())
    set_env("BAZARR_API_KEY", cfg["auth"]["apikey"])  # for the Homepage widget
    subx_key = env.get("SUBX_API_KEY", "")
    lang = language(env)
    first = not (cfg["general"]["use_sonarr"] and cfg["general"]["use_radarr"])
    if (first or bazarr_providers(cfg["general"]["enabled_providers"], subx_key, lang) != cfg["general"]["enabled_providers"]
            or (subx_key and cfg.get("subx", {}).get("api_key") != subx_key)
            or any(cfg.get(section, {}).get(key) != value for (section, key), value in BAZARR_SETTINGS.items())):
        # Bazarr rewrites the file on exit, so edit it while stopped.
        subprocess.run(["docker", "stop", "bazarr"], check=True, capture_output=True)
        cfg = yaml.safe_load(path.read_text())
        cfg["general"]["enabled_providers"] = bazarr_providers(cfg["general"]["enabled_providers"], subx_key, lang)
        if subx_key:
            cfg.setdefault("subx", {})["api_key"] = subx_key
        for (section, key), value in BAZARR_SETTINGS.items():
            cfg.setdefault(section, {})[key] = value
        if first:
            # Subtitles already inside the file count, so nothing is fetched for them.
            cfg["general"].update({"use_sonarr": True, "use_radarr": True, "use_embedded_subs": True})
            cfg["sonarr"].update({"ip": "sonarr", "port": 8989, "apikey": env["SONARR_API_KEY"]})
            cfg["radarr"].update({"ip": "radarr", "port": 7878, "apikey": env["RADARR_API_KEY"]})
        path.write_text(yaml.safe_dump(cfg, sort_keys=False))
        subprocess.run(["docker", "start", "bazarr"], check=True, capture_output=True)
        print("  bazarr: providers " + ", ".join(cfg["general"]["enabled_providers"]))

    base = f"http://{container_ip('bazarr')}:6767/api"
    headers = {"X-API-KEY": cfg["auth"]["apikey"]}
    for _ in range(40):
        try:
            profiles = http("GET", f"{base}/system/languages/profiles", headers=headers)
            break
        except (RuntimeError, urllib.error.URLError, OSError):
            time.sleep(3)
    else:
        sys.exit("Bazarr did not become ready")
    profiles = bazarr_profiles(profiles, lang)
    if (profiles is None and not first and cfg["general"].get("serie_tag_enabled")
            and cfg["general"].get("movie_tag_enabled")):
        print("Bazarr: already set up.")
        return
    form = [("settings-general-serie_tag_enabled", "true"), ("settings-general-movie_tag_enabled", "true")]
    if profiles is not None:
        enabled = [lang["code2"] for lang in http("GET", f"{base}/system/languages", headers=headers)
                   if lang.get("enabled")]
        form += [("languages-enabled", code) for code in enabled or [lang.subtitles]]
        form.append(("languages-profiles", json.dumps(profiles)))
    if first:
        form += [("settings-general-serie_default_enabled", "true"),
                 ("settings-general-serie_default_profile", "1"),
                 ("settings-general-movie_default_enabled", "true"),
                 ("settings-general-movie_default_profile", "1")]
    req = urllib.request.Request(f"{base}/system/settings", data=urllib.parse.urlencode(form).encode(),
                                 method="POST", headers=dict(headers, **{
                                     "Content-Type": "application/x-www-form-urlencoded"}))
    urllib.request.urlopen(req, timeout=60).read()
    print(f"Bazarr: connected to Sonarr/Radarr, {lang.name} subtitle profiles set (anime by the "
          f"'{ANIME_TAG}' tag).")


# Decypharr's built-in queue cleanup rules (v2.5); see set_debrids.
QUEUE_CLEANUP_RULES = ["failed_download", "title_mismatch", "matched_by_id", "unable_to_parse",
                       "no_eligible_files", "episodes_missing", "file_empty", "invalid_local_path",
                       "not_grabbed"]
DEBRIDS = {"torbox": ("TorBox", "TORBOX_API_KEY"), "realdebrid": ("Real-Debrid", "REAL_DEBRID_API_KEY")}
# Some networks can't always reach Cloudflare-hosted addresses, TorBox's API among them (then no
# TorBox title plays); through WARP it answers. Only Decypharr's API calls take the
# proxy: the files themselves come from TorBox's CDN, which stays reachable and is slower through WARP.
# debrid-proxy sends TorBox's API through WARP, and directly when WARP fails (otherwise
# WARP's DNS refusing every lookup stops TorBox too). Real-Debrid isn't behind Cloudflare and keeps
# the direct way.
DEBRID_PROXIES = {"torbox": "http://debrid-proxy:1080"}
# How long Decypharr reuses a download link before asking the debrid for a new one. TorBox opens a link
# for 3 hours (its API docs for requestdl), and Decypharr's own default is 3 days. Measured: 150 of 150
# links answer after an hour. After 3.3 hours 129 of those are refused with a 400, which Decypharr
# replaces; of 75 links not opened before, 59 get a 400 and 16, all of one CDN host, a 404, which it takes
# as final and remembers until a restart (sirrobot01/decypharr#542): that file stops opening. A new
# link works for every one with a 404.
LINK_EXPIRY = {"torbox": "1h"}


# The *arrs that talk to Decypharr as if it were qBittorrent. Each logs in with its own address as
# the username and its API key as the password. Decypharr up to 2.6 added an *arr by itself on its
# first login; 2.7 rejects a login from one it doesn't list ("invalid credentials": no
# downloads once the *arrs' sessions expire), and its repair sweep finds no library.
ARRS = (("sonarr", 8989), ("radarr", 7878))


def set_arrs(cfg, env):
    """List every *arr with a key in .env in Decypharr's config, as its settings page does.
    Returns whether anything changed. Options set in the UI are kept."""
    current = {a.get("name"): a for a in cfg.get("arrs") or []}
    arrs = []
    for name, port in ARRS:
        key = env.get(f"{name.upper()}_API_KEY")
        if not key:
            continue
        arr = dict(current.get(name) or {"skip_repair": False, "selected_debrid": "", "source": ""})
        arr.update(name=name, host=f"http://{name}:{port}", token=key)
        arrs.append(arr)
    arrs += [a for a in cfg.get("arrs") or [] if a.get("name") not in dict(ARRS)]
    changed = arrs != (cfg.get("arrs") or [])
    cfg["arrs"] = arrs
    return changed


def set_debrids(cfg, env):
    """Every provider with a key in .env, TorBox first (Decypharr tries them in order) and through
    WARP (DEBRID_PROXIES) with its links renewed every hour (LINK_EXPIRY), cached only, the repair of
    files the debrid deleted, no queue cleanup, and the *arrs (set_arrs).

    Returns whether anything changed. Tuning made in the UI is kept.
    """
    current = {d["provider"]: d for d in cfg["debrids"]}
    debrids = []
    for provider, (name, var) in DEBRIDS.items():
        if not env.get(var):
            continue
        d = dict(current.get(provider) or {"provider": provider})
        d.update(name=name, api_key=env[var])
        if provider in DEBRID_PROXIES:
            d["proxy"] = DEBRID_PROXIES[provider]
        else:
            d.pop("proxy", None)
        if provider in LINK_EXPIRY:
            d["auto_expire_links_after"] = LINK_EXPIRY[provider]
        # Reject uncached results from all indexers, including stale public seeder counts. Absent
        # means false, and Decypharr drops the key whenever it saves its config.
        d.pop("download_uncached", None)
        if d.get("download_api_keys"):
            d["download_api_keys"] = [env[var]]
        debrids.append(d)
    # TorBox deletes files nobody played for 30 days. The health check notices a library file
    # that no longer opens and adds the same torrent back (TorBox, else Real-Debrid); if that
    # fails, Sonarr/Radarr search for a new release. Each entry is re-checked every 3 days. It
    # runs every 2 hours from Decypharr's start, not at a fixed time, which a server that is off at night would miss.
    # Two workers, not five: five probing at once took Decypharr past a 4 GB memory limit.
    repair = {**cfg.get("repair", {}), "enabled": True, "source": "arr", "schedule": "2h",
              "recheck_interval": "72h", "auto_repair": True, "workers": 2}
    # Decypharr's queue cleanup bulk-blocklists and re-searches downloads the *arr can't import yet
    # (a debrid file that doesn't open in time looks like "no eligible files"), and its manual
    # import is Sonarr-only. arr-recovery handles stuck downloads instead, so every rule is off.
    # Each rule is kept with an empty action: an empty list would bring the defaults back.
    rules = cfg.get("queue_cleanup", {}).get("rules") or [{"id": i} for i in QUEUE_CLEANUP_RULES]
    cleanup = {**cfg.get("queue_cleanup", {}), "rules": [
        {k: v for k, v in r.items() if k != "action"} for r in rules]}
    changed = (debrids != cfg["debrids"] or repair != cfg.get("repair")
               or cleanup != cfg.get("queue_cleanup"))
    cfg["debrids"], cfg["repair"], cfg["queue_cleanup"] = debrids, repair, cleanup
    return set_arrs(cfg, env) or changed


def mount_readers(mount, run=subprocess.run):
    """The running containers other than Decypharr with the debrid mount, which keep the dead one
    across its restart. The mount watch restarts any it finds (a fixed list goes stale: a reader
    missing from it is restarted under the Sonarr setup below, whose download client then refuses)."""
    names = [n for n in run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True,
                            check=True).stdout.split() if n != "decypharr"]
    if not names:
        return []
    return sorted(c["Name"].lstrip("/") for c in json.loads(run(
        ["docker", "inspect", *names], capture_output=True, text=True, check=True).stdout)
        if any(m.get("Destination") == mount for m in c.get("Mounts") or []))


def wait_ready(names, run=subprocess.run, sleep=time.sleep, tries=60):
    """Wait until every container is healthy, or running when it has no health check, for the
    setup that follows (Radarr's Jellyfin test gets a 503 from a Jellyfin still starting)."""
    waiting = list(names)
    for _ in range(tries):
        out = run(["docker", "inspect", "-f",
                   "{{.Name}} {{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}",
                   *waiting], capture_output=True, text=True).stdout
        states = dict(line.lstrip("/").split(" ", 1) for line in out.splitlines() if " " in line)
        waiting = [n for n in waiting if states.get(n) not in ("healthy", "running")]
        if not waiting:
            return
        sleep(5)
    raise RuntimeError(f"not ready {tries * 5} s after Decypharr's restart: {', '.join(waiting)}")


def sync_debrids(env):
    """Apply the provider list and cache-only policy to an existing Decypharr setup without resetting it."""
    path = Path(env["APPDATA_DIR"]) / "decypharr" / "config.json"
    if not set_debrids(json.loads(path.read_text()), env):
        return
    subprocess.run(["docker", "stop", "decypharr"], check=True, capture_output=True)
    # Decypharr saves its config during shutdown; read that final version before editing.
    cfg = json.loads(path.read_text())
    set_debrids(cfg, env)
    path.write_text(json.dumps(cfg, indent=2))
    # A stopped Decypharr leaves its FUSE mount dead on the host, and started on top of it, it
    # can't mount ("user has no write access to mountpoint"): clear it first.
    subprocess.run(["fusermount3", "-uz", env["DEBRID_MOUNT"]], capture_output=True)
    subprocess.run(["docker", "start", "decypharr"], check=True, capture_output=True)
    # Containers started while FUSE was mounted may retain that old mount after a restart.
    # Wait for the new mount before reconnecting the running library readers.
    for _ in range(40):
        try:
            (Path(env["DEBRID_MOUNT"]) / "version.txt").read_text()
            break
        except OSError:
            time.sleep(3)
    else:
        raise RuntimeError("Decypharr mount did not become readable after restart")
    readers = mount_readers(env["DEBRID_MOUNT"])
    if readers:
        subprocess.run(["docker", "restart", *readers], check=True, capture_output=True)
        wait_ready(readers)
    print("Decypharr: using " + ", then ".join(d["name"] for d in cfg["debrids"]) + ", cached content only.")


def decypharr(env):
    provider = next((p for p, (_, var) in DEBRIDS.items() if env.get(var)), None)
    if not provider:
        print("Decypharr: skipped until a debrid key is set (make torbox-key or make debrid-key).")
        return
    base = f"http://{container_ip('decypharr')}:8282"
    user = env.get("DECYPHARR_USER") or getpass.getuser()
    pw = env.get("DECYPHARR_PASSWORD") or "".join(
        secrets.choice(string.ascii_letters + string.digits) for _ in range(24))
    try:
        http("POST", f"{base}/api/setup/complete", {
            "auth": {"username": user, "password": pw},
            "debrid": {"provider": provider, "api_key": env[DEBRIDS[provider][1]]},
            "usenet": {"skip_usenet": True},
            "download": {"download_folder": f"{env['LIBRARY_DIR']}/downloads"},
            "mount": {"mount_type": "dfs", "mount_path": env["DEBRID_MOUNT"], "cache_dir": "/cache/dfs"},
        })
    except RuntimeError as e:
        if "403" in str(e):
            print("Decypharr: already set up, checking debrid providers.")
            sync_debrids(env)
            return
        raise
    set_env("DECYPHARR_USER", user)
    set_env("DECYPHARR_PASSWORD", pw)

    # Settings the setup call doesn't cover. Decypharr rewrites config.json, so stop it first.
    subprocess.run(["docker", "stop", "decypharr"], check=True, capture_output=True)
    path = Path(env["APPDATA_DIR"]) / "decypharr" / "config.json"
    cfg = json.loads(path.read_text())
    cfg["categories"] = ["radarr", "sonarr"]
    cfg["default_download_action"] = "symlink"
    set_debrids(cfg, env)
    dfs = cfg["mount"].setdefault("dfs", {})
    dfs.update({"disk_cache_size": "10GB", "uid": int(env["PUID"]), "gid": int(env["PGID"]),
                "allow_other": True})
    path.write_text(json.dumps(cfg, indent=2))
    subprocess.run(["docker", "start", "decypharr"], check=True, capture_output=True)
    print(f"Decypharr: set up (user {user}), " + " and ".join(d["name"] for d in cfg["debrids"])
          + f" mounting at {env['DEBRID_MOUNT']}.")


if __name__ == "__main__":
    env = load_env()
    decypharr(env)
    env = load_env()
    radarr(env)
    sonarr(env)
    prowlarr(env)
    if "bazarr" in services_on():  # the subtitles extra, on unless turned off
        bazarr(env)
