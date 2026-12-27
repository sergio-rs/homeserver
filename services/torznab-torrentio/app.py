#!/usr/bin/env python3
"""Torznab adapter for Torrentio, so Radarr/Sonarr (via Prowlarr) can use it as an indexer.

Why not Prowlarr's community Torrentio definition: Radarr searches by IMDb id only, and Torrentio's
Spanish sources name releases without a year and without a parseable language, e.g. "Piratas del Caribe En el fin del mundo [4Kremux 2160p][...]". Radarr
can't parse a film name without a year, so every Castilian release was dropped. This adapter:

  * looks up the title/year for the IMDb id (Cinemeta) and inserts the year when it's missing
  * with MEDIA_LANGUAGE=es, turns Torrentio's language flags into tags the *arrs parse: Spain ->
    [SPANISH], Mexico -> [LATINO] (a Spain flag only when the name says Spanish, DUAL
    or MULTi, or TORRENTIO_SPANISH_SOURCES names the source); the tags are for that language alone
  * reports releases Real-Debrid or TorBox already has cached with +CACHED_SEEDER_BOOST seeders, so
    they pass the *arrs' minimum-seeders check and win ties (a cached release needs no seeders at all)
  * with a debrid key, excludes uncached streams from automatic searches by default
  * hides releases Real-Debrid answered HTTP 451 for unless TorBox has them cached
  * with a TorBox key, checks the files of AIOStreams results that look like one file and reports
    a torrent holding several videos as the pack it is, since the debrid adds the whole torrent
  * names the matching file of a cached anime pack as the requested episode, since Sonarr reads
    "Bleach (Season 1 & 2)" as the whole series and rejects it for a single episode
    (also packs whose files carry no show name, "S01E06 - Episode Title", by the episode's title)
  * sizes Torrentio's packs by their episodes on season searches, since it gives one file's size
    and Sonarr rejects the pack as smaller than a season
  * tags AIOStreams results whose subtitle tracks include Spanish "[SubsES]", since Sonarr can't
    see subtitles; release names only say "Multi-Subs", which often means no Spanish
  * reaches Torrentio through TORRENTIO_PROXY (Cloudflare WARP) when set, as some networks can't
    always reach Torrentio's Cloudflare addresses; directly when the proxy is down

Standard library only. Configuration through environment variables (see CONFIG below).
"""
import html
import json
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CONFIG = {
    "port": int(os.environ.get("PORT", "8080")),
    # The household's language, MEDIA_LANGUAGE in .env (English when unset), lower case as
    # scripts/language.py reads it. Watched dubbed (MEDIA_AUDIO isn't original), Spanish (es) adds
    # Spanish streams first and the [CASTELLANO], [SpaUnverified] and [SubsES] tags
    # that scripts/arr-init.py's Spanish profile scores; es and Latin American Spanish (es-419) get
    # [SPANISH] and [LATINO], which Sonarr and Radarr read as the two languages. Any other household
    # gets release names as they are.
    "language": os.environ.get("MEDIA_LANGUAGE", "").strip().lower() or "en",
    "dubbed": os.environ.get("MEDIA_AUDIO", "").strip().lower() != "original",
    "torrentio": os.environ.get("TORRENTIO_URL", "https://torrentio.strem.fun").rstrip("/"),
    # An HTTP proxy for Torrentio only (the warp service): some networks can't always reach its
    # Cloudflare addresses, and through WARP it answers.
    "torrentio_proxy": os.environ.get("TORRENTIO_PROXY", ""),
    "cinemeta": os.environ.get("CINEMETA_URL", "https://v3-cinemeta.strem.io").rstrip("/"),
    # Torrentio's options as its own setup page writes them. Unset, set below: the sources Torrentio
    # chooses, Spanish streams listed first for es, no cam/screener copies.
    "options": os.environ.get("TORRENTIO_OPTIONS", ""),
    # The sources whose Spain flag is right even when the release name doesn't say so, comma separated.
    "spanish_sources": {name.strip().lower() for name in os.environ.get("TORRENTIO_SPANISH_SOURCES", "").split(",") if name.strip()},
    "rd_key": os.environ.get("REAL_DEBRID_API_KEY", ""),
    "tb_key": os.environ.get("TORBOX_API_KEY", ""),
    "torbox_api": os.environ.get("TORBOX_API_URL", "https://api.torbox.app/v1").rstrip("/"),
    "cached_only": os.environ.get("TORRENTIO_CACHED_ONLY", "true").lower() == "true",
    "aiostreams_manifest": os.environ.get("AIOSTREAMS_MANIFEST_URL", ""),
    "recovery_state": os.environ.get("RECOVERY_STATE_FILE", ""),
    "sonarr_url": os.environ.get("SONARR_URL", "http://sonarr:8989").rstrip("/"),
    "sonarr_key": os.environ.get("SONARR_API_KEY", ""),
    # The title in the household's language (from TMDB), for telling a release named in it from
    # another title's.
    "seerr_url": os.environ.get("SEERR_URL", "http://seerr:5055").rstrip("/"),
    "seerr_key": os.environ.get("SEERR_API_KEY", ""),
}
CONFIG["castilian"] = CONFIG["dubbed"] and CONFIG["language"] in ("es", "es-es")
CONFIG["spanish_tags"] = CONFIG["castilian"] or CONFIG["dubbed"] and CONFIG["language"] in ("es-419", "es-mx")
CONFIG["options"] = CONFIG["options"] or (
    "language=spanish|" if CONFIG["castilian"] else "") + "sort=qualitysize|qualityfilter=scr,cam"
# TMDB's name for the languages it names another way.
TMDB_LANGUAGE = {"es-es": "es", "es-419": "es-MX", "es-mx": "es-MX", "pt-pt": "pt", "pt-br": "pt-BR", "zh": "zh-CN"}

CACHED_SEEDER_BOOST = 1000
# Torrentio's cached tag per debrid, named with AIOStreams' service ids.
CACHED_TAGS = {"[RD+]": "realdebrid", "[TB+]": "torbox"}
CACHE_SECONDS = 600
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"

# Used when an app tests the indexer or polls RSS without an id: Torrentio has no "latest" feed.
SAMPLE_MOVIE = "tt0137523"
SAMPLE_SERIES = ("tt0903747", 1, 1)

# Added to releases whose read subtitle tracks include Spanish; Sonarr's anime profile scores it.
SPANISH_SUBS_TAG = "[SubsES]"
# A file's one Spanish track, titled just "Spanish" ("Español", "španělština"), in a release that
# says nothing else of it: as often Latino as Castilian (Black Mirror's 14-language PHDTeam packs
# were Latino). The profiles score it below any release that says Castilian.
UNVERIFIED_SPANISH_TAG = "[SpaUnverified]"
FLAG_ES = "\U0001F1EA\U0001F1F8"
FLAG_MX = "\U0001F1F2\U0001F1FD"
FLAG = re.compile(r"[\U0001F1E6-\U0001F1FF]{2}")
# Torrentio's flags also list subtitle languages ("MultiSubs" releases show twenty). A short list
# is the audio; a long one only counts when the name itself mentions Spanish audio.
MAX_AUDIO_FLAGS = 3
SPANISH_NAME = re.compile(r"castellano|espa[ñn]ol|spanish|\b(spa|esp|cast)\b", re.I)
# Elsewhere a Spain flag can be wrong ("The Office US S09E12 ... AMZN WEB-DL DDP5 1", FLUX's
# English-only file), so it counts only when the name backs it or the source is one of CONFIG["spanish_sources"].
SOURCE = re.compile(r"\u2699\ufe0f?\s*(\S+)")
DUAL_NAME = re.compile(r"\b(dual|multi)\b", re.I)
# Spanish sites name series "Rick Y Morty - Temporada 5 [HDTV 720p][Cap.501_512][...]", which
# Sonarr can't read.
TEMPORADA = re.compile(r"\b(?:(\d{1,2})\s*[ªº]\s*temporada|temp(?:oradas?)?\.?[ ._-]*(\d{1,2}))\b", re.I)
# "Chernobyl Temporada completa [BDremux 1080p]": a miniseries named with no season number.
WHOLE_SEASON = re.compile(r"\btemporada[ ._-]*(?:completa|[uú]nica)\b", re.I)
CAPITULO = re.compile(r"\[?\bcap\.?[ ._-]*(\d{3,4})(?:[ ._-]*[_-][ ._-]*(\d{3,4}))?\]?", re.I)
SEASON_EPISODE = re.compile(r"\bS\d{1,2}(E\d{1,4})?\b|\b\d{1,2}x\d{2,3}\b", re.I)
YEAR = re.compile(r"\b(19|20)\d{2}\b")
QUALITY_TOKEN = re.compile(
    r"\b(2160p|1080p|720p|480p|4k|uhd|blu-?ray|b[dr]-?rip|web(-?dl|rip)?|hdtv|dvdrip|hdrip|microhd|remux)\b", re.I)
SIZE = re.compile(r"\U0001F4BE\s*([\d.]+)\s*([KMGT])B")
SEEDERS = re.compile(r"\U0001F464\s*(\d+)")
INFOHASH = re.compile(r"\b([a-f0-9]{40})\b", re.I)
EPISODE_TAG = re.compile(r"\bS(\d{1,2})[ ._-]?E(\d{1,4})\b", re.I)
ABSOLUTE_NUMBER = re.compile(r"(.*?)[ ._-]+(?:E|Ep|Episode)?[ ._-]*(\d{1,4})(?![\dp])", re.I)
# "S01-S08", "(E001-E167)", "Episodes 1-167", "001 ~ 366", "Season 1": Sonarr would read these
# as the episode.
PACK_RANGE = re.compile(r"\b(?:(?:seasons?|episodes?|eps?)[ ._]*)?[SE]?\d{1,4}\s*[-~]\s*[SE]?\d{1,4}\b"
                        r"|\bseasons?[ ._]*\d{1,2}\b", re.I)
# "S01-S08", "Seasons (1-7)", "Temporadas 1 a 5", "Complete Series": Sonarr rejects packs that span
# seasons, and Spanish dubs often come only as one.
MULTI_SEASON = re.compile(
    r"\bS\d{1,2}\s*[-~]\s*S?\d{1,2}\b"
    r"|\b(?:seasons?|temporadas?)[ ._(]*\d{1,2}(?:\s*(?:[-~,]|to|al?|y|and)\s*|\s+)\d{1,2}\b\)?"
    r"|\bcomplete[ ._-]series\b|\bserie[ ._-]completa\b|\bS\d{2}(?:\s*,\s*S?\d{2})+\b", re.I)
EPISODE_SPAN = re.compile(r"\bS\d{1,2}E(\d{1,4})\s*-\s*E?(\d{1,4})\b", re.I)
SEASON_ONLY = re.compile(r"\bS\d{1,2}\b", re.I)
SEASON_FOLDER = re.compile(r"(?:season|temporada|saison|staffel|sezon)[ ._-]*(\d{1,2})\b|\b[ST](\d{1,2})\b", re.I)
# Also a bare "LAT" token, as in "South.Park.S01-S09.1080p.WEB-DL.LAT.ENG", and groups whose
# "DUAL" Spanish is Latino (ArtdEco, and A&C anime BDs).
LATINO_AUDIO = re.compile(r"\blatino\b|\blat(am)?[ ._-](spa|esp)\b|\b(spa|esp)[ ._-]lat(am)?\b"
                          r"|(?<![a-z0-9])lat(am)?(?![a-z0-9])|-artdeco\b|[\[-]a&c\b", re.I)

# What a Spanish audio track's title says it is, when it says ("Castellano", "European Spanish",
# "Spanish [Latinoamericano]", "Español (Latinoamérica)").
CASTILIAN_TRACK = re.compile(r"castellan|castilian|europe|espa[ñn]a\b|\bspain\b|\bes[-_]es\b", re.I)
LATINO_TRACK = re.compile(r"latin|\blatam\b|\b419\b|m[eé]xic|hispanoam", re.I)
# A Spanish site's release ("Black Mirror [HDTV 1080p][Cap.703]"): Castilian, whatever its tracks say.
SPANISH_SITE = re.compile(r"castellano|\[cap\.\d{3,4}", re.I)

# Also groups whose "DUAL" is a Brazilian dub without saying so (OLYMPUS).
DUBLADO = re.compile(r"\bdublad[oa]\b|-olympus\b", re.I)

_cache = {}
_cache_lock = threading.Lock()


def language_tags(title, spanish, latino):
    """The [SPANISH]/[LATINO] tags for a release that upstream flags as Spanish and/or Latino.

    Some upstreams call a Latin American dub simply "Spanish", and a Brazilian "Dublado" too.
    Explicit release-name evidence wins over that generic label. No tags unless the household
    watches in Spanish: to any other profile they would only be a wrong language in the name.
    """
    if not CONFIG["spanish_tags"]:
        return ""
    latino_only = bool(LATINO_AUDIO.search(title)) and "castellano" not in title.lower()
    # A Spanish site's "[Cap.501]" says nothing the *arrs read as a language, so its Castilian
    # release would score as original audio (Stranger Things S5 lost to a Latino pack that way).
    spanish = spanish or bool(SPANISH_SITE.search(title))
    tags = ""
    if spanish and not latino_only and not DUBLADO.search(title):
        tags += " [SPANISH]"
    if latino or latino_only:
        tags += " [LATINO]"
    return tags


def cache_store(key, now, data):
    """Store a response and drop expired ones, so every distinct search doesn't stay in memory."""
    with _cache_lock:
        for old in [k for k, (stamp, _) in _cache.items() if now - stamp >= CACHE_SECONDS]:
            del _cache[old]
        _cache[key] = (now, data)


def open_url(req, timeout, proxy=""):
    """Open through the proxy when there is one, and directly when the proxy can't get an answer
    (the warp service down, or WARP unreachable too): never worse than without it. An HTTP error is the
    site's own answer, so it isn't asked again."""
    if proxy:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        try:
            return opener.open(req, timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, OSError) as error:
            print(f"proxy {proxy} failed ({type(error).__name__}); trying directly", flush=True)
    return urllib.request.urlopen(req, timeout=timeout)


def fetch_json(url, user_agent=USER_AGENT, proxy=""):
    """GET a JSON document, cached for CACHE_SECONDS."""
    now = time.time()
    with _cache_lock:
        hit = _cache.get((url, user_agent))
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1]
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with open_url(req, 30, proxy) as resp:
        data = json.load(resp)
    cache_store((url, user_agent), now, data)
    return data


def sonarr_json(path):
    """Read current anime numbering from Sonarr; cache briefly for parallel indexer queries."""
    return app_json(CONFIG["sonarr_url"] + "/api/v3/" + path, CONFIG["sonarr_key"])


def app_json(url, api_key):
    """GET from Sonarr/Seerr with an API key, cached for a minute."""
    key = (url, "app")
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < 60:
            return hit[1]
    request = urllib.request.Request(url, headers={"X-Api-Key": api_key})
    with urllib.request.urlopen(request, timeout=15) as response:
        data = json.load(response)
    cache_store(key, now, data)
    return data


def anime_episode(params):
    """Resolve absolute queries against a unique library anime, without guessing numbering."""
    if not CONFIG["sonarr_key"]:
        return None
    query = params.get("q", "").strip()
    # Regular season/episode requests already use the providers' numbering.
    if params.get("season", "").isdigit() or not (query or params.get("ep")):
        return None
    ids = {field: params[field].removeprefix("tt") for field in ("imdbid", "tvdbid", "tmdbid")
           if params.get(field)}
    absolute = query if query.isdigit() else params.get("ep", "")
    title = ""
    if not absolute.isdigit():
        match = re.fullmatch(r"(.+?)[ ._-]+(\d{1,5})", query)
        if not match:
            return None
        title, absolute = match.groups()
    if not ids and not title:
        return None

    def clean(value):
        return re.sub(r"[^a-z0-9]", "", value.lower())

    candidates = []
    for series in sonarr_json("series"):
        if series.get("seriesType") != "anime":
            continue
        if ids:
            if any(str(series.get({"imdbid": "imdbId", "tvdbid": "tvdbId", "tmdbid": "tmdbId"}[field]) or "").removeprefix("tt") != value
                   for field, value in ids.items()):
                continue
        else:
            aliases = [series["title"]] + [a["title"] for a in series.get("alternateTitles", [])]
            aliases += [re.sub(r"\s*\(\d{4}\)\s*$", "", alias) for alias in aliases]
            if clean(title) not in {clean(alias) for alias in aliases}:
                continue
        candidates.append(series)
    if len(candidates) != 1:
        return None
    series = candidates[0]
    episodes = sonarr_json(f"episode?seriesId={series['id']}")
    matches = [episode for episode in episodes if episode.get("seasonNumber", 0) > 0
               and episode.get("absoluteEpisodeNumber") == int(absolute)]
    if len(matches) != 1 or not re.fullmatch(r"tt\d+", series.get("imdbId") or ""):
        return None
    return series, matches[0]


def anime_stream_id(params):
    target = anime_episode(params)
    return target and "{}:{}:{}".format(target[0]["imdbId"], target[1]["seasonNumber"], target[1]["episodeNumber"])


def pack_episode_title(target, pack, filename):
    """Name one file of a pack as the requested episode; None unless the file name proves it.

    Sonarr checks the real file name again on import, so a file it would read as another episode
    or another show (a recut, a sequel listed under the same id) must keep its pack name.
    """
    series, episode = target
    season, absolute = episode["seasonNumber"], episode["absoluteEpisodeNumber"]
    stem = re.sub(r"\.[a-z0-9]{2,4}$", "", filename.rsplit("/", 1)[-1], flags=re.I)
    body = re.sub(r"^\s*\[[^\]]*\]", "", stem)
    tagged = EPISODE_TAG.search(body)
    if tagged:
        if (int(tagged[1]), int(tagged[2])) != (season, episode["episodeNumber"]):
            return None
        name = body[:tagged.start()]
    else:
        numbered = ABSOLUTE_NUMBER.match(body)
        if not numbered or int(numbered[2]) != absolute:
            return None
        name = numbered[1]

    def clean(value):
        return re.sub(r"[^a-z0-9]", "", value.lower())

    # Aliases tied to another season name a different run of the show.
    aliases = [series["title"]] + [
        a["title"] for a in series.get("alternateTitles", [])
        if {a.get("seasonNumber", -1), a.get("sceneSeasonNumber", -1)} <= {-1, None, season}]
    aliases += [re.sub(r"\s*\(\d{4}\)\s*$", "", alias) for alias in aliases]
    aliases += [f"{alias} {series.get('year') or ''}" for alias in aliases]
    # Some packs name their files only "S01E06 - Episode Title": the episode's own title then
    # stands in for the show's, so a nameless file of another show isn't taken for this one.
    nameless = not clean(name) and tagged and clean(episode.get("title") or "") and \
        clean(episode["title"]) in clean(body[tagged.end():])
    if not nameless and clean(name) not in {clean(alias) for alias in aliases}:
        return None
    if nameless:
        # Without its "S01E06" (Sonarr would read the text before that as the show) and without
        # the pack's name, which is just as nameless.
        return f"{series['title']} - {absolute:03d} [{body[tagged.end():].strip(' .-_')}]"
    return f"{series['title']} - {absolute:03d} [{PACK_RANGE.sub('', pack or stem)}]"


def library_series(imdb_id):
    """Sonarr's series for an IMDb id, or None."""
    if not CONFIG["sonarr_key"] or not imdb_id:
        return None
    try:
        return next((s for s in sonarr_json("series") if s.get("imdbId") == imdb_id), None)
    except Exception:
        return None


def episode_numbering(imdb_id):
    """{(tvdb season, episode): (imdb season, episode)} where the two differ, or {}.

    Sonarr numbers episodes like TVDB; Torrentio, AIOStreams and Cinemeta like IMDb. Most shows
    agree, but some don't: Money Heist is 15/16/10 episodes on TVDB and 13/9/8/8/10 (Netflix's
    parts) on IMDb, so "S03E01" is a different episode on each. Episodes are paired by release
    date: when both sides released the same number of episodes on a date (a day apart at most),
    they are the same episodes in the same order. Dates that don't pair up keep Sonarr's numbers.
    """
    series = library_series(imdb_id)
    if not series:
        return {}
    try:
        videos = fetch_json(f"{CONFIG['cinemeta']}/meta/series/{imdb_id}.json").get("meta", {}).get("videos") or []
        episodes = sonarr_json(f"episode?seriesId={series['id']}")
    except Exception:
        return {}

    def by_date(rows):
        """{date: [(season, episode), ...]} in episode order, specials left out."""
        groups = {}
        for season, episode, date in sorted(rows):
            if season > 0 and date:
                groups.setdefault(date, []).append((season, episode))
        return groups

    tvdb = by_date([(e.get("seasonNumber", 0), e.get("episodeNumber", 0), e.get("airDate") or "")
                    for e in episodes])
    imdb = by_date([(v.get("season", 0), v.get("episode", 0), (v.get("released") or "")[:10])
                    for v in videos])
    numbering, used = {}, set()
    for date, group in tvdb.items():
        day = datetime.fromisoformat(date)
        for shift in (0, -1, 1):
            other = (day + timedelta(days=shift)).date().isoformat()
            if other not in used and len(imdb.get(other, [])) == len(group):
                used.add(other)
                numbering.update(zip(group, imdb[other]))
                break
    return {k: v for k, v in numbering.items() if k != v}


def imdb_episode(imdb_id, season, episode):
    """IMDb's numbers for Sonarr's season/episode."""
    return episode_numbering(imdb_id).get((season, episode), (season, episode))


SEASON_TAG = re.compile(r"\bS(\d{1,2})(?:E(\d{1,4}))?\b", re.I)


def renumber(title, numbering, asked, tvdb_seasons):
    """Rename a result found for IMDb's numbers into Sonarr's: 'Money Heist S04E02' is TVDB
    S02E10, and 'Money Heist S04' is S02E09-E16.

    Only numbers that can't be a TVDB episode are renamed. "S03" is Part 3 for some groups and
    Part 5 (TVDB's season 3) for others, and the sources file both under IMDb's season 3, so an
    ambiguous number is left for Sonarr to read as its own.
    """
    tvdb_asked, imdb_asked = asked
    tag = SEASON_TAG.search(title)
    if not numbering or not tag or tvdb_asked == imdb_asked:
        return title
    season, episode = int(tag[1]), tag[2] and int(tag[2])
    inverse = {v: k for k, v in numbering.items()}
    if season in tvdb_seasons:
        return title
    if episode is not None:
        if (season, episode) != imdb_asked or (season, episode) == tvdb_asked:
            return title
        new = "S{:02}E{:02}".format(*inverse[imdb_asked])
    else:
        if season != imdb_asked[0] or season == tvdb_asked[0]:
            return title
        mapped = sorted(inverse[k] for k in inverse if k[0] == season)
        if not mapped or len({s for s, _ in mapped}) != 1:
            return title
        new = f"S{mapped[0][0]:02}E{mapped[0][1]:02}-E{mapped[-1][1]:02}"
    return title[:tag.start()] + new + title[tag.end():]


def meta_name(kind, imdb_id):
    """Title for an IMDb id, or None."""
    if not imdb_id:
        return None
    try:
        return (fetch_json(f"{CONFIG['cinemeta']}/meta/{kind}/{imdb_id}.json").get("meta") or {}).get("name")
    except Exception:
        return None


def meta_year(kind, imdb_id):
    """First release year for an IMDb id, or None."""
    try:
        meta = fetch_json(f"{CONFIG['cinemeta']}/meta/{kind}/{imdb_id}.json").get("meta") or {}
    except Exception:
        return None
    match = YEAR.search(str(meta.get("year") or meta.get("releaseInfo") or ""))
    return match.group(0) if match else None


def with_year(title, year):
    """Insert ' (year)' after the name part of a film title that has none."""
    if not year or YEAR.search(title):
        return title
    # Cut before the first bracket that isn't a leading "[Group]" tag, else before the first
    # quality word, else at the end.
    lead = re.match(r"\s*[\[(][^\])]*[\])]\s*", title)
    start = lead.end() if lead else 0
    bracket = re.search(r"[\[(]", title[start:])
    quality = QUALITY_TOKEN.search(title, start)
    cut = start + bracket.start() if bracket else (quality.start() if quality else len(title))
    return f"{title[:cut].rstrip(' .-_')} ({year}) {title[cut:]}".strip()


def spanish_series_title(title, name, names, only_season=None):
    """'Rick Y Morty - Temporada 5 [HDTV 720p][Cap.501_512][AC3 5.1 Castellano]' ->
    'Rick and Morty S05E01-E12 [HDTV 720p][AC3 5.1 Castellano]', under the series' own name.

    Only when the name before "Temporada" is one of the series' names: the sources sometimes
    list another show under the same id ("Rick y Morty El Anime"). "Temporada completa" has no
    number, so it is only read as a season when the series has just the one.
    """
    season = TEMPORADA.search(title) or only_season and WHOLE_SEASON.search(title)
    if (not name or not season or SEASON_EPISODE.search(title) or MULTI_SEASON.search(title)
            or not belongs(title, names)):
        return title
    number = int(season[1] or season[2]) if season.re is TEMPORADA else only_season
    tag = f"S{number:02}"
    cap = CAPITULO.search(title)
    if cap and all(c is None or c.startswith(str(number)) and len(c) - len(str(number)) == 2
                   for c in cap.groups()):
        first, last = (int(c[len(str(number)):]) if c else None for c in cap.groups())
        tag += f"E{first:02}" + (f"-E{last:02}" if last and last != first else "")
    rest = CAPITULO.sub("", title[season.end():]).strip(" .-_")
    return f"{name} {tag} {rest}".strip()


def streams_to_items(streams, year=None, language_flags=True, target=None):
    """Convert Torrentio streams into release dicts, one per torrent."""
    items, seen = [], {}
    for s in streams:
        providers = {p for tag, p in CACHED_TAGS.items() if tag in (s.get("name") or "")}
        cached = bool(providers)
        # With a debrid account, automatic searches should return playable content rather than
        # enqueue uncached torrents whose public seeder counts may be stale.
        if (CONFIG["rd_key"] or CONFIG["tb_key"]) and CONFIG["cached_only"] and not cached:
            continue
        text = s.get("title") or ""
        match = INFOHASH.search(s.get("infoHash") or s.get("url") or "")
        if not match:
            continue
        infohash = match.group(1).lower()
        if infohash in seen:
            # Torrentio lists a torrent once per debrid; remember every one that has it cached.
            seen[infohash]["providers"] |= providers
            continue

        title = with_year(text.split("\n")[0].strip(), year)
        # A pack lists its own name first and the matching file on the next line.
        names = text.split("\n")
        one_file = len(names) > 2 and not (SIZE.search(names[1]) or SEEDERS.search(names[1]))
        if target and one_file:
            title = pack_episode_title(target, names[0].strip(), names[1].strip()) or title
        audio_flags = len(FLAG.findall(text)) <= MAX_AUDIO_FLAGS or SPANISH_NAME.search(names[0])
        flags = language_flags and audio_flags
        source = SOURCE.search(text)
        spanish_source = bool(source) and source.group(1).lower() in CONFIG["spanish_sources"]
        named_spanish = spanish_source or SPANISH_NAME.search(text) or DUAL_NAME.search(text)
        title += language_tags(title, flags and FLAG_ES in text and bool(named_spanish), flags and FLAG_MX in text)

        size = 0
        m = SIZE.search(text)
        if m:
            size = int(float(m.group(1)) * 1024 ** "KMGT".index(m.group(2)) * 1024)
        m = SEEDERS.search(text)
        seeders = int(m.group(1)) if m else 0
        if cached:
            seeders += CACHED_SEEDER_BOOST

        seen[infohash] = {"title": title, "infohash": infohash, "size": size, "seeders": seeders,
                          "providers": providers, "one_file": one_file}
        items.append(seen[infohash])
    return items


def torrentio_streams(kind, stream_id):
    options = CONFIG["options"]
    if CONFIG["rd_key"]:
        options += f"|realdebrid={CONFIG['rd_key']}"
    if CONFIG["tb_key"]:
        options += f"|torbox={CONFIG['tb_key']}"
    return fetch_json(f"{CONFIG['torrentio']}/{options}/stream/{kind}/{stream_id}.json",
                      proxy=CONFIG["torrentio_proxy"]).get("streams") or []


def aiostreams_items(streams, year=None, target=None):
    """Fail closed on missing cache metadata; subtitle languages never imply audio."""
    items, seen = [], {}
    for stream in streams:
        data = stream.get("streamData") or {}
        service = data.get("service") or {}
        torrent = data.get("torrent") or {}
        infohash = torrent.get("infoHash") or ""
        # A private torrent can't be fetched from its tracker, but TorBox serves cached ones.
        if (data.get("type") != "debrid" or service.get("id") not in CACHED_TAGS.values()
                or service.get("cached") is not True
                or torrent.get("private") and service.get("id") != "torbox"
                or not re.fullmatch(r"[a-fA-F0-9]{40}", infohash)):
            continue
        infohash = infohash.lower()
        parsed = data.get("parsedFile") or {}
        # Do not disguise a multi-episode torrent as an individual episode, except for the
        # verified file of an anime pack.
        pack = parsed.get("seasonPack") is True
        title = data.get("folderName") if pack else data.get("filename")
        episode_title = target and data.get("filename") and data.get("size") and pack_episode_title(
            target, data.get("folderName"), data["filename"])
        if episode_title:
            title, pack = episode_title, False
        # Some sources report one file of a series pack with that file's size and no pack flag.
        single = not pack and not episode_title
        # The same torrent is listed once per source. Sources that read the file's tracks win
        # over name parsing ("MULTi" says nothing) and Torrentio's flags (which count subtitles).
        languages = set(parsed.get("languages") or [])
        # AIOStreams lists a read file's tracks in parsedFile (older versions beside it).
        tracks = parsed.get("audioTracks") or data.get("audioTracks") or []
        probed = parsed.get("mediaInfoQuality") == "probe" or bool(tracks)
        # Only a read file says which subtitles it carries; names ("Multi-Subs") don't.
        subtitles = {t.get("lang") for t in parsed.get("subtitleTracks") or []} if probed else set()
        # And the titles of its Spanish tracks, which can say which Spanish.
        spanish = [t.get("title") or "" for t in tracks if t.get("lang") == "Spanish"]
        if infohash in seen:
            seen[infohash]["providers"].add(service["id"])
            if probed:
                known = seen[infohash]["probed"]
                seen[infohash]["languages"] = (seen[infohash]["languages"] if known else set()) | languages
                seen[infohash]["subtitles"] |= subtitles
                seen[infohash]["spanish"] = spanish or seen[infohash]["spanish"]
                seen[infohash]["probed"] = True
            continue
        if not title:
            continue
        seen[infohash] = {"title": with_year(title, year), "infohash": infohash,
                          "size": int(data.get("folderSize" if pack else "size") or 0),
                          "seeders": CACHED_SEEDER_BOOST + int(torrent.get("seeders") or 0),
                          "providers": {service["id"]}, "single": single, "languages": languages,
                          "subtitles": subtitles, "spanish": spanish, "probed": probed}
        items.append(seen[infohash])
    for it in items:
        languages, titles, subtitles = it.pop("languages"), it.pop("spanish"), it.pop("subtitles")
        del it["probed"]
        if not CONFIG["spanish_tags"]:
            continue
        spanish = spanish_tracks(titles, languages, it["title"])
        if spanish == "latino":
            languages = (languages - {"Spanish"}) | {"Latino"}
        it["title"] += language_tags(it["title"], "Spanish" in languages, "Latino" in languages)
        if not CONFIG["castilian"]:
            continue
        if spanish == "castilian" and "castellano" not in it["title"].lower():
            it["title"] += " [CASTELLANO]"
        elif spanish == "unverified":
            it["title"] += f" {UNVERIFIED_SPANISH_TAG}"
        # A tag no language parser or Spanish-audio rule reads ("Spanish Subs" would count as a dub).
        if subtitles & {"Spanish", "Latino"}:
            it["title"] += f" {SPANISH_SUBS_TAG}"
    return items


def spanish_tracks(titles, languages, name):
    """What a read file's Spanish tracks are: "castilian" when a title says so, "latino" when they
    all say Latino, "unverified" for a lone track titled just "Spanish" with no Latino track beside
    it (two Spanish tracks, or one next to a Latino one, are Castilian and Latino), else None."""
    if any(CASTILIAN_TRACK.search(t) for t in titles):
        return "castilian"
    if titles and all(LATINO_TRACK.search(t) for t in titles):
        return "latino"
    if (len(titles) == 1 and "Latino" not in languages and not SPANISH_SITE.search(name)
            and not LATINO_AUDIO.search(name)):  # "Dual-Lat": the name already says Latino
        return "unverified"
    return None


MIN_VIDEO_BYTES = 50 * 1024 ** 2  # Smaller videos are samples or extras.


def torbox_contents(hashes):
    """{infohash: (pack name, total size, video count)} for torrents TorBox has cached."""
    return {h: (name, size, len(videos)) for h, (name, size, videos) in torbox_files(hashes).items()}


def torbox_files(hashes):
    """{infohash: (pack name, total size, [(path, size) of each video])} for torrents TorBox has
    cached."""
    contents = {}
    hashes = sorted(hashes)
    for i in range(0, len(hashes), 50):
        query = urllib.parse.urlencode({"hash": ",".join(hashes[i:i + 50]), "format": "object",
                                        "list_files": "true"})
        req = urllib.request.Request(f"{CONFIG['torbox_api']}/api/torrents/checkcached?{query}",
                                     headers={"Authorization": f"Bearer {CONFIG['tb_key']}",
                                              "User-Agent": "torznab-torrentio"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.load(resp).get("data") or {}
        for infohash, torrent in data.items():
            files = torrent.get("files") or []
            videos = [f for f in files if (f.get("mimetype") or "").startswith("video/")
                      and (f.get("size") or 0) >= MIN_VIDEO_BYTES]
            path = (files[0].get("name") or "") if files else ""
            name = path.split("/")[0] if "/" in path else ""
            contents[infohash.lower()] = (name, torrent.get("size") or 0,
                                          [(f.get("name") or "", f.get("size") or 0) for f in videos])
    return contents


def video_season(path):
    """The season a video in a pack belongs to, from its name or its folder; None if unsure."""
    *folders, filename = path.replace("_", " ").split("/")
    tagged = EPISODE_TAG.search(filename) or re.search(r"\b(\d{1,2})x(\d{2,3})\b", filename)
    if tagged:
        return int(tagged[1])
    for folder in reversed(folders[1:] or folders):
        found = SEASON_FOLDER.search(folder)
        if found and not MULTI_SEASON.search(folder):
            return int(found[1] or found[2])
    return None


def season_of_pack(items, season, name, names):
    """Offer a pack spanning several seasons as the season searched for, named and sized after
    that season's files. Decypharr still adds the whole torrent; Sonarr imports the season.

    Needs the file list, so only for packs TorBox has cached; the rest stay as they are and
    Sonarr rejects them.
    """
    packs = {it["infohash"] for it in items if MULTI_SEASON.search(it["title"]) and belongs(it["title"], names)}
    if not packs or not CONFIG["tb_key"]:
        return items
    try:
        contents = torbox_files(packs)
    except Exception as e:
        print(f"torbox file check failed ({type(e).__name__})", flush=True)
        return items
    for it in items:
        videos = [size for path, size in contents.get(it["infohash"], ("", 0, []))[2]
                  if video_season(path) == season]
        if it["infohash"] not in packs or not videos:
            continue
        rest = split_name(it["title"])[1]
        for pattern in (MULTI_SEASON, PACK_RANGE, YEAR):
            rest = pattern.sub("", rest)
        rest = re.sub(r"\(\s*\)|\[\s*\]", "", rest)
        it["title"] = f"{name} S{season:02} {' '.join(rest.split())}".strip()
        it["size"] = sum(videos)
    return items


def pack_sizes(items, season_episodes):
    """Report Torrentio's packs at their size: a result listing a file gives that file's size, and
    Sonarr rejects 1.5 GB as too small for 22 episodes, so a Castilian pack loses to single English
    episodes. One file times the pack's episodes is close enough for Sonarr's size limits."""
    for it in items:
        span = EPISODE_SPAN.search(it["title"])
        count = int(span[2]) - int(span[1]) + 1 if span else season_episodes
        if it.get("one_file") and count > 1 and not MULTI_SEASON.search(it["title"]) and (
                span or SEASON_ONLY.search(it["title"])):
            it["size"] *= count
    return items


def reveal_packs(items, year=None):
    """Report single-looking results whose torrent holds several videos as the pack they are, and
    fill in pack sizes AIOStreams left out."""
    check = {it["infohash"] for it in items if it.get("single") or not it["size"]}
    if not check or not CONFIG["tb_key"]:
        return items
    try:
        contents = torbox_contents(check)
    except Exception as e:
        # Without the file list nothing changes; Sonarr/Radarr's size checks still apply.
        print(f"torbox file check failed ({type(e).__name__})", flush=True)
        return items
    revealed = []
    for it in items:
        name, size, videos = contents.get(it["infohash"], ("", 0, 0))
        if it.get("single") and videos > 1:
            if not name:
                continue  # Loose files with no pack name to report it under.
            it["title"], it["size"] = with_year(name, year), size
        elif not it["size"]:
            it["size"] = size
        revealed.append(it)
    return revealed


def aiostreams_search(params):
    is_tv = params.get("t") == "tvsearch" or params.get("cat", "").startswith("5")
    category = 5000 if is_tv else 2000
    manifest = CONFIG["aiostreams_manifest"]
    if not manifest:
        raise ValueError("AIOStreams is not configured")
    if int(params.get("offset") or 0) > 0:
        return [], category
    target = anime_episode(params) if is_tv else None
    anime_id = target and anime_stream_id(params)
    imdb = params.get("imdbid", "").removeprefix("tt")
    stream_id = "tt" + imdb if imdb.isdigit() else ""
    if not stream_id:
        for field, prefix in (("tvdbid", "tvdb:"), ("tmdbid", "tmdb:")):
            if params.get(field, "").isdigit():
                stream_id = prefix + params[field]
                break
    if anime_id:
        stream_id, category = anime_id, 5070
    if not stream_id:
        return [], category  # No RSS or free-text feed.
    if is_tv and not anime_id:
        if not params.get("season", "").isdigit():
            return [], category
        episode = params.get("ep") or "1"
        if not episode.isdigit():
            return [], category  # Invalid episode format.
        season, episode = int(params["season"]), int(episode)
        if stream_id.startswith("tt"):
            season, episode = imdb_episode(stream_id, season, episode)
        stream_id += f":{season}:{episode}"
    kind = "series" if is_tv else "movie"
    base = manifest.removesuffix("/manifest.json")
    data = fetch_json(f"{base}/stream/{kind}/{stream_id}.json", "AIOStreams/2.35.7")
    streams = data.get("streams") or []
    if streams and not any(s.get("streamData") for s in streams):
        raise ValueError("AIOStreams did not supply structured cache metadata")
    year = meta_year("movie", "tt" + imdb) if not is_tv and imdb else None
    return reveal_packs(aiostreams_items(streams, year, target), year), category


def search(params):
    """Return (items, category) for a Torznab query."""
    kind = params.get("t", "search")
    imdb = params.get("imdbid", "")
    if imdb and not imdb.startswith("tt"):
        imdb = "tt" + imdb
    categories = params.get("cat", "")
    is_tv = kind == "tvsearch" or (kind == "search" and categories.startswith("5"))

    if int(params.get("offset") or 0) > 0:
        return [], 5000 if is_tv else 2000
    if is_tv:
        target = anime_episode(params)
        if target:
            return streams_to_items(torrentio_streams("series", anime_stream_id(params)),
                                    language_flags=False, target=target), 5070
        if not params.get("season", "").isdigit() and (params.get("q") or params.get("ep")):
            return [], 5070
        if imdb:
            stream_id = "{}:{}:{}".format(imdb, *imdb_episode(imdb, int(params.get("season") or 1),
                                                               int(params.get("ep") or 1)))
        elif params.get("q"):
            return [], 5000  # text search (e.g. anime by absolute number): not supported here
        else:
            stream_id = "{}:{}:{}".format(*SAMPLE_SERIES)
        series = library_series(imdb)
        # Sonarr sends the anime category with every series search, so ask it what the series is.
        anime = series["seriesType"] == "anime" if series else "5070" in categories.split(",")
        return streams_to_items(torrentio_streams("series", stream_id), language_flags=not anime), 5000
    if not imdb:
        if params.get("q"):
            return [], 2000
        imdb = SAMPLE_MOVIE
    return streams_to_items(torrentio_streams("movie", imdb), meta_year("movie", imdb)), 2000


CAPS = """<?xml version="1.0" encoding="UTF-8"?>
<caps>
  <server title="Torrentio (Torznab adapter)"/>
  <limits default="100" max="100"/>
  <searching>
    <search available="yes" supportedParams="q"/>
    <tv-search available="yes" supportedParams="q,imdbid,season,ep"/>
    <movie-search available="yes" supportedParams="q,imdbid"/>
  </searching>
  <categories>
    <category id="2000" name="Movies"/>
    <category id="5000" name="TV"><subcat id="5070" name="Anime"/></category>
  </categories>
</caps>"""


def clean_title(value):
    """'Juego De Tronos - Temporada 1' -> 'juegodetronostemporada1'; 'Rick & Morty' -> 'rickandmorty'."""
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().replace("&", " and ")
    return re.sub(r"[^a-z0-9]", "", value.lower())


def title_names(kind, imdb_id):
    """The cleaned names a title goes by: English, the household's language, original and Sonarr's aliases."""
    names = []
    try:
        meta = fetch_json(f"{CONFIG['cinemeta']}/meta/{kind}/{imdb_id}.json").get("meta") or {}
    except Exception:
        meta = {}
    names.append(meta.get("name") or "")
    series = library_series(imdb_id) if kind == "series" else None
    if series:
        names += [series["title"]] + [a["title"] for a in series.get("alternateTitles", [])]
    tmdb = meta.get("moviedb_id") or (series or {}).get("tmdbId")
    if tmdb and CONFIG["seerr_key"]:
        try:
            info = app_json(f"{CONFIG['seerr_url']}/api/v1/{'tv' if kind == 'series' else 'movie'}/"
                            f"{tmdb}?language={TMDB_LANGUAGE.get(CONFIG['language'], CONFIG['language'])}", CONFIG["seerr_key"])
            names += [info.get(k) or "" for k in ("name", "originalName", "title", "originalTitle")]
        except Exception:
            pass
    names = [re.sub(r"\s*\(\d{4}\)$", "", n) for n in names]
    return {clean_title(n) for n in names if len(clean_title(n)) >= 3}


# Where the name of a release ends.
NAME_END = re.compile("|".join(r.pattern for r in (SEASON_EPISODE, TEMPORADA, WHOLE_SEASON, CAPITULO, QUALITY_TOKEN, YEAR))
                      + r"|[\[(]|\bseasons?\b|\bcomplete\b", re.I)


def split_name(title):
    """('Rick y Morty', ' (2013) Seasons (1-7) 720p'): a release's name and what follows it."""
    body = re.sub(r"^\s*(\[[^\]]*\]\s*)+", "", title)
    end = NAME_END.search(body)
    return (body[:end.start()], body[end.start():]) if end else (body, "")


def belongs(title, names):
    """True when a release is named exactly one of the title's names, so "Rick y Morty El Anime"
    isn't taken for "Rick y Morty"."""
    return clean_title(split_name(title)[0]) in names


def result_ids(params):
    """The ids searched for, to attach to every result.

    Results are looked up by id, so they belong to that title whatever their name says. Sonarr
    and Radarr match a release carrying the searched id to the title even when the name is the
    Spanish one ("Juego de tronos S01E01") and no alias exists.
    """
    imdb = params.get("imdbid", "").removeprefix("tt")
    ids = {"imdb": imdb if imdb.isdigit() else "",
           "tvdbid": params.get("tvdbid", "") if params.get("tvdbid", "").isdigit() else "",
           "tmdbid": params.get("tmdbid", "") if params.get("tmdbid", "").isdigit() else ""}
    if ids["imdb"] and not ids["tvdbid"] and is_series(params):
        series = library_series("tt" + ids["imdb"])
        ids["tvdbid"] = str(series.get("tvdbId") or "") if series else ""
    return {k: v for k, v in ids.items() if v}


def is_series(params):
    return params.get("t") == "tvsearch" or params.get("cat", "").startswith("5") or bool(params.get("season"))


def for_arrs(items, params):
    """Make results named in Spanish readable and matchable by Sonarr/Radarr.

    Spanish-site series names get Sonarr's season/episode form, and results named after the
    searched title (in English, Spanish or the original) carry its ids, which Sonarr/Radarr match
    without needing the Spanish name as an alias. Results named otherwise are left to the
    name-only match: the sources now and then list another title under an id ("El juego de la
    pirámide" for Game of Thrones).
    """
    ids = result_ids(params)
    if "imdb" not in ids:
        return items
    kind = "series" if is_series(params) else "movie"
    names = title_names(kind, "tt" + ids["imdb"])
    series = library_series("tt" + ids["imdb"]) if kind == "series" else None
    if kind == "series" and params.get("season", "").isdigit():
        asked = (int(params["season"]), int(params.get("ep") or 1))
        numbering = episode_numbering("tt" + ids["imdb"])
        seasons = {s["seasonNumber"] for s in (library_series("tt" + ids["imdb"]) or {}).get("seasons", [])}
        for it in items:
            it["title"] = renumber(it["title"], numbering, (asked, numbering.get(asked, asked)), seasons)
    if kind == "series" and (series or {}).get("seriesType") != "anime":
        name = re.sub(r"\s*\(\d{4}\)$", "", series["title"] if series else meta_name("series", "tt" + ids["imdb"]) or "")
        regular = {s["seasonNumber"] for s in (series or {}).get("seasons", []) if s["seasonNumber"] > 0}
        only_season = regular.pop() if len(regular) == 1 else None
        for it in items:
            it["title"] = spanish_series_title(it["title"], name, names, only_season)
        if params.get("season", "").isdigit():
            season = int(params["season"])
            if not params.get("ep"):
                count = next((s.get("statistics", {}).get("totalEpisodeCount", 0) for s in (series or {}).get("seasons", [])
                              if s["seasonNumber"] == season), 0)
                items = pack_sizes(items, count)
            items = season_of_pack(items, season, name, names)
    for it in items:
        if belongs(it["title"], names):
            it["ids"] = ids
    return items


def rss(items, category):
    if CONFIG["recovery_state"]:
        path = Path(CONFIG["recovery_state"])
        state = json.loads(path.read_text()) if path.exists() else {}
        failures = state.get("hashes", {})
        now = time.time()

        def blocked(it):
            entry = failures.get(it["infohash"], {})
            # Real-Debrid's HTTP 451 for a release only rules out Real-Debrid.
            rd_refused = entry.get("reason") == "realdebrid_451"
            return (entry.get("permanent") or entry.get("until", 0) > now
                    or (rd_refused and not it.get("providers", set()) - {"realdebrid"}))

        items = [it for it in items if not blocked(it)]
    now = formatdate(usegmt=True)
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed">',
           "<channel><title>Torrentio</title>"]
    for it in items:
        magnet = html.escape(f"magnet:?xt=urn:btih:{it['infohash']}&dn={urllib.parse.quote(it['title'])}")
        out.append(
            f"<item><title>{html.escape(it['title'])}</title><guid>{it['infohash']}</guid>"
            f"<link>{magnet}</link><pubDate>{now}</pubDate><size>{it['size']}</size>"
            f"<category>{category}</category>"
            f'<enclosure url="{magnet}" length="{it["size"]}" type="application/x-bittorrent"/>'
            f'<torznab:attr name="category" value="{category}"/>'
            f'<torznab:attr name="seeders" value="{it["seeders"]}"/>'
            f'<torznab:attr name="peers" value="{it["seeders"]}"/>'
            f'<torznab:attr name="infohash" value="{it["infohash"]}"/>'
            + "".join(f'<torznab:attr name="{k}" value="{v}"/>' for k, v in it.get("ids", {}).items())
            + f'<torznab:attr name="magneturl" value="{magnet}"/></item>')
    out.append("</channel></rss>")
    return "\n".join(out)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        params = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        if url.path == "/health":
            return self.reply(200, "ok", "text/plain")
        if url.path not in ("/api", "/aiostreams/api"):
            return self.reply(404, "not found", "text/plain")
        if params.get("t") == "caps":
            caps = CAPS
            if url.path == "/aiostreams/api":
                caps = caps.replace('q,imdbid', 'q,imdbid,tvdbid,tmdbid').replace(
                    'title="Torrentio (Torznab adapter)"', 'title="AIOStreams (cached Torznab adapter)"')
            return self.reply(200, caps, "application/xml")
        try:
            items, category = (aiostreams_search(params) if url.path == "/aiostreams/api"
                               else search(params))
            if url.path == "/aiostreams/api" and not any(params.get(k) for k in
                    ("q", "imdbid", "tvdbid", "tmdbid", "season", "ep")) and int(params.get("offset") or 0) == 0:
                # Prowlarr requires a nonempty bare feed for Test, like the native AIOStreams
                # endpoint. This is not a release and will not parse as a movie or episode.
                items = [{"title": "AIOStreams connectivity test (not a release)",
                          "infohash": "0" * 40, "size": 0, "seeders": 0}]
        except Exception as e:  # upstream failure: report it as a Torznab error
            # Upstream exception strings can contain credential-bearing URLs.
            body = f'<?xml version="1.0" encoding="UTF-8"?><error code="900" description="Upstream lookup failed ({type(e).__name__})"/>'
            return self.reply(502, body, "application/xml")
        self.reply(200, rss(for_arrs(items, params), category), "application/rss+xml")

    def reply(self, status, body, content_type):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        # The query string never contains the debrid key, so the default access log is safe.
        print(f"{self.address_string()} {fmt % args}", flush=True)


if __name__ == "__main__":
    print(f"torznab-torrentio listening on :{CONFIG['port']} (Real-Debrid key {'set' if CONFIG['rd_key'] else 'not set'}, "
          f"TorBox key {'set' if CONFIG['tb_key'] else 'not set'})",
          flush=True)
    ThreadingHTTPServer(("0.0.0.0", CONFIG["port"]), Handler).serve_forever()
