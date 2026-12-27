#!/usr/bin/env python3
"""Decypharr handoff proxy, bounded searches for missing monitored content, weekly searches for a
Spanish dub of files that have none, imports Radarr can't finish because it can't read the
file name, removal of finished downloads the *arrs will never import, refusal of anime grabs
that would replace a file's Spanish dub with none, a daily sweep of anime filler, a weekly read of
every file through the debrid mount, and a watch on TorBox and Real-Debrid (debrid.py)."""
import base64
import collections
import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent as agent_api  # noqa: E402
import debrid  # noqa: E402

# With TorBox in Decypharr, a release Real-Debrid answers HTTP 451 for is tried on TorBox.
TORBOX_FALLBACK = os.environ.get("TORBOX_ENABLED", "").lower() == "true"
# The movie/series profile created by scripts/arr-init.py; anime keeps its original audio.
SPANISH_PROFILE = "ES - 1080p + 4K"
# The household's language, MEDIA_LANGUAGE in .env (English when unset). The Spanish dub, Castilian and
# subtitle checks here are for Spanish only: any other language has arr-init's plain profile
# (scripts/language.py), and nothing is searched again, refused or reported for lacking Spanish.
# With MEDIA_AUDIO=original the household watches the original audio, so Spanish has the plain profile too.
SPANISH = (os.environ.get("MEDIA_LANGUAGE", "en").strip().lower() in ("es", "es-es")
           and os.environ.get("MEDIA_AUDIO", "").strip().lower() != "original")
MAIN_PROFILE = SPANISH_PROFILE if SPANISH else "1080p + 4K"


def message_hour():
    """The hour of the daily Library message, in the server's time zone (TZ): LIBRARY_MESSAGE_HOUR in
    .env, 20 when unset or not an hour."""
    value = os.environ.get("LIBRARY_MESSAGE_HOUR", "").strip()
    return int(value) if value.isdigit() and int(value) < 24 else 20


def daily_due(since, hour=None):
    """When the daily message that last went out at since is due again: the next `hour` o'clock in
    the server's time zone, UTC when TZ is unset or unknown."""
    try:
        zone = ZoneInfo(os.environ.get("TZ") or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        zone = timezone.utc
    due = datetime.fromtimestamp(since, zone).replace(hour=message_hour() if hour is None else hour,
                                                      minute=0, second=0, microsecond=0)
    if due.timestamp() <= since:
        due += timedelta(days=1)
    return due.timestamp()


def torrent_hash(data):
    """Hash the exact bencoded info bytes, without decoding/re-encoding them."""
    def end(pos):
        if pos >= len(data):
            raise ValueError("Incomplete torrent")
        token = data[pos:pos + 1]
        if token == b"i":
            return data.index(b"e", pos + 1) + 1
        if token in (b"l", b"d"):
            pos += 1
            while data[pos:pos + 1] != b"e":
                pos = end(pos)
            return pos + 1
        colon = data.index(b":", pos)
        size = int(data[pos:colon])
        if size < 0 or colon + 1 + size > len(data):
            raise ValueError("Invalid torrent string")
        return colon + 1 + size

    if data[:1] != b"d":
        raise ValueError("Invalid torrent dictionary")
    pos = 1
    while data[pos:pos + 1] != b"e":
        colon = data.index(b":", pos)
        length = int(data[pos:colon])
        key = data[colon + 1:colon + 1 + length]
        start = colon + 1 + length
        stop = end(start)
        if key == b"info":
            return hashlib.sha1(data[start:stop]).hexdigest()
        pos = stop
    raise ValueError("Torrent has no info dictionary")


def request_hashes(body, content_type, resolve=None):
    hashes = set()
    values = []
    if content_type.startswith("multipart/form-data"):
        message = BytesParser(policy=policy.default).parsebytes(
            ("Content-Type: " + content_type + "\r\nMIME-Version: 1.0\r\n\r\n").encode() + body)
        for part in message.iter_parts():
            data = part.get_payload(decode=True) or b""
            if part.get_filename():
                hashes.add(torrent_hash(data))
            elif part.get_param("name", header="content-disposition") == "urls":
                values.append(data.decode())
    else:
        values = urllib.parse.parse_qs(body.decode()).get("urls", [])
    for value in values:
        for url in value.splitlines():
            if urllib.parse.urlsplit(url).scheme in ("http", "https") and resolve:
                hashes.update(resolve(url))
                continue
            if urllib.parse.urlsplit(url).scheme != "magnet":
                continue
            for xt in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("xt", []):
                raw = xt.removeprefix("urn:btih:")
                if re.fullmatch(r"[a-fA-F0-9]{40}", raw):
                    hashes.add(raw.lower())
                elif re.fullmatch(r"[A-Z2-7a-z]{32}", raw):
                    hashes.add(base64.b32decode(raw.upper()).hex())
    return hashes


def bdecode(data, pos=0):
    """One bencoded value at pos, and the position after it."""
    token = data[pos:pos + 1]
    if token == b"i":
        stop = data.index(b"e", pos)
        return int(data[pos + 1:stop]), stop + 1
    if token in (b"l", b"d"):
        pos, items = pos + 1, []
        while data[pos:pos + 1] != b"e":
            item, pos = bdecode(data, pos)
            items.append(item)
        return (dict(zip(items[::2], items[1::2])) if token == b"d" else items), pos + 1
    colon = data.index(b":", pos)
    size = int(data[pos:colon])
    return data[colon + 1:colon + 1 + size], colon + 1 + size


def request_releases(body, content_type):
    """The category and release names of an add request: each magnet's "dn" (the indexer's
    release title) and each uploaded torrent's own name. Links to fetch carry no name."""
    category, names, urls = "", [], []
    if content_type.startswith("multipart/form-data"):
        message = BytesParser(policy=policy.default).parsebytes(
            ("Content-Type: " + content_type + "\r\nMIME-Version: 1.0\r\n\r\n").encode() + body)
        for part in message.iter_parts():
            data = part.get_payload(decode=True) or b""
            field = part.get_param("name", header="content-disposition")
            if part.get_filename():
                try:
                    name = bdecode(data)[0].get(b"info", {}).get(b"name")
                except (ValueError, IndexError, AttributeError):
                    name = None
                if isinstance(name, bytes):
                    names.append(name.decode(errors="replace"))
            elif field == "urls":
                urls.extend(data.decode().splitlines())
            elif field == "category":
                category = data.decode().strip()
    else:
        fields = urllib.parse.parse_qs(body.decode())
        urls = [url for value in fields.get("urls", []) for url in value.splitlines()]
        category = (fields.get("category") or [""])[0]
    for url in urls:
        if urllib.parse.urlsplit(url).scheme == "magnet":
            names += urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("dn", [])
    return category, names


class RefusedURL(ValueError):
    """A torrent link on a host this service doesn't fetch from."""


def resolve_torrent_url(url):
    """Identify metadata URL requests too; never log URLs carrying indexer credentials. Only from
    Prowlarr and the Torznab adapter, where Sonarr and Radarr's links point, plus the hosts in
    TORRENT_URL_HOSTS: fetching any link would let whoever reaches this port make it call any
    address."""
    parts = urllib.parse.urlsplit(url)
    allowed = {"prowlarr", urllib.parse.urlsplit(TORZNAB_URL).hostname,
               *os.environ.get("TORRENT_URL_HOSTS", "").lower().replace(",", " ").split()}
    if parts.hostname not in allowed or "@" in parts.netloc:
        raise RefusedURL(parts.hostname or "")
    try:
        with urllib.request.urlopen(url, timeout=20) as response:
            data = response.read(16 * 1024 * 1024 + 1)
        if len(data) > 16 * 1024 * 1024:
            raise ValueError("Torrent metadata too large")
        return {torrent_hash(data)}
    except urllib.error.HTTPError as error:
        location = error.headers.get("Location", "")
        error.close()
        if urllib.parse.urlsplit(location).scheme == "magnet":
            return request_hashes(urllib.parse.urlencode({"urls": location}).encode(), "")
        raise


# What the download agent can read in a grab the download client didn't take. Its playbook
# (services/arr-agent/workspace/AGENTS.md, "When a grab fails") says what to do on each, and
# tests/test_arr_agent.py keeps the two together.
# Real-Debrid's lasting refusal of a release, as Decypharr's answer to an add words it, in lower case.
REAL_DEBRID_REFUSAL = ("status: 451", "infringing_file")
# This proxy's own answers to an add it doesn't pass on.
REFUSED_BEFORE = b"Torrent rejected previously or waiting for retry cooldown"
REFUSED_DUB = b"Would replace files that have a Spanish dub"  # only a Spanish household's (downgrade_guard)


def failure_kind(status, body, fallback=TORBOX_FALLBACK):
    text = body.decode(errors="replace").lower()
    if status < 400:
        return None
    if "realdebrid" in text and any(marker in text for marker in REAL_DEBRID_REFUSAL):
        # Decypharr has already tried TorBox too; it may cache the release later.
        return "realdebrid_451" if fallback else "permanent"
    # Auth/configuration errors are service problems, never evidence against a release.
    if status in (401, 403) or re.search(r"status:\s*(401|403)\b", text):
        return "service"
    return "temporary"


class State:
    def __init__(self, path, fallback=TORBOX_FALLBACK):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {"hashes": {}, "jobs": {}}
        if fallback:
            # Releases blocked before TorBox was added get a chance there; the search adapter
            # still hides them unless TorBox has them cached.
            for entry in self.data["hashes"].values():
                if entry.get("reason") == "realdebrid_451" and entry["permanent"]:
                    entry.update(permanent=False, until=0)
        self.save()

    def save(self):
        with self.lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, sort_keys=True, indent=2) + "\n")
            tmp.chmod(0o600)
            tmp.replace(self.path)

    def denied(self, infohash, now=None):
        now = time.time() if now is None else now
        with self.lock:
            entry = self.data["hashes"].get(infohash)
            return bool(entry and (entry["permanent"] or entry["until"] > now))

    def record(self, hashes, kind, now=None):
        if kind not in ("permanent", "temporary", "realdebrid_451"):
            return
        now = time.time() if now is None else now
        with self.lock:
            for infohash in hashes:
                old = self.data["hashes"].get(infohash, {})
                if old.get("permanent"):
                    continue
                failures = old.get("failures", 0) + 1
                # No cooldown for a Real-Debrid refusal: the search adapter only offers the release
                # again when TorBox has it cached.
                self.data["hashes"][infohash] = {
                    "permanent": kind == "permanent", "failures": failures,
                    "until": 0 if kind != "temporary" else now + min(600 * 2 ** min(failures - 1, 6), 21600),
                    "reason": "handoff_failed" if kind == "temporary" else "realdebrid_451",
                    "updated": now}
            self.save()


def fixed(state, what, label, count=1, reason=None):
    """Note something put right without a person, for the day's "Fixed by itself" message."""
    if state is None:
        return
    with state.lock:
        events = state.data.setdefault("fixed", {}).setdefault("events", [])
        events.append({"what": what, "label": label, "count": count, **({"reason": reason} if reason else {})})
        del events[:-500]
        state.save()


def api(base, key, path, body=None, method=None):
    request = urllib.request.Request(base + "/api/v3/" + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Api-Key": key, "Content-Type": "application/json"}, method=method)
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def aired(value, now):
    if not value:
        return False
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() <= now


def missing_content(call, kind, now):
    if kind == "radarr":
        return [{"id": m["id"], "label": f"{m.get('title', 'Movie')} ({m.get('year', 'unknown year')})"}
                for m in call("movie")
                if m.get("monitored") and not m.get("hasFile") and m.get("isAvailable")]
    items = []
    for page in range(1, 21):
        result = call(f"wanted/missing?page={page}&pageSize=200&monitored=true&includeSeries=true")
        records = result.get("records", [])
        items.extend({"id": e["id"], "seriesId": e["seriesId"], "seasonNumber": e.get("seasonNumber"),
                      "tvdbId": e.get("series", {}).get("tvdbId"),
                      "label": (f"{e.get('series', {}).get('title', 'Series')} "
                                f"S{e.get('seasonNumber', 0):02}E{e.get('episodeNumber', 0):02}"
                                + (f" (absolute {e['absoluteEpisodeNumber']})"
                                   if e.get("absoluteEpisodeNumber") else ""))} for e in records
                     if e.get("monitored") and not e.get("hasFile")
                     and e.get("series", {}).get("monitored", True)
                     and aired(e.get("airDateUtc"), now))
        if page * 200 >= result.get("totalRecords", 0) or not records:
            break
    return items


# Radarr 6 reports a name it can't parse, matched through the grab instead, as "matched to movie by ID".
UNREADABLE = re.compile(r"unable to parse|unknown movie|matched to movie by id", re.I)
VIDEO = re.compile(r"\.(mkv|mp4|avi|m4v|ts|webm)$", re.I)
MIN_MOVIE_BYTES = 300 * 1024 ** 2  # Anything smaller is a sample or an extra.


def import_tick(state, call, now, max_attempts=2):
    """Finish Radarr imports stuck on a file name it can't read ("Interstellar 4Krip2160.pctmix.com").

    Radarr grabbed the release for one movie, so the download's single video file can only be that
    movie; it is imported with the quality and languages Radarr recorded at grab time. Anything
    less certain (several videos, no grab record, a download marked failed) stays in the queue for
    a person.
    """
    imported = 0
    records = agent_api.queue_records(call)
    with state.lock:
        attempts = state.data.setdefault("imports", {})
        for download_id in set(attempts) - {r.get("downloadId") for r in records}:
            del attempts[download_id]  # Imported or removed; nothing left to track.
        state.save()
    for record in records:
        download_id = record.get("downloadId")
        messages = " ".join(m for s in record.get("statusMessages") or []
                            for m in [s.get("title", "")] + (s.get("messages") or []))
        if (record.get("status") != "completed" or not record.get("movieId") or not download_id
                or record.get("trackedDownloadState") not in ("importPending", "importBlocked")
                or not UNREADABLE.search(messages) or attempts.get(download_id, 0) >= max_attempts):
            continue
        history = [h for h in call(f"history/movie?movieId={record['movieId']}")
                   if h.get("downloadId") == download_id]
        grab = next((h for h in history if h.get("eventType") == "grabbed"), None)
        if not grab or any(h.get("eventType") == "downloadFailed" for h in history):
            continue  # Marked failed (e.g. an unreadable debrid file): never import it anyway.
        if any(h.get("eventType") == "downloadFolderImported" for h in history):
            # Imported before and grabbed again: the imported file's name lacks the release's tags,
            # so Radarr scores it lower and takes the same release for an upgrade, every half hour.
            call(f"queue/{record['id']}?removeFromClient=false&blocklist=true&skipRedownload=true", method="DELETE")
            print(f"recovery import: radarr:{record['movieId']} already imported from this download; blocklisted", flush=True)
            fixed(state, "blocklisted", record.get("title", download_id), reason="imported before, grabbed again")
            continue
        try:
            files = [f for f in call(f"manualimport?downloadId={download_id}&filterExistingFiles=false")
                     if VIDEO.search(f.get("path", "")) and f.get("size", 0) >= MIN_MOVIE_BYTES]
        except OSError as error:  # A timeout probing the files: counted as an attempt, the scan goes on.
            files = None
            print(f"recovery import: radarr:{record['movieId']} files not listed ({scan_error(error)})", flush=True)
        if files is not None and len(files) != 1:
            continue
        with state.lock:
            attempts[download_id] = attempts.get(download_id, 0) + 1
            state.save()
        if files is None:
            continue
        call("command", {"name": "ManualImport", "importMode": "move", "files": [{
            "path": files[0]["path"], "movieId": record["movieId"], "downloadId": download_id,
            "quality": grab["quality"], "languages": grab["languages"],
            "releaseGroup": files[0].get("releaseGroup"), "indexerFlags": 0}]})
        imported += 1
        print(f"recovery import: radarr:{record['movieId']} from an unreadable file name", flush=True)
        fixed(state, "imported", record.get("title", download_id))
    return imported


# Sonarr only imports the episodes of the release it grabbed: a season pack grabbed under one
# episode's name ("South.Park.S26E01...") is refused for every other episode in it.
NOT_IN_RELEASE = re.compile(r"was not found in the grabbed release", re.I)
EPISODE_NAME = re.compile(r"\bS(\d{1,2})[ ._-]?E(\d{2,3})(?:[ ._-]?E?(\d{2,3}))?\b", re.I)
# "Dexter_4x02_...": underscores count as letters for \b, and two digits keep "5.1x264" out.
CROSS_NAME = re.compile(r"(?<![0-9a-z])(\d{1,2})x(\d{2})(?![0-9a-z])", re.I)
# Spanish sites number by "[Cap.304]": season 3, episode 4 ("Cap.1005" is 10x05), as Sonarr reads it.
CAP_NAME = re.compile(r"\bcap\.?[ _]?(\d{1,2})(\d{2})(?!\d)", re.I)
MIN_EPISODE_BYTES = 100 * 1024 ** 2


def named_episodes(path):
    """The (season, episode) pairs a file name states, as in "S07E01", "S07E01E02", "7x01" or
    "[Cap.701]"; empty if none."""
    name = path.rsplit("/", 1)[-1]
    match = EPISODE_NAME.search(name)
    if not match:
        cross = CROSS_NAME.search(name) or CAP_NAME.search(name)
        return {(int(cross[1]), int(cross[2]))} if cross else set()
    season, first = int(match[1]), int(match[2])
    last = int(match[3]) if match[3] and int(match[3]) > first else first
    return {(season, e) for e in range(first, last + 1)}


def pack_import_tick(state, call, now):
    """Import the episodes of a Sonarr pack refused only for the name it was grabbed under.

    Only files whose own name states exactly the episodes Sonarr proposes for them, and only
    episodes still without a file, so nothing in the library is replaced. One try per download;
    what is left (episodes already in the library, files named otherwise) is stuck_tick's or a
    person's.
    """
    imported = 0
    records = agent_api.queue_records(call)
    with state.lock:
        tried = state.data.setdefault("packImports", {})
        for download_id in set(tried) - {r.get("downloadId") for r in records}:
            del tried[download_id]  # Imported or removed; nothing left to track.
        state.save()
    candidates = {}
    for record in records:
        messages = " ".join(m for s in record.get("statusMessages") or []
                            for m in [s.get("title", "")] + (s.get("messages") or []))
        download_id = record.get("downloadId")
        if (download_id and record.get("status") == "completed" and download_id not in tried
                and record.get("trackedDownloadState") in STUCK_STATES and NOT_IN_RELEASE.search(messages)):
            candidates.setdefault(download_id, record)
    for download_id, record in candidates.items():
        # Marked tried before asking: Sonarr probes every file of the pack first, and for a big
        # debrid pack that outlasts the API timeout. Retried each scan, it failed every Sonarr scan.
        with state.lock:
            tried[download_id] = now
            state.save()
        try:
            proposals = call(f"manualimport?downloadId={download_id}&filterExistingFiles=false")
        except OSError as error:
            print(f"recovery import: files of {record.get('title', download_id)!r} not listed "
                  f"({scan_error(error)}); left to stuck_tick", flush=True)
            continue
        files = []
        for item in proposals:
            episodes = item.get("episodes") or []
            if (not item.get("series") or not episodes or not VIDEO.search(item.get("path", ""))
                    or item.get("size", 0) < MIN_EPISODE_BYTES or any(e.get("hasFile") for e in episodes)
                    or named_episodes(item["path"]) != {(e["seasonNumber"], e["episodeNumber"]) for e in episodes}):
                continue
            files.append({"path": item["path"], "seriesId": item["series"]["id"],
                          "episodeIds": [e["id"] for e in episodes], "quality": item["quality"],
                          "languages": item.get("languages") or [], "releaseGroup": item.get("releaseGroup") or "",
                          "downloadId": download_id, "indexerFlags": 0, "releaseType": "singleEpisode"})
        if files:
            call("command", {"name": "ManualImport", "importMode": "auto", "files": files})
            imported += len(files)
            print(f"recovery import: {len(files)} episodes of {record.get('title', download_id)!r}, "
                  "grabbed under another name", flush=True)
            fixed(state, "imported", (record.get("series") or {}).get("title") or record.get("title", download_id),
                  len(files))
    return imported


# Sonarr found nothing to import where the download should be.
NO_FILES = re.compile(r"no files found are eligible", re.I)
# Decypharr splits a pack of several seasons into a folder per season: "Show COMPLETE S01-S04 …"
# arrives as "Show COMPLETE S01 …" to "… S04 …", a whole series ("Show Complete 1080p") as
# "Show Complete S01 1080p" and so on. Sonarr looks for the pack's own folder and finds nothing.
# The debrid mount and the library are at the server's own paths in here too (DEBRID_MOUNT and
# LIBRARY_DIR, which Compose passes on), so a path Sonarr reports is the same path here.
MOUNT = os.environ.get("DEBRID_MOUNT", "/srv/debrid").rstrip("/") + "/__all__"
MANUAL = os.environ.get("LIBRARY_DIR", "/srv/library").rstrip("/") + "/downloads/manual"
SEASON_TOKEN = re.compile(r"\bS\d{1,2}(?:\s*-\s*S?\d{1,2})?\b", re.I)
TITLE_WORD = re.compile(r"[a-z0-9]+")
COMMON_WORDS = {"the", "and", "for", "with", "from", "his", "her", "its", "you", "your", "are", "was"}


def season_key(name):
    return " ".join(SEASON_TOKEN.sub(" ", name).lower().split())


def split_folders(path, listdir=os.listdir):
    """The season folders Decypharr made of the pack at path (which isn't there itself)."""
    parent, name = os.path.split(path.rstrip("/"))
    try:
        names = listdir(parent)
    except OSError:
        return []
    return sorted(os.path.join(parent, n) for n in names
                  if n != name and SEASON_TOKEN.search(n) and season_key(n) == season_key(name))


def video_files(folders, walk=os.walk):
    for folder in folders:
        for root, _, names in walk(folder):
            for name in sorted(names):
                if VIDEO.search(name) and not re.search(r"\bsample\b", name, re.I):
                    yield os.path.join(root, name)


def title_in_name(title, name):
    """Whether a file name carries an episode's title: most of the title's words are in it."""
    words = [w for w in TITLE_WORD.findall(title.lower()) if len(w) >= 3 and w not in COMMON_WORDS]
    have = set(TITLE_WORD.findall(name.lower()))
    return bool(words) and sum(w in have for w in words) / len(words) >= 0.6


def file_episodes(name, parsed, series, by_absolute):
    """The episodes a pack's file holds, from Sonarr's reading of its name, or None when the name
    doesn't settle it.

    Any series: the name states the episodes Sonarr read (S07E01). Anime also numbers by absolute
    episode, and packs mix the two: in "Dragon Ball GT - S02E18 - … -- Unexpected Power" 18 is the
    absolute number (TVDB's S02E02), although an S02E18 exists too; Sonarr takes it for S02E18. When
    the two readings differ, the episode title in the name decides; with no title there, the file
    is left alone. "Boruto - 95" (number only) counts when Sonarr's absolute reading matches it.
    """
    if (parsed.get("series") or {}).get("id") != series["id"]:
        return None  # Another show's file in the same pack ("Dragon Ball - S02E14" in a GT pack).
    episodes = parsed.get("episodes") or []
    stated = named_episodes(name)
    as_named = episodes if episodes and {(e["seasonNumber"], e["episodeNumber"]) for e in episodes} == stated else None
    if series.get("seriesType") != "anime":
        return as_named
    if not stated:
        absolute = set((parsed.get("parsedEpisodeInfo") or {}).get("absoluteEpisodeNumbers") or [])
        if (episodes and absolute and {e.get("absoluteEpisodeNumber") for e in episodes} == absolute
                and all(re.search(rf"(?<!\d)0*{n}(?!\d)", name) for n in absolute)):
            return episodes
        return None
    match = EPISODE_NAME.search(name)
    if not match:
        return as_named  # "7x01" is never an absolute number.
    first = int(match[2])
    last = int(match[3]) if match[3] and int(match[3]) > first else first
    as_absolute = [by_absolute[n] for n in range(first, last + 1) if n in by_absolute]
    readings = [r for r in (as_named, as_absolute if len(as_absolute) == last - first + 1 else None) if r]
    if len(readings) == 2 and [e["id"] for e in readings[0]] == [e["id"] for e in readings[1]]:
        return readings[0]
    titled = [r for r in readings if all(title_in_name(e.get("title", ""), name) for e in r)]
    return titled[0] if len(titled) == 1 else None


def importable_files(call, paths, series, episodes, grab, download_id, size, replaceable=None):
    """ManualImport entries for those of these files that settle a followed episode still without
    a file (file_episodes), or whose file `replaceable` gives up (castilian_over)."""
    by_absolute = {e["absoluteEpisodeNumber"]: e for e in episodes if e.get("absoluteEpisodeNumber")}
    with_file = {e["id"] for e in episodes if e.get("hasFile") and not (replaceable and replaceable(e))}
    files, taken = [], set()
    for file in paths:
        try:
            if size(file) < MIN_EPISODE_BYTES:
                continue
        except OSError:
            continue
        name = os.path.basename(file)
        parsed = call("parse?" + urllib.parse.urlencode({"title": name})) or {}
        chosen = file_episodes(name, parsed, series, by_absolute)
        # Followed episodes only: a pack often runs into a season nobody asked for.
        if not chosen or any(e["id"] in with_file or e["id"] in taken or not e.get("monitored")
                             for e in chosen):
            continue
        info = parsed.get("parsedEpisodeInfo") or {}
        taken.update(e["id"] for e in chosen)
        files.append({"path": file, "seriesId": series["id"], "episodeIds": [e["id"] for e in chosen],
                      # The grab's quality: pack file names often leave the resolution out.
                      "quality": grab.get("quality") or info.get("quality"),
                      "languages": grab.get("languages") or info.get("languages") or [],
                      "releaseGroup": info.get("releaseGroup") or "", "downloadId": download_id,
                      "indexerFlags": 0, "releaseType": "singleEpisode"})
    return files


def castilian_over(call, series, grab):
    """For a pack whose release names Castilian and not Latino, in the Spanish profile: which of its
    episodes' files it may replace, the ones with no Spanish audio (shortfall). None otherwise.

    A pack named like "Temporada 3 [Cap.301_310][Castellano]" holds all ten episodes, but Sonarr
    takes it for one and refuses the rest, some of them over English files nothing else
    replaces, as refused_spanish_tick takes single episodes only. A file with Spanish audio is
    never replaced, whatever its quality.
    """
    title = grab.get("sourceTitle", "")
    if not SPANISH or not SAYS_CASTILIAN.search(title) or LATINO_TRACK.search(title):
        return None
    profiles = {p["id"]: p["name"] for p in call("qualityprofile")}
    if profiles.get(series.get("qualityProfileId")) != SPANISH_PROFILE:
        return None
    original = (series.get("originalLanguage") or {}).get("name")
    files = {f["id"]: f for f in call(f"episodefile?seriesId={series['id']}") or []}
    return lambda episode: (episode.get("episodeFileId") in files
                            and shortfall(files[episode["episodeFileId"]], SPANISH_PROFILE, original) == "no Spanish audio")


def folder_import_tick(state, call, now, listdir=os.listdir, walk=os.walk, isdir=os.path.isdir,
                       size=os.path.getsize, wait=900, retry=3600, tries=2):
    """Import a stuck Sonarr pack from its files when Sonarr can't: a pack Decypharr split into
    season folders ("No files found are eligible"), an anime pack numbered by absolute episode
    ("Episode 1x02 was not found in the grabbed release"), or a file left behind by a pack Sonarr
    imported the rest of ("Episode file already imported": Breaking Bad's 1x07). A Castilian pack
    also goes over the files without Spanish audio (castilian_over), refused or not an upgrade.

    Same safeguards as pack_import_tick: only followed episodes still without a file, only video files of
    100 MB or more, only files whose name settles the episode (file_episodes). Each file is read by
    Sonarr's name parser, which doesn't open it (manualimport probes every file of a big debrid
    pack, past the API timeout). Waits 15 minutes after the grab, and for pack_import_tick's own
    try; two tries an hour apart, as the debrid client may still be making the season folders.
    """
    imported = 0
    records = agent_api.queue_records(call)
    per_download = collections.Counter(r.get("downloadId") for r in records)
    with state.lock:
        tried = state.data.setdefault("folderImports", {})
        for download_id in set(tried) - {r.get("downloadId") for r in records}:
            del tried[download_id]
        state.save()
        pack_tried = dict(state.data.get("packImports", {}))
    candidates = {}
    for record in records:
        download_id = record.get("downloadId")
        messages = " ".join(m for s in record.get("statusMessages") or []
                            for m in [s.get("title", "")] + (s.get("messages") or []))
        entry = tried.get(download_id, {})
        if (not download_id or download_id in candidates or record.get("status") != "completed"
                or record.get("trackedDownloadState") not in STUCK_STATES or not record.get("seriesId")
                or not record.get("outputPath") or not record.get("added") or not aired(record["added"], now - wait)
                or not (NO_FILES.search(messages) or NOT_IN_RELEASE.search(messages)
                        # One refused episode is refused_spanish_tick's; a refused pack is this one's.
                        or (NOT_AN_UPGRADE.search(messages) and per_download[download_id] > 1)
                        or (ALREADY_IMPORTED.search(messages) and not UNREADABLE_FILES.search(messages)))
                or (NOT_IN_RELEASE.search(messages) and now - pack_tried.get(download_id, now) < wait)
                or entry.get("tries", 0) >= tries or now - entry.get("at", 0) < retry):
            continue
        candidates[download_id] = record, messages
    for download_id, (record, messages) in candidates.items():
        with state.lock:
            entry = tried.setdefault(download_id, {"tries": 0})
            entry.update(tries=entry["tries"] + 1, at=now)
            state.save()
        path = record["outputPath"]
        folders = [path] if isdir(path) else split_folders(path, listdir)
        if not folders:
            continue
        try:
            series = call(f"series/{record['seriesId']}")
            episodes = call(f"episode?seriesId={record['seriesId']}")
            grabs = (call(f"history?downloadId={download_id}&eventType={GRABBED}&pageSize=10") or {}).get("records", [])
            grab = grabs[0] if grabs else {}
            replaceable = castilian_over(call, series, grab)
            if not replaceable and not (NO_FILES.search(messages) or NOT_IN_RELEASE.search(messages)
                                        or ALREADY_IMPORTED.search(messages)):
                continue  # Only refused as no upgrade, and not a Castilian copy: stuck_tick's.
            files = importable_files(call, video_files(folders, walk), series, episodes, grab,
                                     download_id, size, replaceable)
            replaced = sum(1 for f in files for e in episodes if e["id"] in f["episodeIds"] and e.get("hasFile"))
            if files:
                call("command", {"name": "ManualImport", "importMode": "auto", "files": files})
        except OSError as error:
            print(f"recovery import: {record.get('title', download_id)!r} not read ({scan_error(error)})", flush=True)
            continue
        if files:
            imported += len(files)
            print(f"recovery import: {len(files)} episodes of {record.get('title', download_id)!r} "
                  f"from {len(folders)} folder(s)" + (f", {replaced} Castilian over files without Spanish" if replaced else ""),
                  flush=True)
            fixed(state, "imported", series.get("title", record.get("title", download_id)), len(files))
    return imported


SONARR_DOWNLOADS = os.environ.get("LIBRARY_DIR", "/srv/library").rstrip("/") + "/downloads/sonarr/"
MIN_PLACED_FILES = 3
PACK_CHECK_DAYS = 30


def sonarr_places(call, name):
    """Whether Sonarr's name parser reads an episode from a file name."""
    info = (call("parse?" + urllib.parse.urlencode({"title": name})) or {}).get("parsedEpisodeInfo") or {}
    return bool(info.get("episodeNumbers") or info.get("absoluteEpisodeNumbers"))


def drop_extras(call, folder, walk=os.walk, islink=os.path.islink, unlink=os.unlink):
    """Remove the links of a pack's extras, and return their paths.

    A file whose name gives Sonarr no episode can take the episodes of the pack's release name: an
    interview in "Lost S06E01-E18 …" was imported as all 18, and the real episodes then counted as
    already imported. Only files Sonarr's name parser can't place, and only in a pack with at least
    MIN_PLACED_FILES it can: a pack of names it reads none of is left as it is. The files stay on
    the mount, and nothing is opened, as Sonarr's reading of the name doesn't need it.
    """
    placed, extras = 0, []
    for file in video_files([folder], walk):
        name = os.path.basename(file)
        if named_episodes(name) or sonarr_places(call, name):
            placed += 1
        else:
            extras.append(file)
    if placed < MIN_PLACED_FILES:
        return []
    extras = [file for file in extras if islink(file)]
    for file in extras:
        unlink(file)
    return extras


def pack_check(state, call, torrents, now, **fs):
    """Run drop_extras on each finished Sonarr download not checked yet.

    Runs before the download client's answer goes back to Sonarr, so Sonarr can't import a pack
    before it's checked. Keyed by when it was added too: a pack grabbed again gets its links back.
    A check that fails runs again at the next poll.
    """
    with state.lock:
        checked = state.data.setdefault("packChecks", {})
        for key in [k for k, at in checked.items() if now - at > PACK_CHECK_DAYS * 86400]:
            del checked[key]
        waiting = checked.copy()
    for torrent in torrents:
        key = f"{torrent.get('hash')}:{torrent.get('added_on')}"
        path = torrent.get("content_path") or ""
        if (key in waiting or torrent.get("category") != "sonarr" or torrent.get("progress") != 1
                or not path.startswith(SONARR_DOWNLOADS)):
            continue
        try:
            dropped = drop_extras(call, path, **fs)
        except OSError as error:
            print(f"recovery extras: {torrent.get('name')!r} not checked ({scan_error(error)})", flush=True)
            continue
        with state.lock:
            checked[key] = now
            state.save()
        if dropped:
            print(f"recovery extras: {len(dropped)} left out of {torrent.get('name')!r}: "
                  + ", ".join(os.path.basename(f) for f in dropped), flush=True)
            fixed(state, "extras", torrent.get("name", path), len(dropped))


def refused_spanish_tick(state, call, now, walk=os.walk, size=os.path.getsize, retry=600, tries=2):
    """Import a single episode Sonarr refuses though it's the Castilian copy the library lacks.

    Spanish sites' downloads arrive under the site's own name ("720p 4x02 [www.descargas2020.com]"):
    the grab scored as Castilian, the file scores nothing and is "not a Custom Format upgrade" on an
    English 1080p file, so stuck_tick would blocklist the one copy there is (Better Call Saul S4,
    Succession S1). A name Sonarr can't parse stays for a person instead; the grab already says
    which episode it is. Spanish comes before resolution in the rules. Only one episode, of the Spanish
    profile, whose file has no Spanish audio, from a release that names Castilian and not Latino.
    What its tracks really are shows once it's in: shortfall reads them and the search goes on.
    Two tries ten minutes apart, as a fresh debrid file may not read yet; then stuck_tick decides.
    """
    imported = 0
    if not SPANISH:
        return imported
    records = agent_api.queue_records(call)
    per_download = collections.Counter(r.get("downloadId") for r in records)
    with state.lock:
        tried = state.data.setdefault("refusedImports", {})
        for download_id in set(tried) - set(per_download):
            del tried[download_id]
        state.save()
    candidates = []
    for record in records:
        download_id = record.get("downloadId")
        messages = " ".join(m for s in record.get("statusMessages") or []
                            for m in [s.get("title", "")] + (s.get("messages") or []))
        entry = tried.get(download_id, {})
        if (download_id and per_download[download_id] == 1 and record.get("status") == "completed"
                and record.get("trackedDownloadState") in STUCK_STATES and record.get("episodeId")
                and record.get("seriesId") and record.get("outputPath")
                and (NOT_AN_UPGRADE.search(messages) or UNPARSED.search(messages))
                and not UNREADABLE_FILES.search(messages) and not ALREADY_IMPORTED.search(messages)
                and entry.get("tries", 0) < tries and now - entry.get("at", 0) >= retry):
            candidates.append(record)
    for record in candidates:
        download_id = record["downloadId"]
        with state.lock:
            entry = tried.setdefault(download_id, {"tries": 0})
            entry.update(tries=entry["tries"] + 1, at=now)
            state.save()
        try:
            grabs = (call(f"history?downloadId={download_id}&eventType={GRABBED}&pageSize=10") or {}).get("records", [])
            grab = grabs[0] if grabs else {}
            title = grab.get("sourceTitle", "")
            if not SAYS_CASTILIAN.search(title) or LATINO_TRACK.search(title):
                continue
            series = call(f"series/{record['seriesId']}")
            episode = call(f"episode/{record['episodeId']}")
            profiles = {p["id"]: p["name"] for p in call("qualityprofile")}
            if (profiles.get(series.get("qualityProfileId")) != SPANISH_PROFILE or not episode.get("monitored")
                    or not episode.get("episodeFileId")):
                continue
            original = (series.get("originalLanguage") or {}).get("name")
            if shortfall(call(f"episodefile/{episode['episodeFileId']}"), SPANISH_PROFILE, original) != "no Spanish audio":
                continue
            paths = [p for p in video_files([record["outputPath"]], walk) if size(p) >= MIN_EPISODE_BYTES]
            if len(paths) != 1:
                continue
            call("command", {"name": "ManualImport", "importMode": "auto", "files": [{
                "path": paths[0], "seriesId": record["seriesId"], "episodeIds": [record["episodeId"]],
                "quality": grab.get("quality") or record.get("quality"),
                "languages": grab.get("languages") or [{"id": 3, "name": "Spanish"}],
                "releaseGroup": "", "downloadId": download_id, "indexerFlags": 0, "releaseType": "singleEpisode"}]})
        except OSError as error:
            print(f"recovery import: {record.get('title', download_id)!r} not read ({scan_error(error)})", flush=True)
            continue
        imported += 1
        print(f"recovery import: {title!r}, Castilian over a file without Spanish", flush=True)
        fixed(state, "imported", series.get("title", title))
    return imported


def dropped_pack_tick(state, call, now, listdir=os.listdir, walk=os.walk, exists=os.path.exists,
                      size=os.path.getsize, makedirs=os.makedirs, link=os.symlink, wait=900, window=86400):
    """Import the rest of a pack Sonarr took for one episode and let go.

    TorBox can name a whole pack after one of its files: "Dexter S04E01-E12" arrived as
    "Dexter_4x02_...", Sonarr imported that episode, called the download done and dropped the
    other eleven, with nothing left in the queue to show it. So: a download of the last day that
    imported something, is gone from the queue and was grabbed for followed episodes still without
    a file. Its files are found on the mount by the imported file's name and linked into the
    download folder (from the mount itself Sonarr would copy them). Same safeguards as
    folder_import_tick, one try per download.
    """
    imports = call(f"history/since?date={iso(now - window)}&eventType={IMPORTED}") or []
    queued = {r.get("downloadId") for r in agent_api.queue_records(call)}
    with state.lock:
        tried = state.data.setdefault("droppedPacks", {})
        for download_id in [key for key, at in tried.items() if now - at > 2 * window]:
            del tried[download_id]
        state.save()
    packs = {}
    for record in imports:
        download_id = record.get("downloadId")
        if (download_id and download_id not in queued and download_id not in tried and record.get("seriesId")
                and (record.get("data") or {}).get("droppedPath") and aired(record["date"], now - wait)):
            packs.setdefault(download_id, record)
    imported = 0
    for download_id, record in packs.items():
        with state.lock:
            tried[download_id] = now
            state.save()
        try:
            grabs = (call(f"history?downloadId={download_id}&eventType={GRABBED}&pageSize=200") or {}).get("records", [])
            grabbed = {g.get("episodeId") for g in grabs}
            if len(grabbed) < 2:
                continue
            episodes = call(f"episode?seriesId={record['seriesId']}")
            if not any(e["id"] in grabbed and e.get("monitored") and not e.get("hasFile") for e in episodes):
                continue
            series = call(f"series/{record['seriesId']}")
            name = record["data"]["droppedPath"].rsplit("/", 1)[-1]
            folders = [f"{MOUNT}/{folder}" for folder in listdir(MOUNT) if title_in_name(series.get("title", ""), folder)
                       and exists(f"{MOUNT}/{folder}/{name}")]
            if len(folders) != 1:
                print(f"recovery import: {record.get('sourceTitle', download_id)!r} dropped episodes, "
                      f"{len(folders)} folders hold {name!r}", flush=True)
                continue
            files = importable_files(call, video_files(folders, walk), series, episodes, grabs[0], download_id, size)
            if not files:
                continue
            folder = f"{MANUAL}/{download_id}"
            makedirs(folder, exist_ok=True)
            for file in files:
                target = file["path"]
                file["path"] = f"{folder}/{os.path.basename(target)}"
                link(target, file["path"])
            call("command", {"name": "ManualImport", "importMode": "auto", "files": files})
        except OSError as error:
            print(f"recovery import: {record.get('sourceTitle', download_id)!r} not read ({scan_error(error)})", flush=True)
            continue
        imported += len(files)
        print(f"recovery import: {len(files)} episodes {record.get('sourceTitle', download_id)!r} dropped", flush=True)
        fixed(state, "imported", series.get("title", download_id), len(files))
    return imported


def seerr_api(path):
    request = urllib.request.Request("http://seerr:5055/api/v1/" + path,
                                     headers={"X-Api-Key": os.environ.get("SEERR_API_KEY", "")})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


# Seerr request statuses that reached Sonarr: approved, completed.
SEERR_SENT = {2, 5}


def full_request_tick(state, call, now, seerr, window=7 * 86400):
    """Follow every Sonarr season of a show whose Seerr requests cover every season Seerr knows.

    Seerr numbers seasons as TMDB does and Sonarr as TVDB: Dragon Ball GT is one season in Seerr
    and three in Sonarr, so a request for all of it followed one. Requests of the last week only,
    and once per set of requests: a season unfollowed by hand afterwards stays unfollowed.
    """
    shows = {}
    for request in seerr("request?take=100&skip=0&sort=added&filter=all").get("results", []):
        media = request.get("media") or {}
        if (request.get("type") != "tv" and media.get("mediaType") != "tv") or request.get("is4k") \
                or request.get("status") not in SEERR_SENT or not media.get("tvdbId"):
            continue
        show = shows.setdefault(media["tvdbId"], {"tmdb": media.get("tmdbId"), "seasons": set(), "ids": [], "newest": 0})
        show["seasons"] |= {s["seasonNumber"] for s in request.get("seasons") or []}
        show["ids"].append(request["id"])
        created = datetime.fromisoformat(request["createdAt"].replace("Z", "+00:00")).timestamp()
        show["newest"] = max(show["newest"], created)
    with state.lock:
        handled = state.data.setdefault("fullRequests", {})
    recent = {tvdb: show for tvdb, show in shows.items()
              if now - show["newest"] < window and handled.get(str(tvdb)) != sorted(show["ids"])}
    if not recent:
        return 0
    series = {s.get("tvdbId"): s for s in call("series") or []}
    followed = 0
    for tvdb, show in recent.items():
        if tvdb not in series:
            continue  # Not in Sonarr yet: next scan.
        known = {s["seasonNumber"] for s in seerr(f"tv/{show['tmdb']}").get("seasons") or [] if s["seasonNumber"] > 0}
        target = series[tvdb]
        if known and known <= show["seasons"]:
            seasons = [s for s in target.get("seasons") or [] if s["seasonNumber"] > 0 and not s.get("monitored")]
            if seasons:
                for season in seasons:
                    season["monitored"] = True
                call(f"series/{target['id']}", target, method="PUT")
                followed += len(seasons)
                print(f"full request: following {len(seasons)} more seasons of {target.get('title')!r}", flush=True)
                fixed(state, "followed", target.get("title", tvdb), len(seasons))
        with state.lock:
            handled[str(tvdb)] = sorted(show["ids"])
            state.save()
    return followed


def deliver_alert(payload, notify=None):
    """Return true only after the receiver accepts the notification: the webhook in
    RECOVERY_ALERT_WEBHOOK_URL (the download agent, when it runs), or without one the phone's
    To do group. Without a webhook the "no better release" report stays a log line, as the weekly
    Library check lists those titles."""
    url = os.environ.get("RECOVERY_ALERT_WEBHOOK_URL", "")
    if not url:
        if payload.get("event") != "recovery.exhausted":
            return False
        items, app = payload["items"], payload["app"]
        what = ("film" if app == "radarr" else "episode") + ("s" if len(items) > 1 else "")
        (notify or agent_api.notify)({
            "title": f"{len(items)} {what} still missing after every search",
            "message": f"{app.capitalize()} found no release it would take. An interactive search there shows"
                       " what was rejected.\n" + "\n".join(f"- {item['label']}" for item in items),
            "priority": 4, "group": "todo", "tags": ["mag"], "link": [app, "/wanted/missing"]})
        return True
    request = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            if not 200 <= response.status < 300:
                raise OSError("Notification was not accepted")
    except urllib.error.HTTPError as error:
        error.close()
        raise
    return True


STUCK_STATES = ("importPending", "importBlocked")
# The file on disk is already as good or better, so the download can never be imported.
NOT_AN_UPGRADE = re.compile(r"not an upgrade|not a custom format upgrade", re.I)
# The *arr can't read the files on the debrid mount: it sees none, or can't probe their runtime.
UNREADABLE_FILES = re.compile(r"no files found are eligible|unable to determine if file is a sample", re.I)
# The episodes came in from another download already.
ALREADY_IMPORTED = re.compile(r"already imported", re.I)
# Spanish sites' file names can be past Sonarr's parser ("StrangerThings720p2x05").
UNPARSED = re.compile(r"unable to parse file", re.I)
# Sonarr took the release on the indexer's word (its TVDB id), and its title isn't the show's:
# "[AnimeRG] One Punch Man (2019) (Season 2 Complete) (00-12)". Sonarr never imports those itself.
MATCHED_BY_ID = re.compile(r"matched to series by ID", re.I)


def read_failed(record, readable=None, walk=os.walk, sample=3):
    """Whether a download's files fail a read test through the debrid mount (which lists them,
    sizes and all, though it can't serve them). False with nothing to test, as for a pack split
    into season folders: its own folder isn't there."""
    path = record.get("outputPath") or ""
    paths = [path] if os.path.isfile(path) else []
    if not paths and os.path.isdir(path):
        for file in video_files([path], walk):
            paths.append(file)
            if len(paths) >= sample:
                break
    return bool(paths) and not any((readable or file_readable)(p) for p in paths)


def stuck(record, now, age=86400, first_seen=None):
    """A finished download that has waited (age) for an import that won't happen by itself.
    The per-season entries Decypharr splits from a pack have no grab date: first_seen, when this
    worker first saw them in the queue, stands in for it."""
    added = record.get("added")
    if record.get("status") != "completed" or record.get("trackedDownloadState") not in STUCK_STATES:
        return False
    if added:
        return aired(added, now - age)
    return first_seen is not None and now - first_seen >= age


def stuck_tick(call, now, age=3 * 3600, state=None, kind="sonarr", early=1800, readable=None, paused=False):
    """Remove downloads that have waited 3 hours and can never import, once per download.

    Not a day: Sonarr re-reads every file of every queued download on each import pass (up to
    50 MB a file over the debrid mount), so a few stuck packs slow every import to half an hour.
    Unreadable ones go after half an hour (early) when a read test of their files fails too: they
    never become readable by waiting, and the show's next search waits for them to leave.

    Unreadable files: blocklisted, so no search grabs the same pack again, but left in the debrid
    client, where episodes already imported from it keep their files. Not an upgrade, with nothing
    imported from it and every file read: gone after half an hour too, and blocklisted, or the
    weekly upgrade search grabs the same pack again (its title scores above its files). The one
    exception is a pack that also holds episodes nobody follows: asked for later, it may be just
    the release for them. Otherwise "not an upgrade" stays off the blocklist. Already imported
    from another download, or every episode it covers already in the library: only taken off the
    queue. Sonarr lists a pack once per episode and the first entry speaks for it, so a pack that
    still holds a followed episode without a file stays for "not an upgrade" and "already
    imported": its first entry may be an episode the library has ("One Piece 001-600" lost its
    S08-S16 that way). Nothing is grabbed in their place here;
    retry_tick searches for what is still missing. A release Sonarr matched to the show only by
    the indexer's id, not by its title, is never imported by Sonarr: blocklisted too, whatever it
    would bring, so the episodes it holds up are searched again. Other stuck imports, such as a
    numbering mismatch, stay for a person. A pack's split entries (no grab date, see stuck) only leave the
    queue: the pack's other seasons play from the same torrent, so it stays in the client and off
    the blocklist. While a debrid provider is down (paused), unreadable downloads stay: every
    file on it fails to read then, good releases too.
    """
    removed = 0
    seen = set()
    records = agent_api.queue_records(call, include="&includeEpisode=true&includeMovie=true")
    # Downloads whose every episode (or film) already has a file: nothing left for them to bring.
    covered, unfollowed, needed, spare = {}, {}, {}, {}
    # The queue's copy of each episode dates from the grab: episodes imported since (from the pack
    # itself, by pack_import_tick or by hand) still show no file there. Ask for them as they are now.
    current = {}
    episode_ids = sorted({r["episodeId"] for r in records if r.get("episodeId")})
    for start in range(0, len(episode_ids), 200):
        query = "&".join(f"episodeIds={i}" for i in episode_ids[start:start + 200])
        current.update((e["id"], e) for e in call(f"episode?{query}") or [])
    for r in records:
        item = current.get(r.get("episodeId")) or r.get("episode") or r.get("movie") or {}
        download = r.get("downloadId") or r["id"]
        # Radarr's queue copy of a film has no hasFile, only the file's id.
        has_file = bool(item.get("hasFile") or item.get("movieFileId"))
        covered[download] = covered.get(download, True) and has_file
        unfollowed[download] = unfollowed.get(download, True) and item.get("monitored") is False
        needed[download] = needed.get(download, False) or (item.get("monitored") is True and not has_file)
        spare[download] = spare.get(download, False) or item.get("monitored") is False
    undated = {}
    if state is not None:
        # Keyed by app: Sonarr and Radarr share the state, and one app's pass mustn't forget the other's.
        with state.lock:
            known = state.data.get("undatedQueue", {})
            undated = {str(r.get("downloadId") or r["id"]): known.get(f"{kind}:{r.get('downloadId') or r['id']}", now)
                       for r in records if not r.get("added")}
            kept = {k: v for k, v in known.items() if not k.startswith(kind + ":")}
            # Read tests of downloads that left the queue are forgotten.
            queued = {f"{kind}:{r.get('downloadId') or r['id']}" for r in records}
            tests = state.data.setdefault("readTests", {})
            for key in [k for k in tests if k.startswith(kind + ":") and k not in queued]:
                del tests[key]
            merged = {**kept, **{f"{kind}:{k}": v for k, v in undated.items()}}
            if merged != known:
                state.data["undatedQueue"] = merged
                state.save()
    for record in records:
        download = record.get("downloadId") or record["id"]
        if download in seen:
            continue  # Sonarr lists a pack once per episode; removing one record removes them all.
        messages = " ".join(m for s in record.get("statusMessages") or []
                            for m in [s.get("title", "")] + (s.get("messages") or []))
        if not record.get("added") and unfollowed.get(download) and stuck(record, now, 0, now):
            # A season nobody follows, split from a bigger pack: it never imports, and Sonarr reads
            # every file of it on each import pass (40 s a file it can't read). No day's wait.
            seen.add(download)
            call(f"queue/{record['id']}?removeFromClient=false&blocklist=false&skipRedownload=true", method="DELETE")
            removed += 1
            print(f"recovery queue: removed {record.get('title', record['id'])!r}, season not followed", flush=True)
            continue
        unreadable = UNREADABLE_FILES.search(messages)
        if unreadable and paused:
            continue
        refused = (NOT_AN_UPGRADE.search(messages) and not unreadable and not ALREADY_IMPORTED.search(messages)
                   and not needed.get(download) and record.get("added"))
        read_test = False
        if not stuck(record, now, age, undated.get(str(download))) and not (refused and stuck(record, now, early)):
            if not (unreadable and record.get("added") and stuck(record, now, early)):
                continue
            if state is not None:
                with state.lock:
                    tests = state.data.setdefault("readTests", {})
                    if f"{kind}:{download}" in tests:
                        continue  # Tested once already: it waits the 3 hours.
                    tests[f"{kind}:{download}"] = now
                    state.save()
            if not read_failed(record, readable):
                continue
            read_test = True
        if unreadable:
            query, why = "removeFromClient=false&blocklist=true", "unreadable files" + (" (read test)" if read_test else "")
        elif MATCHED_BY_ID.search(messages):
            # Blocklisted: the next search takes a release Sonarr can place by its title. The numbers
            # of such a pack can't be trusted either (a second season's 01-12 land on the first).
            query, why = "removeFromClient=false&blocklist=true", "matched only by the indexer's id"
        elif needed.get(download):
            continue  # Still brings followed episodes the library lacks: Sonarr imports those.
        elif NOT_AN_UPGRADE.search(messages):
            # Kept in the client: a pack Sonarr imported part of keeps those episodes' files there.
            blocklist = "true" if refused and not spare.get(download) else "false"
            query, why = f"removeFromClient=false&blocklist={blocklist}", "not an upgrade"
        elif ALREADY_IMPORTED.search(messages):
            query, why = "removeFromClient=false&blocklist=false", "already imported"
        elif covered.get(download):
            # A pack Sonarr matched only partly (numbering, unexpected files): its episodes came in
            # anyway, so it only leaves the queue; its files may be the ones in the library.
            query, why = "removeFromClient=false&blocklist=false", "already in the library"
        else:
            continue
        if not record.get("added"):  # Part of a pack that imported its other seasons: it reads fine.
            query = "removeFromClient=false&blocklist=false"
        seen.add(download)
        call(f"queue/{record['id']}?{query}&skipRedownload=true", method="DELETE")
        removed += 1
        print(f"recovery queue: removed {record.get('title', record['id'])!r}, {why}", flush=True)
        fixed(state, "cleared", record.get("title", record["id"]), reason=why.split(" (")[0])
    return removed


def busy_content(call, kind, now, pending_grabs=6 * 3600):
    """Episode/movie ids and series ids that are queued or being searched right now.

    Stuck downloads count too: searching past a stuck pack only grabs another pack of the same
    episodes. stuck_tick clears the ones that can never import; the rest wait for a person.
    """
    busy = set()
    busy_series = set()
    queued = {}  # downloadId -> the episodes (or films) the queue lists it for
    for record in agent_api.queue_records(call):
        queued.setdefault(record.get("downloadId"), set()).add(record.get("episodeId" if kind == "sonarr" else "movieId"))
        ident = record.get("episodeId" if kind == "sonarr" else "movieId")
        if ident:
            busy.add(ident)
        elif record.get("seriesId"):
            busy_series.add(record["seriesId"])
    # A grab not yet in the queue, imported, failed or ignored: the debrid client is still taking it in.
    # Searching again meanwhile grabs the same release again, once per episode (a 500-episode
    # batch, 225 times in three hours), so the whole show (or film) waits for it.
    since = datetime.fromtimestamp(now - pending_grabs, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    def history(event):
        records = call(f"history/since?date={since}&eventType={event}")
        return records if isinstance(records, list) else []
    done = {h.get("downloadId") for event in (IMPORTED, FAILED, IGNORED) for h in history(event)}
    field = "episodeId" if kind == "sonarr" else "movieId"
    for grab in history(GRABBED):
        download = grab.get("downloadId")
        # In the queue, but not for what was grabbed: a pack named after one of its files, which
        # the next search grabs again for its next episode (a Dragon Ball season, every 5 minutes).
        misnamed = download in queued and grab.get(field) and grab[field] not in queued[download]
        if misnamed or download not in set(queued) | done:
            if kind == "sonarr" and grab.get("seriesId"):
                busy_series.add(grab["seriesId"])
            elif grab.get("movieId"):
                busy.add(grab["movieId"])
    for command in call("command"):
        if command.get("status") not in ("queued", "started"):
            continue
        body = command.get("body") or {}
        busy.update(body.get("episodeIds" if kind == "sonarr" else "movieIds") or [])
        if body.get("seriesId"):
            busy_series.add(body["seriesId"])
    return busy, busy_series


SEARCHES = {"EpisodeSearch", "SeasonSearch", "SeriesSearch", "MoviesSearch", "MissingEpisodeSearch",
            "MissingMoviesSearch"}


def search_backlog(call, running=2):
    """Whether a search is still waiting its turn, or running searches already fill most of the
    command slots. Sonarr/Radarr run only three commands at once, and a season search through
    every indexer can take longer than a scan: adding more only piles them up, and the queue check
    that imports finished downloads waits behind them."""
    searches = [c for c in call("command") if c.get("name") in SEARCHES]
    return (any(c.get("status") == "queued" for c in searches)
            or sum(c.get("status") == "started" for c in searches) >= running)


ANIME_PROFILE = "Anime - original audio"
ANIME_TAG = "anime"
WRONG_DUB = {"Latino only", "Brazilian dub"}
# Sonarr/Radarr tag for titles whose viewers want a Spanish dub next to the original audio (anime
# that someone watches dubbed): their files are searched again until one has it.
DUB_TAG = "dub-es"
# Weekly searches cost Sonarr hundreds of releases per anime episode (one season of a long-running show took
# it to 3 GB). After SLOW_AFTER searches a title goes monthly. Seasons short of a dub only are
# looked up first, one request to our own adapter, whose [SPANISH]/[LATINO] tags come from the track
# lists; AIOStreams alone, so the monthly full search still covers the other indexers.
SLOW_AFTER = 4
SLOW_INTERVAL = 30 * 86400
SPANISH_TAGS = re.compile(r"\[(?:SPANISH|LATINO)\]")
TORZNAB_URL = os.environ.get("TORZNAB_URL", "http://torznab-torrentio:8080")
SPANISH_AUDIO = {"spa", "es", "spanish"}
JAPANESE_AUDIO = {"jpn", "ja", "japanese"}
PORTUGUESE_AUDIO = {"por", "pt", "portuguese"}


def audio_tracks(file):
    """Audio languages tagged in the file itself. Empty for untagged tracks, as in most AVIs and
    many Spanish-site releases; then only the release name says what the audio is."""
    raw = ((file.get("mediaInfo") or {}).get("audioLanguages") or "").lower()
    return {track.strip() for track in re.split(r"[/,]", raw)} - {"", "und", "unknown"}


def brazilian_dual(file, original=None):
    """A Brazilian dub sold as "DUAL": Portuguese plus one other track and no Spanish. Names like
    "S08E01.1080p.WEBRip.DUAL" don't say so; the file's tracks do. Files with more languages
    (European multi-audio remuxes) are left alone."""
    if not SPANISH or original == "Portuguese":
        return False  # City of God: Portuguese is the original audio.
    tracks = audio_tracks(file)
    return bool(tracks & PORTUGUESE_AUDIO) and not tracks & SPANISH_AUDIO and len(tracks) <= 2


def shortfall(file, profile, original=None, dub=False):
    """Why a file's audio isn't what its profile wants, or None.

    The real tracks decide when they are tagged: a release named Castilian can hold only English.
    Untagged files fall back to the languages the *arr read from the release name. Anime with
    `dub` also wants a Spanish dub, Castilian or Latino, next to the original audio.
    """
    formats = {cf.get("name") for cf in file.get("customFormats") or []}
    tracks = audio_tracks(file)
    wrong = WRONG_DUB & formats if SPANISH else set()
    if (profile == ANIME_PROFILE and wrong == {"Latino only"} and "Latino without original audio" not in formats
            and (not tracks or tracks & JAPANESE_AUDIO)):
        wrong = set()  # A Latino dub next to the original audio is what dubbed anime viewers want.
    if wrong or brazilian_dual(file, original):
        return "wrong dub"
    # Some tracks tagged and others not (English tagged, Castilian not): the untagged ones may be
    # the wanted language, so the release name decides, as for files with no tags at all.
    info = file.get("mediaInfo") or {}
    tagged = [t for t in re.split(r"[/,]", (info.get("audioLanguages") or "").lower())
              if t.strip() not in ("", "und", "unknown")]
    untagged = (info.get("audioStreamCount") or 0) > len(tagged)
    named = {lang.get("name") for lang in file.get("languages") or []}
    spanish = tracks & SPANISH_AUDIO or ((not tracks or untagged) and "Spanish" in named)
    if profile == SPANISH_PROFILE and spanish and lone_spanish(tagged, formats):
        return "Spanish may be Latino"
    if profile == SPANISH_PROFILE:
        return None if spanish else "no Spanish audio"
    if profile == ANIME_PROFILE and tracks and not tracks & JAPANESE_AUDIO and not untagged:
        return "no Japanese audio"
    if SPANISH and profile == ANIME_PROFILE and dub and not spanish:
        return "no Spanish dub"
    return None


def lone_spanish(tagged, formats):
    """A file's one Spanish track among four or more languages, in a release that doesn't say
    Castilian: international multi-language packs carry whichever Spanish dub their source had,
    and it was Latino in Black Mirror's (the track was titled just "Spanish", in Czech)."""
    return (sum(t.strip() in SPANISH_AUDIO for t in tagged) == 1 and len(tagged) >= 4
            and "Castellano (explicit)" not in formats)


DUB_FORMATS = {"Anime Castellano dub", "Anime Latino dub"}


def downgrade(call, name):
    """Why grabbing this release would replace anime files that already have the original audio
    and a Spanish dub with one that, as far as its name says, has no dub; or None.

    Hand-picked releases often say nothing of their dub ("[ΑΩ] Chainsaw Man - S01E01 [1080p]")
    and score 0, so a Japanese-only "Multi-Subs" release looks better to Sonarr. One dubbed
    episode is enough to refuse it, even when it would also fill gaps: a whole-series batch
    replaces every episode it scores above (a 366-episode batch would take the
    dub off 191 episodes because 67 others have none to lose).
    """
    parsed = call("parse?title=" + urllib.parse.quote(name))
    series, episodes = parsed.get("series"), parsed.get("episodes") or []
    if not series or not episodes:
        return None
    if not_anime_or_dubbed(call, series, parsed):
        return None
    files = {f["id"]: f for f in call(f"episodefile?seriesId={series['id']}")}
    dubbed = 0
    for episode in episodes:
        tracks = audio_tracks(files.get(episode.get("episodeFileId"), {}))
        dubbed += bool(tracks & JAPANESE_AUDIO and tracks & SPANISH_AUDIO)
    if not dubbed:
        return None
    return (f"{series.get('title', 'Series')}: {dubbed} episode(s) already have Japanese and "
            f"Spanish audio, and {name!r} names no dub")


def film_downgrade(call, name):
    """The same for a film, whose release replaces its one file."""
    parsed = call("parse?title=" + urllib.parse.quote(name))
    movie = parsed.get("movie")
    if not movie or not_anime_or_dubbed(call, movie, parsed):
        return None
    tracks = audio_tracks(movie.get("movieFile") or {})
    if not (tracks & JAPANESE_AUDIO and tracks & SPANISH_AUDIO):
        return None
    return f"{movie.get('title', 'Film')} already has Japanese and Spanish audio, and {name!r} names no dub"


def not_anime_or_dubbed(call, item, parsed):
    """Whether the guard has nothing to say: the title isn't anime or the release names a dub."""
    profiles = {p["id"]: p["name"] for p in call("qualityprofile")}
    return (profiles.get(item.get("qualityProfileId")) != ANIME_PROFILE
            or bool(DUB_FORMATS & {cf.get("name") for cf in parsed.get("customFormats") or []}))


def anime_film_tick(call):
    """Move films Radarr tagged anime to the anime profile. They arrive on the main one, the
    only one Seerr and the IMDb list use for films, and Radarr's tag rules can't change a profile."""
    profiles = {p.get("name"): p["id"] for p in call("qualityprofile")}
    tag = next((t["id"] for t in call("tag") if t.get("label") == ANIME_TAG), None)
    if tag is None or ANIME_PROFILE not in profiles or MAIN_PROFILE not in profiles:
        return []
    films = [m for m in call("movie") if tag in (m.get("tags") or [])
             and m.get("qualityProfileId") == profiles[MAIN_PROFILE]]
    if films:
        call("movie/editor", {"movieIds": [m["id"] for m in films], "qualityProfileId": profiles[ANIME_PROFILE]}, "PUT")
        print(f"anime films: moved to {ANIME_PROFILE}: {', '.join(m.get('title', '?') for m in films)}", flush=True)
    return films


def library(call, kind):
    """Files of monitored seasons and movies in the main or anime profile, with their profile."""
    profiles = {p["id"]: p["name"] for p in call("qualityprofile")
                if p.get("name") in (MAIN_PROFILE, ANIME_PROFILE)}
    dub_tags = {t["id"] for t in call("tag") if t.get("label") == DUB_TAG}
    if kind == "radarr":
        for attempt in (1, 2):
            movies = [m for m in call("movie")
                      if m.get("monitored") and m.get("qualityProfileId") in profiles and m.get("movieFile")]
            # The movie list leaves out custom formats; bulk requests have them, 200 files at a
            # time to keep the URL short.
            ids = [m["movieFile"]["id"] for m in movies if m["movieFile"].get("id")]
            try:
                full = {f["id"]: f for start in range(0, len(ids), 200)
                        for f in call("moviefile?" + "&".join(f"movieFileIds={i}" for i in ids[start:start + 200]))}
                break
            except urllib.error.HTTPError as error:
                error.close()
                # Radarr answers 500 when a file was replaced (an upgrade importing) since the
                # movie list was read; read it again once.
                if error.code != 500 or attempt == 2:
                    raise
                print("recovery scan: radarr files changed while reading them; reading again", flush=True)
        return [{"key": f"radarr:{m['id']}", "id": m["id"], "profile": profiles[m["qualityProfileId"]],
                 "label": f"{m.get('title', 'Movie')} ({m.get('year', 'unknown year')})",
                 "original": (m.get("originalLanguage") or {}).get("name"),
                 "dub": profiles[m["qualityProfileId"]] == ANIME_PROFILE or bool(dub_tags & set(m.get("tags") or [])),
                 "file": full.get(m["movieFile"].get("id"), m["movieFile"])} for m in movies]
    files = []
    for series in call("series"):
        if not series.get("monitored") or series.get("qualityProfileId") not in profiles:
            continue
        monitored = {s["seasonNumber"] for s in series.get("seasons", []) if s.get("monitored")}
        files.extend({"key": f"sonarr:{series['id']}:{f['seasonNumber']}", "id": f"{series['id']}:{f['seasonNumber']}",
                      "seriesId": series["id"], "season": f["seasonNumber"],
                      "tvdbId": series.get("tvdbId"), "imdbId": series.get("imdbId"),
                      "profile": profiles[series["qualityProfileId"]],
                      "original": (series.get("originalLanguage") or {}).get("name"),
                      "dub": bool(dub_tags & set(series.get("tags") or [])),
                      "label": f"{series.get('title', 'Series')} season {f['seasonNumber']}", "file": f}
                     for f in call(f"episodefile?seriesId={series['id']}") if f.get("seasonNumber") in monitored)
    return files


def short_of_profile(call, kind, files=None):
    """Seasons and movies with a file whose audio isn't what the profile wants, to search again.

    Spanish dubs often arrive weeks after the original, and the indexers have no feed that
    would tell Sonarr/Radarr, so the original-audio fallback stays until something searches.
    A wrong dub imported before the rules caught it is replaced the same way, anime included.
    """
    items = {}
    for entry in library(call, kind) if files is None else files:
        reason = shortfall(entry["file"], entry["profile"], entry.get("original"), entry.get("dub"))
        if not reason:
            continue
        item = items.setdefault(entry["id"], {"id": entry["id"], "label": entry["label"], "reasons": set()})
        item["reasons"].add(reason)
        if kind == "radarr":
            item["command"] = {"name": "MoviesSearch", "movieIds": [entry["id"]]}
        else:
            item["seriesId"] = entry["seriesId"]
            item["command"] = {"name": "SeasonSearch", "seriesId": entry["seriesId"], "seasonNumber": entry["season"]}
            item.setdefault("short", {"seriesId": entry["seriesId"], "season": entry["season"], "files": set()})
            item["short"]["files"].add(entry["file"].get("id"))
            item.setdefault("lookup", {"seriesId": entry["seriesId"], "season": entry["season"], "files": set(),
                                       "tvdbId": entry.get("tvdbId"), "imdbId": entry.get("imdbId")})
            item["lookup"]["files"].add(entry["file"].get("id"))
    for item in items.values():
        reasons = item.pop("reasons")
        reason = "wrong dub" if "wrong dub" in reasons else min(reasons)
        if reasons != {"no Spanish dub"}:
            item.pop("lookup", None)
        if reason != "no Spanish audio":
            item["label"] += f" ({reason})"
    return list(items.values())


def spanish_on_offer(call, item):
    """Whether the adapter lists a release tagged with a Spanish dub for one of the season's episodes
    without it. True when it can't tell: then the full search decides."""
    lookup = item["lookup"]
    try:
        episodes = call(f"episode?seriesId={lookup['seriesId']}&seasonNumber={lookup['season']}")
        episode = next((e for e in episodes if e.get("episodeFileId") in lookup["files"]), None)
        if not episode:
            return True
        query = urllib.parse.urlencode({"t": "tvsearch", "cat": "5070", "tvdbid": lookup.get("tvdbId") or "",
                                        "imdbid": lookup.get("imdbId") or "", "season": lookup["season"],
                                        "ep": episode["episodeNumber"]})
        with urllib.request.urlopen(f"{TORZNAB_URL}/aiostreams/api?{query}", timeout=60) as response:
            titles = [t.text or "" for t in ElementTree.fromstring(response.read()).iter("title")]
    except (OSError, ValueError, ElementTree.ParseError) as error:
        print(f"upgrade lookup: {item['label']} failed ({scan_error(error)}); searching", flush=True)
        return True
    return any(SPANISH_TAGS.search(title) for title in titles)


EPISODES_PER_SEARCH = 25  # Sonarr runs them one after another; a whole South Park would hold the queue.


def upgrade_tick(state, call, kind, now, budget=1, grace=86400, interval=7 * 86400, report_after=4,
                 notify=None, files=None, lookup=None, slow_after=SLOW_AFTER, slow_interval=SLOW_INTERVAL,
                 lookups=3):
    """Search again for a better release of files whose audio isn't what their profile wants:
    weekly, monthly after slow_after searches. With `lookup`, seasons short of a dub only are looked
    up weekly and searched in full when it finds something, or monthly. Reports once what still has
    none after report_after searches."""
    items = short_of_profile(call, kind, files)
    busy, busy_series = busy_content(call, kind, now)
    # A season with any episode still downloading waits; the import may be the Spanish one.
    busy_series |= {r.get("seriesId") for r in agent_api.queue_records(call)}
    prefix = kind + ":"
    if search_backlog(call):
        budget = 0
    issued = 0
    with state.lock:
        upgrades = state.data.setdefault("upgrades", {})
        keys = {prefix + str(item["id"]) for item in items}
        for key in list(upgrades):
            if key.startswith(prefix) and key not in keys:
                del upgrades[key]  # Now has Spanish audio, or no longer wanted.
        for item in items:
            upgrades.setdefault(prefix + str(item["id"]), {"due": now + grace})["label"] = item["label"]
        due = [item for item in sorted(items, key=lambda item: upgrades[prefix + str(item["id"])]["due"])
               if upgrades[prefix + str(item["id"])]["due"] <= now and item["id"] not in busy
               and item.get("seriesId") not in busy_series]
    looked = 0
    for item in due:  # Out of the lock: a lookup can take a minute.
        if issued >= budget or looked >= lookups:
            break
        job = upgrades[prefix + str(item["id"])]
        searches = job.get("searches", 0)
        full_at = job.get("fullSearchAt", job.get("lastSearchAt", 0))
        if lookup and "lookup" in item and full_at and now - full_at < slow_interval:
            looked += 1
            if searches >= slow_after or not lookup(call, item):
                with state.lock:
                    job.update(due=now + interval, lastSearchAt=now, fullSearchAt=full_at, searches=searches + 1)
                    state.save()
                print(f"upgrade lookup: {prefix}{item['id']} {item['label']}: no full search", flush=True)
                continue
        command = item["command"]
        if searches % 2 and "short" in item and "lookup" not in item:
            # Every other search goes by episode: a season search finds packs only, and a Spanish
            # site's copies are often single episodes (Better Call Saul, The Bear, Andor).
            short = item["short"]
            episodes = call(f"episode?seriesId={short['seriesId']}&seasonNumber={short['season']}")
            ids = [e["id"] for e in episodes if e.get("episodeFileId") in short["files"] and e.get("monitored")]
            if ids:
                command = {"name": "EpisodeSearch", "episodeIds": ids[:EPISODES_PER_SEARCH]}
        response = call("command", command)
        with state.lock:
            weekly = lookup and "lookup" in item or searches + 1 < slow_after
            job.update(due=now + (interval if weekly else slow_interval), lastSearchAt=now, fullSearchAt=now,
                       commandId=response["id"], searches=searches + 1)
            state.save()
        issued += 1
        print(f"upgrade search: {prefix}{item['id']} {item['label']} command={response['id']}", flush=True)
    with state.lock:
        # Give the last search a day to import before calling it unavailable.
        report = [key for key in sorted(upgrades) if key.startswith(prefix)
                  and upgrades[key].get("searches", 0) >= report_after and not upgrades[key].get("reportedAt")
                  and now >= upgrades[key]["lastSearchAt"] + grace][:20]
        state.save()
    if report:
        labels = [upgrades[key]["label"] for key in report]
        print(f"upgrade report: {kind} still without a better release: {'; '.join(labels)}", flush=True)
        payload = {"event": "spanish.unavailable", "app": kind, "items": labels,
                   "message": f"No better release found after {report_after} searches:\n"
                              + "\n".join(f"- {label}" for label in labels)
                              + f"\nSearches continue monthly. An interactive search in {kind.capitalize()}"
                                " shows whether a better release exists but is rejected."}
        try:
            accepted = notify(payload) if notify else False
        except Exception as error:
            print(f"upgrade report: {kind} failed ({type(error).__name__}); will retry later", flush=True)
            accepted = False
        # Without a webhook the log line is the report.
        if accepted or not os.environ.get("RECOVERY_ALERT_WEBHOOK_URL"):
            with state.lock:
                for key in report:
                    if key in state.data["upgrades"]:
                        state.data["upgrades"][key]["reportedAt"] = now
                state.save()
    return issued


def spanish_report(state, now):
    """Titles still waiting for the audio their profile wants, for the Homepage dashboard: the
    longest searched first."""
    with state.lock:
        jobs = list(state.data.get("upgrades", {}).values())
    items = []
    for job in sorted(jobs, key=lambda job: (-job.get("searches", 0), job["label"])):
        searches = job.get("searches", 0)
        if searches:
            status = f"{searches} search{'es' if searches > 1 else ''}, nothing better yet"
        else:
            status = "first search " + ("today" if job["due"] - now < 86400 else "in a day")
        items.append({"title": job["label"], "status": status})
    # Homepage shows nothing for an empty list.
    return {"count": len(items), "items": items or [{"title": "Everything has the right audio", "status": "✓"}]}


def unreadable(files, now, grace=86400):
    """Titles with a file the *arr never managed to analyse, a day after it was added."""
    return sorted({e["label"] for e in files if not e["file"].get("mediaInfo")
                   and e["file"].get("dateAdded") and aired(e["file"]["dateAdded"], now - grace)})


def file_readable(path, size=64 << 10):
    """Whether the middle of a file can be read through the debrid mount: a stale debrid link gives
    an I/O error there (or zeros) although the file lists with its size."""
    try:
        with open(path, "rb") as f:
            f.seek(os.path.getsize(path) // 2)
            return bool(f.read(size).strip(b"\0"))
    except OSError:
        return False


def read_check(files, readable=file_readable):
    """Titles with a file that can't be read, one file at a time so the mount isn't overloaded.
    Episodes are named on their own ("Monster S01E20"): one stale link breaks one episode."""
    broken = set()
    for entry in files:
        path = entry["file"].get("path")
        if not path or readable(path):
            continue
        episode = re.search(r"S\d+E\d+", Path(path).name)
        title = re.sub(r" season \d+$", "", entry["label"]) if "seriesId" in entry else entry["label"]
        broken.add(f"{title} {episode.group(0)}" if episode and "seriesId" in entry else title)
    return sorted(broken)


def mount_id(path=None):
    """Which mount the debrid folder is now, None when it's dead. Decypharr mounts a new one every
    time it starts: another device, or the same number with another start time."""
    try:
        now = os.stat(path or os.environ.get("DEBRID_MOUNT", "/srv/debrid"))
    except OSError:
        return None
    return now.st_dev, now.st_mtime_ns


READ_CHECK = threading.Lock()


def read_check_tick(state, files, now, interval=7 * 86400, readable=file_readable, paused=False,
                    outage=lambda start: False, retry=6 * 3600, mount=mount_id, tries=3):
    """Weekly, read every file (in a thread of its own: it takes a while); the result waits in
    the state for the next digest. Decypharr's own repair check misses stale links. Held while a
    debrid provider is down (paused).

    A run is thrown away and tried again in 6 hours (retry) when its files failed for another
    reason than their links: a provider's outage overlapped it (outage(start)), the mount changed
    under it, or most files failed. A run cut short by a restart of this service, which is how a
    new mount reaches it, is tried again too. Only so many starts for one week's check (tries, an
    outage's apart): the last one is told whatever it finds, and isn't repeated if it's cut short,
    so a file that brings Decypharr down when read doesn't do so for ever."""
    with state.lock:
        check = state.data.setdefault("readCheck", {})
        if paused or now < check.get("due", 0) or not READ_CHECK.acquire(blocking=False):
            return False
        starts = check.get("starts", 0) + 1
        last = starts >= tries
        check.update(starts=0 if last else starts, due=now + (interval if last else retry))
        state.save()

    def run():
        try:
            results = []

            def read(path):
                results.append(readable(path))
                return results[-1]
            before = mount()
            broken = read_check(files, read)
            after = mount()
            with state.lock:
                check = state.data["readCheck"]
                reason = None
                if outage(now):
                    reason = "a debrid provider was down"
                    check["starts"] = starts - 1
                elif not last and after != before:
                    reason = "the mount changed"
                elif not last and results.count(False) * 2 > len(results):
                    reason = "most files failed"
                if reason:
                    check["due"] = time.time() + retry
                else:
                    check.update(broken=broken, reported=False, starts=0, due=now + interval)
                state.save()
            print(f"read check: {len(files)} files, {len(broken)} unreadable"
                  + (f", discarded: {reason}" if reason else ""), flush=True)
        finally:
            READ_CHECK.release()
    threading.Thread(target=run, daemon=True).start()
    return True


def bazarr_api(path):
    request = urllib.request.Request("http://bazarr:6767/api/" + path,
                                     headers={"X-API-KEY": os.environ.get("BAZARR_API_KEY", "")})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())


def missing_subtitles(bazarr):
    """Anime episodes still without Spanish subtitles, per show: Bazarr's wanted list, which counts
    the subtitles inside the file and the ones it has downloaded beside it. None but for Spanish."""
    counts = {}
    if not SPANISH:
        return counts
    for episode in bazarr("episodes/wanted?start=0&length=-1").get("data", []):
        if episode.get("seriesType") == "anime" and any(
                s.get("code2") == "es" for s in episode.get("missing_subtitles") or []):
            counts[episode["seriesTitle"]] = counts.get(episode["seriesTitle"], 0) + 1
    return counts


def subtitle_lines(counts, last):
    """"- One Piece: 97 episodes (20 fewer than last week)", most first."""
    lines = []
    for title, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        change = count - last[title] if title in last else None
        lines.append(f"{title}: {count} episode{'s' if count != 1 else ''}"
                     + ("" if not change else f" ({abs(change)} {'more' if change > 0 else 'fewer'} than last week)"))
    return lines


# A file this far from its episode's TVDB length is most likely another episode, a special or two in
# one (a pack whose OVA files hold regular episodes, a special's file that holds a regular one). TVDB's
# length can be wrong too (a 21-minute episode listed at 60), so a file is only flagged when it's
# also far from its season's usual length. Sonarr's own numbers and a listing of the pack: no file is opened.
LENGTH_OFF = (8, 0.5)  # minutes, and share of the episode's length; both must be passed
SEASON_EPISODE = re.compile(r"(?<![a-z0-9])s(\d{1,2})e(\d{1,4})(?![0-9])", re.I)
# "House 6x01.mkv", the Spanish sites' numbering.
SEASON_X_EPISODE = re.compile(r"(?<![a-z0-9])(\d{1,2})x(\d{2,3})(?![0-9])", re.I)
VIDEO = re.compile(r"\.(mkv|mp4|avi|m4v|ts|webm)$", re.I)


def run_minutes(text):
    """Sonarr's mediaInfo runTime ("23:39", "1:08:02") in minutes, or None."""
    parts = (text or "").split(":")
    if not all(p.isdigit() for p in parts) or len(parts) not in (2, 3):
        return None
    numbers = [int(p) for p in parts]
    return numbers[0] * 60 + numbers[1] + numbers[2] / 60 if len(numbers) == 3 else numbers[0] + numbers[1] / 60


def far(got, want):
    return abs(got - want) > max(LENGTH_OFF[0], LENGTH_OFF[1] * want)


def pack_episodes(names, season):
    """The episode numbers a pack's file names give for a season ("S06E01", "6x01")."""
    numbers = set()
    for name in names:
        if not VIDEO.search(name):
            continue
        said = SEASON_EPISODE.search(name) or SEASON_X_EPISODE.search(name)
        if said and int(said.group(1)) == season:
            numbers.add(int(said.group(2)))
    return numbers


def wrong_files(call, readlink=os.readlink, listdir=os.listdir):
    """{key: (title, season, episode)} for episodes whose file looks like another one: a single-episode
    file far from both the episode's TVDB length and its season's usual length, or a name saying special
    (S00) where the episode is a regular one, or the other way round. Keyed "series:file", so a
    replacement is checked afresh.

    Also {"series:season:pack": (title, season, "the pack has 22, TVDB 21")} for a season whose files
    all come from one pack that numbers it differently from TVDB, with a file far from TVDB's length (a pack that splits
    a double-length premiere in two, so every later file is one episode off; or one that counts double episodes as one)."""
    found, listed = {}, {}
    for series in call("series"):
        files = {f["id"]: f for f in call(f"episodefile?seriesId={series['id']}") or []}
        if not files:
            continue
        everything = call(f"episode?seriesId={series['id']}")
        episodes = [e for e in everything if e.get("episodeFileId") in files]
        shared = collections.Counter(e["episodeFileId"] for e in episodes)
        targets, lengths, odd = {}, collections.defaultdict(list), set()
        for file in files.values():
            try:
                targets[file["id"]] = readlink(file.get("path", ""))
            except OSError:  # not a link into the mount: its own name
                targets[file["id"]] = file.get("path", "")
        for episode in episodes:
            got = run_minutes((files[episode["episodeFileId"]].get("mediaInfo") or {}).get("runTime"))
            if got and shared[episode["episodeFileId"]] == 1:
                lengths[episode["seasonNumber"]].append(got)
        for episode in episodes:
            file = files[episode["episodeFileId"]]
            name = os.path.basename(targets[file["id"]])
            said = SEASON_EPISODE.search(name)
            swapped = bool(said) and (int(said.group(1)) == 0) != (episode["seasonNumber"] == 0)
            got, want = run_minutes((file.get("mediaInfo") or {}).get("runTime")), episode.get("runtime") or 0
            usual = sorted(lengths[episode["seasonNumber"]])
            usual = usual[len(usual) // 2] if len(usual) >= 3 else None
            if shared[file["id"]] == 1 and got and want > 0 and far(got, want):
                odd.add(episode["seasonNumber"])  # TVDB's length or the file is off
            off = (shared[file["id"]] == 1 and bool(got) and want > 0 and far(got, want)
                   and (usual is None or far(got, usual)))
            if swapped or off:
                found[f"{series['id']}:{file['id']}"] = (series.get("title", "?"), episode["seasonNumber"],
                                                         episode["episodeNumber"])
        # A pack counting the season differently is ordinary (a special at the end, a double finale as
        # one file); with a file far from TVDB's length as well, the numbers have likely slipped.
        for season in sorted(odd - {0}):
            mine = [e for e in episodes if e["seasonNumber"] == season]
            packs = {os.path.dirname(targets[e["episodeFileId"]]) for e in mine}
            if len(mine) < 3 or len(packs) != 1:
                continue
            pack = packs.pop()
            if pack not in listed:
                try:
                    listed[pack] = listdir(pack)
                except OSError:
                    listed[pack] = []
            numbers = pack_episodes(listed[pack], season)
            total = sum(1 for e in everything if e["seasonNumber"] == season)
            if len(numbers) >= 3 and len(numbers) != total:
                found[f"{series['id']}:{season}:{os.path.basename(pack)}"] = (
                    series.get("title", "?"), season, f"the pack has {len(numbers)} episodes, TVDB {total}")
    return found


def wrong_file_lines(found, said):
    """One line per show for the files not reported before: "Mushi-Shi S00E01, S01E02", "Avatar S02 (19
    episodes)", and one per season a pack numbers differently: "House S06: the pack has 22 episodes, TVDB 21"."""
    shows, packs = {}, []
    for key, (title, season, number) in found.items():
        if key in said:
            continue
        if isinstance(number, str):
            packs.append(f"{title} S{season:02}: {number}; its files may be one or more episodes off")
        else:
            shows.setdefault(title, set()).add((season, number))
    return [f"{title} " + ", ".join(f"S{s:02}E{e:02}" for s, e in sorted(episodes)) if len(episodes) <= 4
            else episodes_label(title, episodes) for title, episodes in sorted(shows.items())] + sorted(packs)


def unused_torrents(library=None, mount=None, walk=os.walk, readlink=os.readlink, listdir=os.listdir):
    """Torrents in the debrid mount that no link in the library (downloads included) points into.
    Reads the library's links and the mount's listings, never a file in it.

    Decypharr lists a torrent under one name and still opens it under others (the one it was added
    with, say). A link that uses such a name is matched to its torrent by the files inside. OSError when one can't
    be listed: the torrent it plays would be named."""
    library = library or os.environ.get("LIBRARY_DIR", "/srv/library")
    prefix = (mount or os.environ.get("DEBRID_MOUNT", "/srv/debrid")).rstrip("/") + "/__all__/"
    used = set()
    for root, folders, names in walk(library):
        for name in names + folders:  # a link to a whole torrent folder shows up as a folder
            try:
                target = readlink(os.path.join(root, name))
            except OSError:
                continue
            if target.startswith(prefix):
                used.add(target[len(prefix):].split("/", 1)[0])
    listed = set(listdir(prefix))

    def contents(name):
        try:
            return frozenset(listdir(prefix + name))
        except (FileNotFoundError, NotADirectoryError):  # gone, or a file on its own
            return frozenset()
    renamed = {contents(name) for name in used - listed} - {frozenset()}
    return sorted(name for name in listed - used if not renamed or contents(name) not in renamed)


# The release-group formats arr-init creates (scripts/arr-init.py GROUP_FORMATS), by the profile they
# score in. Their group lists are filled here, weekly.
GROUP_FORMATS = {"Proven group (Spanish)": "spanish", "Problem group (Spanish)": "spanish",
                 "Proven group (anime)": "anime", "Problem group (anime)": "anime"}
NO_GROUP = r"^(?!)$"
# What Sonarr leaves in the release-group field when the name has no group: never a group.
NOT_A_GROUP = {"", "?", "spanish", "castellano", "latino", "esp", "spa", "1080p", "720p", "2160p", "subs",
               "subses", "eac3", "aac", "multi", "dual", "jap", "mixed", "up", "web", "webrip", "web-dl", "hdtv",
               "x264", "x265", "hevc", "h264", "h265"}
# A release name saying it carries Spanish audio (series and films).
SPANISH_CLAIM = re.compile(r"castellano|spanish|espa[ñn]ol|\b(esp|spa|dual|multi)\b", re.I)
SPANISH_CODES, UNTAGGED = {"spa", "es", "spanish"}, {"und", "unknown", ""}


def track_languages(text):
    return {x.strip().lower() for x in (text or "").replace(",", "/").split("/")} - UNTAGGED


def group_record(files, grabs):
    """Per release group, what this library shows of it.

    files: library() entries (both apps). Anime files with tagged tracks count toward "do they carry
    Spanish subtitles"; series and film files whose name claims Spanish, with tagged audio, toward
    "is the claim true". grabs: (group, outcome) per download, outcome "imported", "failed",
    "removed" or "open". Castilian and Latino are both "spa" in the tags: that stays with the
    title rules."""
    record = {}
    for entry in files:
        f = entry.get("file") or {}
        group = (f.get("releaseGroup") or "").strip().lower()
        if group in NOT_A_GROUP:
            continue
        info = f.get("mediaInfo") or {}
        audio, subs = track_languages(info.get("audioLanguages")), track_languages(info.get("subtitles"))
        r = record.setdefault(group, collections.Counter())
        if entry.get("profile") == ANIME_PROFILE:
            if audio or subs:
                r["animeFiles"] += 1
                r["animeSpanishSubs"] += bool(subs & SPANISH_CODES)
        elif audio and SPANISH_CLAIM.search(f.get("sceneName") or f.get("relativePath") or ""):
            r["claims"] += 1
            r["claimsTrue"] += bool(audio & SPANISH_CODES)
    for group, outcome in grabs:
        group = (group or "").strip().lower()
        if group in NOT_A_GROUP:
            continue
        r = record.setdefault(group, collections.Counter())
        r["grabs"] += 1
        r["imported"] += outcome == "imported"
    return record


def group_lists(record, min_files=10, min_grabs=5, proven=0.9, problem=0.2, problem_grabs=0.3):
    """{format name: {group: reason}} from group_record. A group is judged on a signal once it has
    min_files files (min_grabs grabs) for it; a problem on any signal of a profile keeps it off
    that profile's proven list."""
    lists = {name: {} for name in GROUP_FORMATS}
    for group, r in record.items():
        problems = {"spanish": [], "anime": []}
        good = {"spanish": None, "anime": None}
        if r["grabs"] >= min_grabs and r["imported"] / r["grabs"] < problem_grabs:
            reason = f"{r['imported']} of {r['grabs']} grabs imported"
            problems["spanish"].append(reason)
            problems["anime"].append(reason)
        if r["animeFiles"] >= min_files:
            share = r["animeSpanishSubs"] / r["animeFiles"]
            if share < problem:
                problems["anime"].append(f"Spanish subtitles in {r['animeSpanishSubs']} of {r['animeFiles']} files")
            elif share >= proven:
                good["anime"] = f"Spanish subtitles in {r['animeSpanishSubs']} of {r['animeFiles']} files"
        if r["claims"] >= min_files:
            share = r["claimsTrue"] / r["claims"]
            if share < problem:
                problems["spanish"].append(f"names claim Spanish, {r['claimsTrue']} of {r['claims']} files have it")
            elif share >= proven:
                good["spanish"] = f"names claim Spanish, {r['claimsTrue']} of {r['claims']} files have it"
        for scope, label in (("spanish", "Spanish"), ("anime", "anime")):
            if problems[scope]:
                lists[f"Problem group ({label})"][group] = "; ".join(problems[scope])
            elif good[scope]:
                lists[f"Proven group ({label})"][group] = good[scope]
    return lists


def group_pattern(groups):
    return "^(" + "|".join(re.escape(g) for g in sorted(groups)) + ")$" if groups else NO_GROUP


def grab_outcomes(call, now, days=28):
    """(release group, outcome) for each download grabbed in the last days."""
    since = datetime.fromtimestamp(now - days * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    downloads = {}
    for event, outcome in ((GRABBED, None), (IMPORTED, "imported"), (FAILED, "failed"), (IGNORED, "removed")):
        for x in call(f"history/since?date={since}&eventType={event}") or []:
            if not x.get("downloadId"):
                continue
            d = downloads.setdefault(x["downloadId"], {"group": None, "outcome": "open"})
            if outcome is None:
                d["group"] = (x.get("data") or {}).get("releaseGroup")
            elif d["outcome"] != "imported":
                d["outcome"] = outcome
    return [(d["group"], d["outcome"]) for d in downloads.values() if d["group"]]


def group_tick(state, calls, files, now, interval=7 * 86400):
    """Once a week, fill the release-group formats from the library's record (group_record):
    groups whose files and grabs have worked here win ties, groups that haven't lose to anything
    else. The weekly Library check lists which groups moved. A failed read retries next scan.
    Spanish only: the record is Spanish audio and subtitles, and arr-init makes the formats for it."""
    if not SPANISH:
        return False
    with state.lock:
        groups = state.data.setdefault("groups", {})
        if now < groups.get("due", 0):
            return False
    try:
        grabs = [g for call in calls.values() for g in grab_outcomes(call, now)]
    except OSError:
        with state.lock:
            groups["due"] = now + 3600  # a month of history is a heavy read: not every scan
            state.save()
        raise
    lists = group_lists(group_record(files, grabs))
    found = 0
    for kind, call in calls.items():
        for cf in call("customformat") or []:
            if cf.get("name") not in lists:
                continue
            found += 1
            value = group_pattern(lists[cf["name"]])
            spec = next((x for x in cf.get("specifications") or []
                         if x.get("implementation") == "ReleaseGroupSpecification"), None)
            field = spec and next((f for f in spec.get("fields") or [] if f.get("name") == "value"), None)
            if field is None or field.get("value") == value:
                continue
            field["value"] = value
            call(f"customformat/{cf['id']}", cf, method="PUT")
    if not found:  # arr-init hasn't created the formats yet
        with state.lock:
            groups["due"] = now + 3600
            state.save()
        return False
    with state.lock:
        before = groups.get("lists", {})
        moved = {f"{name}: {group}": chosen[group] for name, chosen in lists.items()
                 for group in set(chosen) - set(before.get(name, {}))}
        if moved:  # kept until a Library check reports them
            groups["moved"] = {**groups.get("moved", {}), **moved}
        groups.update(lists=lists, due=now + interval)
        state.save()
    print("release groups: " + ", ".join(f"{name} {len(chosen)}" for name, chosen in lists.items()), flush=True)
    return True


def heading(title):
    """A section's name in bold, what to do about it plain: "**Won't play:** the debrid mount…"."""
    cut = min((i for i in (title.find(": "), title.find(" (")) if i > 0), default=len(title))
    name, rest = title[:cut], title[cut:]
    if rest.startswith(": "):
        name, rest = name + ":", rest[1:]
    return f"**{name}**{rest}"


def digest_tick(state, files, now, notify, interval=7 * 86400, grace=86400, report_after=4, subtitles=None,
                misfiled=None, unused=None):
    """Once a week, one phone message with only what needs a person: titles still without a
    better release after report_after weekly searches, Latino files with no Castilian copy
    (latino_tick), how much Spanish is unconfirmed when that changed, and new titles that can't be
    read. Nothing is sent when there is nothing new; a failed send retries next scan.

    subtitles, when given, is read only when the message is due: the anime episodes still without
    Spanish subtitles per show (missing_subtitles), listed every week with the change since the
    last one, so the gap Bazarr hasn't closed stays in view.

    misfiled (wrong_files) and unused (unused_torrents), when given, are also read only when it's due;
    each finding is said once."""
    with state.lock:
        digest = state.data.setdefault("digest", {})
        if "due" not in digest:
            digest["due"] = now + grace  # The first one after a day of searches and imports.
            state.save()
        if now < digest["due"]:
            return False
    counts = None
    if subtitles:
        try:
            counts = subtitles()
        except (OSError, ValueError) as error:  # Bazarr down: the rest of the message goes out.
            print(f"library digest: subtitles skipped ({scan_error(error)})", flush=True)
    found = spare = None
    try:
        found = misfiled() if misfiled else None
    except (OSError, ValueError, KeyError) as error:
        print(f"library digest: wrong-file check skipped ({scan_error(error)})", flush=True)
    try:
        spare = unused() if unused else None
    except OSError as error:  # the mount is down: next week
        print(f"library digest: unused torrents skipped ({scan_error(error)})", flush=True)
    with state.lock:
        upgrades = state.data.get("upgrades", {})
        exhausted = [key for key in sorted(upgrades) if upgrades[key].get("searches", 0) >= report_after
                     and not upgrades[key].get("digestedAt") and now >= upgrades[key]["lastSearchAt"] + grace]
        tracks = state.data.get("latino", {}) if SPANISH else {}  # saved before a switch away from es
        unsaid = tracks.get("unsaid", [])
        listen = [] if not any(unsaid) or unsaid == digest.get("unsaid") else [
            f"{unsaid[0]} files whose Spanish doesn't say which, {unsaid[1]} with no language tag"]
        latino = sorted({job["label"] for job in tracks.get("jobs", {}).values()
                         if job.get("searches", 0) >= report_after and not job.get("digestedAt")})
        broken = [label for label in unreadable(files, now) if label not in digest.get("unreadable", [])]
        check = state.data.get("readCheck", {})
        # Reported after every weekly read check that finds them: they stay broken until fixed.
        stale = [] if check.get("reported", True) else check.get("broken", [])
        misfits = wrong_file_lines(found, set(digest.get("misfiled", []))) if found else []
        fresh = [name for name in spare or [] if name not in set(digest.get("unused", []))]
        sections = [("No better release after four searches (an interactive search shows why):",
                     [upgrades[key]["label"] for key in exhausted]),
                    ("Latino audio only, and no Castilian copy after four searches:", latino),
                    ("Unconfirmed Spanish, to listen to (make spanish-tracks lists them):", listen),
                    ("Sonarr/Radarr can't read the file (try playing it):", broken),
                    ("Won't play: the debrid mount can't read them (restart Decypharr, runbook):", stale),
                    ("Anime without Spanish subtitles yet (Bazarr keeps looking):",
                     subtitle_lines(counts, digest.get("subtitles", {})) if counts else []),
                    ("Episodes whose file may be another episode or a special (its length or name doesn't "
                     "match; play it to check):", misfits),
                    (f"Torrents on the debrid that nothing in the library uses, new since last week ({len(spare or [])} "
                     "in all; delete by hand what you don't want):", fresh),
                    ("Release groups by their record here (preferred from now on, or avoided):",
                     [f"{key} ({why})" for key, why in sorted(state.data.get("groups", {}).get("moved", {}).items())])]
        lines = [line for title, labels in sections if labels
                 for line in [heading(title), *[f"- {label}" for label in labels[:15]],
                              *([f"- and {len(labels) - 15} more"] if len(labels) > 15 else [])]]
    sent = False
    if lines:
        count = len(exhausted) + len(latino) + len(listen) + len(broken) + len(stale) + len(misfits) + len(fresh)
        try:
            notify({"title": f"Library check: {count} to look at" if count else "Library check",
                    "message": "\n".join(lines),
                    "priority": 3, "tags": ["mag"], "group": "media"})
        except Exception as error:
            print(f"library digest: failed ({scan_error(error)}); will retry later", flush=True)
            return False
        sent = True
        print(f"library digest: sent {count} items", flush=True)
    with state.lock:
        for key in exhausted:
            state.data["upgrades"][key]["digestedAt"] = now
        digest["unsaid"] = unsaid
        for job in tracks.get("jobs", {}).values():
            if job.get("searches", 0) >= report_after:
                job.setdefault("digestedAt", now)
        digest["unreadable"] = sorted(set(digest.get("unreadable", [])) | set(broken))
        if "reported" in check:
            check["reported"] = True
        if counts is not None:
            digest["subtitles"] = counts
        if found is not None:  # a file fixed since is forgotten, so a new problem with it is said again
            digest["misfiled"] = sorted(found)
        if spare is not None:
            digest["unused"] = sorted(spare)  # only those still unused: one used again and dropped is said again
        if lines:
            state.data.get("groups", {}).pop("moved", None)
        digest["due"] = now + interval
        state.save()
    return sent


# History event types: imported from the download folder, and a file deleted (Sonarr, Radarr).
GRABBED, IMPORTED, FAILED, FILE_DELETED = 1, 3, 4, {"sonarr": 5, "radarr": 6}
# Taken off the queue on purpose (stuck_tick, or by hand). By name: Radarr's number isn't accepted here.
IGNORED = "downloadIgnored"


def episodes_label(title, episodes):
    """"The Bear S04E09", "The Bear S04 (10 episodes)", "The Bear S01–S04 (40 episodes)"."""
    seasons = sorted({season for season, _ in episodes})
    if len(episodes) == 1:
        (season, number), = episodes
        return f"{title} S{season:02}E{number:02}"
    span = f"S{seasons[0]:02}" + (f"–S{seasons[-1]:02}" if len(seasons) > 1 else "")
    return f"{title} {span} ({len(episodes)} episodes)"


def new_media(kind, imports, deletions):
    """(new, better): labels of what a day's imports added, and the titles they only replaced with
    a better copy (Sonarr/Radarr deleted the old file as an upgrade)."""
    field = "episodeId" if kind == "sonarr" else "movieId"
    upgraded = {d.get(field) for d in deletions if (d.get("data") or {}).get("reason") == "Upgrade"}
    groups = {}  # (title, better) -> {(season, episode)}
    for record in imports:
        if kind == "sonarr":
            series, episode = record.get("series") or {}, record.get("episode") or {}
            title, item = series.get("title", "?"), (episode.get("seasonNumber", 0), episode.get("episodeNumber", 0))
        else:
            movie = record.get("movie") or {}
            title, item = f"{movie.get('title', '?')} ({movie.get('year')})" if movie.get("year") else movie.get("title", "?"), None
        groups.setdefault((title, record.get(field) in upgraded), set()).add(item)
    label = (lambda title, items: episodes_label(title, items)) if kind == "sonarr" else (lambda title, items: title)
    # An episode both added and upgraded the same day counts as new.
    new = {title for title, better in groups if not better}
    return ([label(t, groups[t, False]) for t in sorted(new)],
            [t for t, better in sorted(groups) if better and t not in new])


def new_media_tick(state, calls, now, notify, hour=None):
    """Once a day (daily_due: 20:00 in the server's time zone unless LIBRARY_MESSAGE_HOUR says
    another hour), one low-priority message with what came into the library since the last one,
    instead of one per import."""
    with state.lock:
        news = state.data.setdefault("newMedia", {})
        if "since" not in news:
            news["since"] = now
            state.save()
            return False
        since = news["since"]
    if now < daily_due(since, hour):
        return False
    new, better = [], []
    for kind, call in calls.items():
        include = "includeSeries=true&includeEpisode=true" if kind == "sonarr" else "includeMovie=true"
        imports = call(f"history/since?date={iso(since)}&eventType={IMPORTED}&{include}")
        deletions = call(f"history/since?date={iso(since)}&eventType={FILE_DELETED[kind]}")
        added, upgraded = new_media(kind, imports, deletions)
        new += added
        better += upgraded
    if new or better:
        lines = [f"- {label}" for label in new[:25]] + ([f"- and {len(new) - 25} more"] if len(new) > 25 else [])
        if better:
            lines += ["", f"**Better copies** ({len(better)}): " + ", ".join(better[:8])
                      + (", …" if len(better) > 8 else "")]
        notify({"title": f"New in the library: {len(new)}" if new else "Better copies in the library",
                "message": "\n".join(lines).strip(), "priority": 2, "tags": ["tv"]})
        print(f"new media: sent {len(new)} new, {len(better)} better", flush=True)
    with state.lock:
        news["since"] = now
        state.save()
    return True


# What a release name carries after its title, and the sites some stamp on it.
RELEASE_TAIL = re.compile(r"[\s.\[(_-]+(?:\d{3,4}p|2160|4K|UHD|WEB|WEBRip|WEB-DL|BluRay|BD(?:Rip|\d{3,4})|HDTV|REMUX|"
                          r"COMPLETE|MULTi|DUAL|x26[45]|H[ .]?26[45]|HEVC|AVC|NF|AMZN|DSNP|CR)\b.*", re.I)
SITE = re.compile(r"[\s.\[(]*(?:www\.)[\w-]+\.[a-z]{2,4}\b[\])]?", re.I)


def release_title(label):
    """A release or file name as a person reads it: "Los siete samurais BD1080.www.pctnew.com.mkv"
    -> "Los siete samurais", "Fullmetal.Alchemist.S01.1080p.BluRay" -> "Fullmetal Alchemist S01"."""
    title = re.sub(r"\.(?:mkv|mp4|avi|m4v)$", "", label, flags=re.I)
    title = SITE.sub("", title)
    title = re.sub(r"^\s*(\[[^]]*\]\s*)+", "", title)
    if " " not in title.strip():
        title = title.replace(".", " ").replace("_", " ")
    title = RELEASE_TAIL.sub("", title)
    if title.count("[") > title.count("]"):  # the tail cut a bracket in half: drop its start too
        title = title[:title.rfind("[")]
    title = re.sub(r"(\s*\[[^]]*\])+\s*$", "", title)  # trailing tags: "[S1 S2 OVA]"
    return (title.strip(" .-[](,") or label)[:60]


def fixed_message(events):
    """The lines of the "Fixed by itself" message for the events fixed() noted."""
    def names(labels, limit=6):
        counts = {}
        for label, count in labels:
            label = release_title(label)
            counts[label] = counts.get(label, 0) + count
        shown = [f"{label} ({n})" if n > 1 else label for label, n in sorted(counts.items(), key=lambda x: -x[1])[:limit]]
        return ", ".join(shown) + (", …" if len(counts) > limit else "")
    lines = []
    imported = [(e["label"], e["count"]) for e in events if e["what"] == "imported"]
    if imported:
        lines.append(f"Imported {sum(n for _, n in imported)} from packs Sonarr/Radarr couldn't: {names(imported)}")
    followed = [(e["label"], e["count"]) for e in events if e["what"] == "followed"]
    if followed:
        lines.append(f"Followed every season Seerr asked for: {names(followed)}")
    cleared = [e for e in events if e["what"] == "cleared"]
    if cleared:
        reasons = {}
        for e in cleared:
            reasons[e.get("reason", "stuck")] = reasons.get(e.get("reason", "stuck"), 0) + 1
        lines.append(f"Cleared {len(cleared)} stuck downloads ("
                     + ", ".join(f"{n} {r}" for r, n in sorted(reasons.items(), key=lambda x: -x[1])) + "): "
                     + names([(e["label"], 1) for e in cleared], 4))
    blocked = [(e["label"], 1) for e in events if e["what"] == "blocklisted"]
    if blocked:
        lines.append(f"Blocklisted {len(blocked)} releases imported before and grabbed again: {names(blocked)}")
    extras = [(e["label"], e["count"]) for e in events if e["what"] == "extras"]
    if extras:
        lines.append(f"Kept {sum(n for _, n in extras)} extras out of imports: {names(extras, 4)}")
    filler = [(e["label"], e["count"]) for e in events if e["what"] == "filler"]
    if filler:
        lines.append(f"Removed {sum(n for _, n in filler)} filler episodes that came back: {names(filler)}")
    return lines


def fixed_tick(state, now, notify, hour=None):
    """Once a day, with the "new in the library" message: what the worker put right by itself
    (imports from packs, seasons followed, stuck downloads cleared). Nothing when nothing happened."""
    with state.lock:
        log = state.data.setdefault("fixed", {})
        if "since" not in log:
            log["since"] = now
            state.save()
            return False
        if now < daily_due(log["since"], hour):
            return False
        events = list(log.get("events", []))
    lines = fixed_message(events)
    if lines:
        notify({"title": f"Fixed by itself: {len(events)}", "message": "\n".join(f"- {line}" for line in lines),
                "priority": 2, "tags": ["wrench"]})
        print(f"fixed by itself: sent {len(events)} events", flush=True)
    with state.lock:
        log["events"] = log.get("events", [])[len(events):]
        log["since"] = now
        state.save()
    return bool(lines)


def library_message(bodies):
    """The day's one Library message from new_media_tick's and fixed_tick's: the first as it is,
    the others after it under their titles."""
    first, rest = bodies[0], bodies[1:]
    text = "\n\n".join([first["message"]] + [f"**{b['title']}**\n{b['message']}" for b in rest])
    return {**first, "message": text[:3900]}


# Seerr's webhook events for a request that reached Sonarr (Settings → Notifications → Webhook).
SEERR_APPROVED = {"MEDIA_APPROVED", "MEDIA_AUTO_APPROVED"}
RUSH_FOR = 600  # How long a request skips the search grace; Seerr adds the show to Sonarr after notifying.
wake = threading.Event()


def seerr_hook(state, body, now):
    """Note a show Seerr just sent to Sonarr, so its first searches skip the grace. True if noted."""
    tvdb = str(body.get("tvdbId") or "").strip()
    if body.get("notification_type") not in SEERR_APPROVED or body.get("media_type") != "tv" or not tvdb.isdigit():
        return False
    with state.lock:
        rush = state.data.setdefault("rush", {})
        for key in [k for k, entry in rush.items() if entry["until"] <= now]:
            del rush[key]
        rush[tvdb] = {"at": now, "until": now + RUSH_FOR, "seen": False}
        state.save()
    print(f"seerr request: tvdb {tvdb} searched without waiting", flush=True)
    return True


def rush_pending(state, now):
    """A request whose show hasn't reached Sonarr yet: the worker looks again sooner."""
    with state.lock:
        return any(not e["seen"] and e["until"] > now for e in state.data.get("rush", {}).values())


def retry_tick(state, call, kind, now, max_attempts=6, budget=2, grace=900, base_delay=3600,
               notify=None, batch=1, recheck=7 * 86400):
    """No library mutations: searches only, excluding queued/actively searched content.

    One episode per search command: in a search of several, Sonarr grabs a pack covering them once
    per episode, before the first grab reaches the queue (a Dragon Box pack, 49 times in one
    search). After a grab, busy_content holds the show back until it lands; a season pack then
    covers the rest. A season with no file at all is searched as a season instead: an episode
    search turns season packs down ("Full season pack"), and for older seasons packs are often all
    there is. The budget counts commands. After max_attempts, content is alerted once and searched
    again every `recheck` seconds, so a release that appears later is still picked up.
    """
    missing = missing_content(call, kind, now)
    busy, busy_series = busy_content(call, kind, now)
    if any(c.get("status") in ("queued", "started")
           and c.get("name") in ("MissingEpisodeSearch", "MissingMoviesSearch") for c in call("command")):
        busy.update(item["id"] for item in missing)
    if search_backlog(call):
        budget = 0
    # Seasons without a single file: searched as a season, so a season pack can be taken.
    empty_seasons, shows = set(), []
    if kind == "sonarr" and (missing or rush_pending(state, now)):
        shows = call("series") or []
        empty_seasons = {(s["id"], season["seasonNumber"]) for s in shows
                         for season in s.get("seasons") or []
                         if season["seasonNumber"] > 0 and season.get("monitored")
                         and (season.get("statistics") or {}).get("episodeFileCount") == 0}
    prefix = kind + ":"
    keys = {prefix + str(item["id"]) for item in missing}
    issued = 0
    with state.lock:
        jobs = state.data["jobs"]
        # Just requested in Seerr, which leaves the search to us: no grace, Sonarr didn't search.
        rush = {int(k): e for k, e in state.data.get("rush", {}).items() if e["until"] > now} if kind == "sonarr" else {}
        for key in list(jobs):
            if key.startswith(prefix) and key not in keys:
                del jobs[key]  # Completed or unmonitored; reset if it becomes missing again.
        for item in missing:
            key = prefix + str(item["id"])
            jobs.setdefault(key, {"attempts": 0, "due": now + grace})
            jobs[key]["label"] = item["label"]
            if item.get("tvdbId") in rush:
                rush[item["tvdbId"]]["seen"] = True
                if not jobs[key]["attempts"]:
                    jobs[key]["due"] = min(jobs[key]["due"], now)
        # In Sonarr for two minutes with nothing missing: everything requested already has a file.
        for show in shows:
            entry = rush.get(show.get("tvdbId"))
            if entry and (show.get("statistics") or {}).get("episodeCount") and now >= entry["at"] + 120:
                entry["seen"] = True
        candidates = sorted(missing, key=lambda item: jobs[prefix + str(item["id"])]["due"])
        groups = {}
        for item in candidates:
            job = jobs[prefix + str(item["id"])]
            if (job["due"] > now
                    or item["id"] in busy or item.get("seriesId") in busy_series):
                continue
            # Films are searched one at a time; episodes together with the rest of their season.
            group = (item["seriesId"], item.get("seasonNumber")) if kind == "sonarr" else item["id"]
            if group in groups or len(groups) < budget:
                groups.setdefault(group, []).append(item)
        for group, items in groups.items():
            if kind == "sonarr" and group in empty_seasons:
                command = {"name": "SeasonSearch", "seriesId": group[0], "seasonNumber": group[1]}
            else:
                items = items[:batch]
                ids = [item["id"] for item in items]
                command = {"name": "EpisodeSearch" if kind == "sonarr" else "MoviesSearch",
                           "episodeIds" if kind == "sonarr" else "movieIds": ids}
            response = call("command", command)
            for item in items:
                key = prefix + str(item["id"])
                job = jobs[key]
                job["attempts"] += 1
                job["due"] = now + (recheck if job["attempts"] >= max_attempts
                                    else min(base_delay * 2 ** (job["attempts"] - 1), 86400))
                job["commandId"] = response["id"]
                job["lastSearchAt"] = now
                busy.add(item["id"])
                print(f"recovery search: {key} attempt={job['attempts']} command={response['id']}", flush=True)
            issued += 1
            state.save()  # Persist each accepted command before issuing another.
        # Wait for the last search to finish and for an import to appear before alerting.
        alerts = []
        for item in candidates:
            key = prefix + str(item["id"])
            job = jobs[key]
            last_search = job.get("lastSearchAt", job["due"])
            if (job["attempts"] < max_attempts or job.get("alertedAt")
                    or now < last_search + grace or item["id"] in busy
                    or item.get("seriesId") in busy_series):
                continue
            alerts.append({"key": key, "label": job["label"], "attempts": job["attempts"]})
            if len(alerts) >= 20:
                break
        state.save()
    if alerts and notify:
        payload = {"event": "recovery.exhausted", "app": kind, "items": alerts,
                   "message": "Automatic searches exhausted; content is still missing:\n"
                              + "\n".join(f"- {a['label']} ({a['attempts']} searches)" for a in alerts)
                              + f"\nCheck an interactive search in {kind.capitalize()} for release rejections."}
        try:
            accepted = notify(payload)
        except Exception as error:
            print(f"recovery alert: {kind} failed ({type(error).__name__}); will retry later", flush=True)
        else:
            if accepted:
                with state.lock:
                    for alert in alerts:
                        job = state.data["jobs"].get(alert["key"])
                        if job:
                            job["alertedAt"] = now
                    state.save()
                print(f"recovery alert: {kind} delivered items={len(alerts)}", flush=True)
    return issued


def duration(seconds):
    """"2 min", "3 h 20 min", "2 days" (as scripts/ntfy.py words it)."""
    minutes = max(1, round(seconds / 60))
    if minutes < 60:
        return f"{minutes} min"
    if minutes < 48 * 60:
        h, m = divmod(minutes, 60)
        return f"{h} h {m} min" if m else f"{h} h"
    return f"{round(minutes / 1440)} days"


def scan_error(error):
    """The error type, plus the status and API path of a failed request. Messages and query
    strings may contain credentials, so they are never logged; the API key travels in a header."""
    if isinstance(error, urllib.error.HTTPError):
        return f"{type(error).__name__} {error.code} {urllib.parse.urlsplit(error.url or '').path}"
    return type(error).__name__


def scan_health(state, kind, now, notify, error=None, after=1800):
    """Tell the phone once when an app's scans have failed for `after` seconds, and again when
    they work. Scans retry every 5 minutes, so a short outage (an *arr restarting) stays quiet."""
    with state.lock:
        failures = state.data.setdefault("scanFailures", {})
        failing = failures.get(kind)
        if error is None:
            if not failing:
                return
            del failures[kind]
            state.save()
            if not failing.get("alertedAt"):
                return
            message = {"title": f"{kind.capitalize()} answers again",
                       "message": f"After {duration(now - failing['since'])}; searches and queue cleanup carry on.",
                       "priority": 2, "tags": ["white_check_mark"], "sequence_id": f"scans-{kind}"}
        else:
            failing = failures.setdefault(kind, {"since": now})
            failing["error"] = scan_error(error)
            state.save()
            if failing.get("alertedAt") or now - failing["since"] < after:
                return
            minutes = int((now - failing["since"]) // 60)
            message = {"title": f"{kind.capitalize()} isn't answering",
                       "message": f"For {minutes} minutes arr-recovery couldn't reach it ({failing['error']}), so"
                                  " nothing searches for missing episodes or cleans its queue. Playback isn't"
                                  f" affected. It usually recovers by itself; if not: make logs s={kind}.",
                       "priority": 4, "tags": ["warning"], "sequence_id": f"scans-{kind}",
                       "click": agent_api.link(kind, "/system/status")}
    try:
        notify(message)
    except Exception as notify_error:
        print(f"scan alert: {kind} failed ({scan_error(notify_error)}); will retry later", flush=True)
        if error is None:
            with state.lock:  # Keep the recovery message pending.
                state.data["scanFailures"][kind] = failing
                state.save()
        return
    if error is not None:
        with state.lock:
            failing["alertedAt"] = now
            state.save()


def dub_tick(state, call, kind, files, budget=5):
    """Blocklist the release behind each imported Brazilian "DUAL" file, once, so the weekly
    search can't grab the same release again: its name scores better than the file it brings.
    Marking the grab failed is what Sonarr/Radarr's History → "Mark as failed" does; the file
    stays until something better replaces it."""
    done = 0
    for entry in files:
        file = entry["file"]
        key = f"{kind}:{file.get('id')}"
        with state.lock:
            handled = state.data.setdefault("dubBlocklist", {})
            if not file.get("id") or key in handled or not brazilian_dual(file, entry.get("original")):
                continue
        if done >= budget:
            break
        if kind == "sonarr":
            episodes = call(f"episode?episodeFileId={file['id']}")
            history = call(f"history?episodeId={episodes[0]['id']}&pageSize=100")["records"] if episodes else []
        else:
            history = call(f"history/movie?movieId={entry['id']}")
        imported = next((h for h in history if h.get("eventType") == "downloadFolderImported"
                         and str((h.get("data") or {}).get("fileId")) == str(file["id"])), None)
        grab = imported and next((h for h in history if h.get("eventType") == "grabbed"
                                  and h.get("downloadId") == imported.get("downloadId")), None)
        # Marking one episode's grab failed fails the whole pack, every episode in it, and
        # searches them all again; the pack's other episodes find it failed already.
        failed = grab and any(h.get("eventType") == "downloadFailed" and h.get("downloadId") == grab.get("downloadId")
                              for h in history)
        if grab and not failed:
            call(f"history/failed/{grab['id']}", {})
            print(f"dub blocklist: {entry['label']}: {grab.get('sourceTitle')!r} holds a Brazilian dub", flush=True)
        done += 1
        with state.lock:  # Also when there's no grab to mark (a manual import): nothing to redo.
            state.data["dubBlocklist"][key] = grab.get("sourceTitle") if grab else None
            state.save()
    return done


# Shows kept without their filler, with their page on Anime Filler List. Dragon Ball GT stays out: the
# list counts all of it as filler, for not coming from the manga.
FILLER_SHOWS = {
    "Bleach": "bleach",
    "Boruto: Naruto Next Generations": "boruto-naruto-next-generations",
    "Dragon Ball": "dragon-ball",
    "Dragon Ball Z": "dragon-ball-z",
    "Fullmetal Alchemist: Brotherhood": "fullmetal-alchemist-brotherhood",
    "Naruto": "naruto",
    "Naruto Shippuden": "naruto-shippuden",
    "One Piece": "one-piece",
}
# Off unless the person asks: it deletes files.
SKIP_FILLER = os.environ.get("ANIME_FILLER", "").strip().lower() == "skip"
FILLER_PAGE = "https://www.animefillerlist.com/shows/"
FILLER_BLOCK = re.compile(r'<div class="filler">.*?</div>', re.S)
FILLER_RANGE = re.compile(r">(\d+)(?:-(\d+))?</a>")


def filler_numbers(page):
    """The absolute numbers of a show's "Filler Episodes" line; mixed episodes stay."""
    block = FILLER_BLOCK.search(page)
    numbers = set()
    for first, last in FILLER_RANGE.findall(block[0]) if block else []:
        numbers.update(range(int(first), int(last or first) + 1))
    return numbers


def filler_page(slug):
    request = urllib.request.Request(FILLER_PAGE + slug, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8", "replace")


def filler_tick(state, call, now, page=filler_page, interval=86400, retry=3600, most=60):
    """Once a day, keep filler out of the FILLER_SHOWS: unmonitor it, new episodes included, and
    delete any file that came back with a season pack. A file that also holds a canon episode stays.
    A page that lists no filler, or more files at once than a new season could explain, changes
    nothing: that's the page having changed."""
    with state.lock:
        if now < state.data.setdefault("filler", {}).get("due", 0):
            return 0
    removed = 0
    try:
        for series in call("series"):
            slug = FILLER_SHOWS.get(series["title"])
            if not slug:
                continue
            numbers = filler_numbers(page(slug))
            if not numbers:
                print(f"filler: nothing listed for {series['title']}, left alone", flush=True)
                continue
            episodes = [e for e in call(f"episode?seriesId={series['id']}") if e["seasonNumber"] > 0]
            filler = [e for e in episodes if e.get("absoluteEpisodeNumber") in numbers]
            canon = {e.get("episodeFileId") for e in episodes if e.get("absoluteEpisodeNumber") not in numbers}
            files = sorted({e["episodeFileId"] for e in filler if e.get("episodeFileId")} - canon)
            if len(files) > most:
                print(f"filler: {len(files)} files of {series['title']} at once, left alone", flush=True)
                continue
            followed = [e["id"] for e in filler if e.get("monitored")]
            if followed:
                call("episode/monitor", {"episodeIds": followed, "monitored": False}, "PUT")
            if files:
                call("episodefile/bulk", {"episodeFileIds": files}, "DELETE")
                fixed(state, "filler", series["title"], len(files))
                removed += len(files)
            if followed or files:
                print(f"filler: {series['title']}: {len(followed)} unfollowed, {len(files)} files deleted", flush=True)
    except OSError as error:  # Page or Sonarr away: the next try is in an hour.
        print(f"filler: skipped ({scan_error(error)})", flush=True)
        interval = retry
    with state.lock:
        state.data["filler"]["due"] = now + interval
        state.save()
    return removed


TITLE_LIBRARIES = ("anime", "series")  # Galego's titles come from its files.
GENERIC_TITLE = re.compile(r"^(?:Episod(?:e|io)|Cap[ií]tulo) \d+(?: / (?:Episod(?:e|io)|Cap[ií]tulo) \d+)*$", re.I)
REFRESH_EPISODE = ("/Refresh?MetadataRefreshMode=FullRefresh&ImageRefreshMode=Default"
                   "&ReplaceAllMetadata=true&ReplaceAllImages=false&Recursive=false")


def jellyfin_request(path, method=None):
    return urllib.request.Request("http://jellyfin:8096/" + path, method=method, data=b"" if method == "POST" else None,
                                  headers={"Authorization": f'MediaBrowser Token="{os.environ["JELLYFIN_API_KEY"]}"'})


def jellyfin_api(path, method=None):
    with urllib.request.urlopen(jellyfin_request(path, method), timeout=30) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def jellyfin_subtitle(item, source, index):
    """One embedded subtitle as text. Jellyfin answers when it has pulled every subtitle of the file
    out (its own limit is 30 minutes), so the wait is long."""
    with urllib.request.urlopen(jellyfin_request(f"Videos/{item}/{source}/Subtitles/{index}/0/Stream.srt"),
                                timeout=35 * 60) as response:
        response.read()


def media_folder(library):
    """The Jellyfin library's folder under /media (movies, series, anime, galego), as
    scripts/media-init.py made it: its name is in the household's language and can be renamed."""
    return next((loc.split("/")[2] for loc in library.get("Locations") or [] if loc.startswith("/media/")), None)


def title_tick(state, jellyfin, now, interval=7 * 86400, window=30 * 86400, budget=25, pace=3, sleep=time.sleep):
    """Once a week, ask again for the recent episodes without a real title: one that arrives before
    its sources have the title keeps the show's name or "Episodio 5", and nothing asks twice. A few
    at a time, because a refresh also reads the file through the debrid mount. A failed read retries
    next scan. scripts/jellyfin-metadata.py sets the sources."""
    with state.lock:
        if now < state.data.setdefault("titles", {}).get("due", 0):
            return 0
    wanted = []
    for library in jellyfin("Library/VirtualFolders"):
        if media_folder(library) not in TITLE_LIBRARIES:
            continue
        episodes = jellyfin(f"Items?ParentId={library['ItemId']}&IncludeItemTypes=Episode&Recursive=true"
                            "&Fields=DateCreated&SortBy=DateCreated&SortOrder=Descending&Limit=300")["Items"]
        for episode in episodes:
            added = datetime.strptime(episode["DateCreated"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
            name = episode.get("Name") or ""
            if now - added.timestamp() < window and (name == episode.get("SeriesName") or GENERIC_TITLE.match(name)):
                wanted.append(episode)
    for episode in wanted[:budget]:
        jellyfin(f"Items/{episode['Id']}{REFRESH_EPISODE}", "POST")
        sleep(pace)
    if wanted:
        print(f"titles: asked again for {min(len(wanted), budget)} of {len(wanted)} episodes without one", flush=True)
    with state.lock:
        state.data["titles"]["due"] = now + interval
        state.save()
    return min(len(wanted), budget)


SUBTITLE_CACHE = threading.Lock()


def embedded_text_subtitle(item):
    """(media source, stream index) of the item's first subtitle inside the file, as text."""
    for source in item.get("MediaSources") or []:
        for stream in source.get("MediaStreams") or []:
            if stream.get("Type") == "Subtitle" and not stream.get("IsExternal") and stream.get("IsTextSubtitleStream"):
                return source["Id"], stream["Index"]
    return None


def first_scan_tick(state, jellyfin, files, now, rest=6 * 3600):
    """Have Jellyfin scan a library it has found nothing in yet. After an import Radarr and Sonarr
    tell Jellyfin which folder changed, and Jellyfin refreshes the nearest folder above it that it
    has an item for. A library's folder gets its item with the first thing a scan finds in it, so
    the first film and the first episode of a new server waited for Jellyfin's own scan, up to
    twelve hours. One scan when the apps have a file under a library folder Jellyfin has no item
    for, and again after rest for a folder whose files Jellyfin won't take."""
    paths = [entry["file"].get("path") or "" for entry in files]
    filled = [folder for library in jellyfin("Library/VirtualFolders") for folder in library.get("Locations") or []
              if any(path.startswith(folder.rstrip("/") + "/") for path in paths)]
    with state.lock:
        asked = state.data.setdefault("firstScan", {})
        due = [folder for folder in filled if now - asked.get(folder, 0) >= rest]
    if not due:
        return 0
    known = {item.get("Path") for item in jellyfin("Items?Recursive=true&IncludeItemTypes=Folder&Fields=Path")["Items"]}
    unseen = [folder for folder in due if folder not in known]
    if not unseen:
        return 0
    jellyfin("Library/Refresh", "POST")
    with state.lock:
        asked.update(dict.fromkeys(unseen, now))
        state.save()
    print(f"first scan: asked Jellyfin to scan, it had nothing from {', '.join(unseen)} yet", flush=True)
    return len(unseen)


def watching(jellyfin):
    return any(session.get("NowPlayingItem") for session in jellyfin("Sessions"))


def subtitle_cache_tick(state, jellyfin, now, fetch=jellyfin_subtitle, window=7 * 86400, tries=3, paused=False,
                        spawn=lambda run: threading.Thread(target=run, daemon=True, name="subtitles").start(),
                        mount=None):
    """Have Jellyfin pull the subtitles out of each new film or episode before anyone plays it. On
    the first play of a file with subtitles inside (a forced track is shown even when none is
    picked), Jellyfin reads the whole file through the debrid mount to take all of them out, while
    the video streams over the same link: a 55 GB film stalls for minutes. One request per
    file does it ahead, one file at a time in a thread, and only while nobody is watching. Files
    added in the last week (window); a failed one is tried again up to tries times. Never a file
    that resolves into the debrid mount: TorBox counts every byte it serves over 15 days, and reading
    whole files from it (hundreds of GB in a few days) earns an abuse warning."""
    debrid = (mount or os.environ.get("DEBRID_MOUNT", "/srv/debrid")).rstrip("/") + "/"
    if paused or not SUBTITLE_CACHE.acquire(blocking=False):
        return 0
    started = False
    try:
        with state.lock:
            cache = state.data.setdefault("subtitleCache", {})
            for key in [k for k, entry in cache.items() if now - entry["added"] > window]:
                del cache[key]
            known = {k: dict(entry) for k, entry in cache.items()}
        if watching(jellyfin):
            return 0
        items = jellyfin("Items?Recursive=true&IncludeItemTypes=Movie,Episode&SortBy=DateCreated&SortOrder=Descending"
                         "&Limit=300&Fields=MediaSources,DateCreated")["Items"]
        wanted = []
        for item in items:
            added = datetime.strptime(item["DateCreated"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
            entry = known.get(item["Id"], {})
            target = embedded_text_subtitle(item)
            paths = [source.get("Path") or "" for source in item.get("MediaSources") or []]
            if now - added <= window and target and not entry.get("done") and entry.get("tries", 0) < tries \
                    and not any((os.readlink(path) if os.path.islink(path) else path).startswith(debrid)
                                for path in paths):
                wanted.append((item["Id"], added, target))
        if not wanted:
            return 0

        def run():
            try:
                done = 0
                for item, added, (source, index) in wanted:
                    if watching(jellyfin):
                        break
                    try:
                        fetch(item, source, index)
                        result = {"done": True}
                        done += 1
                    except OSError as error:
                        print(f"subtitles ahead: {item} failed ({scan_error(error)})", flush=True)
                        result = {"tries": known.get(item, {}).get("tries", 0) + 1}
                    with state.lock:
                        state.data["subtitleCache"][item] = {"added": added, **result}
                        state.save()
                print(f"subtitles ahead: {done} of {len(wanted)} new files ready", flush=True)
            except OSError as error:
                print(f"subtitles ahead: stopped ({scan_error(error)}); will retry later", flush=True)
            finally:
                SUBTITLE_CACHE.release()
        spawn(run)
        started = True
        return len(wanted)
    finally:
        if not started:
            SUBTITLE_CACHE.release()


# Which Spanish a track is, as the Torznab adapter reads its title; "Castellano (explicit)" reads a
# release name the same way.
CASTILIAN_TRACK = re.compile(r"castellan|castilian|europe|espa[ñn]a\b|\bspain\b|\bes[-_]es\b", re.I)
LATINO_TRACK = re.compile(r"latin|\blatam\b|\b419\b|m[eé]xic|hispanoam", re.I)
SAYS_CASTILIAN = re.compile(r"castellano|\[cap\.\d{3,4}", re.I)
SPANISH_TRACK = {"spa", "es", "esp"}
NO_LANGUAGE = {"", "und", "unknown"}
TRACK_FIELDS = ("Latino only", "Spanish, which one isn't said", "No language tag")
TRACK_LIBRARIES = ("movies", "series")  # Not Anime, where either Spanish is welcome, nor Galego.


def track_verdict(streams, named_castilian=False):
    """Which of TRACK_FIELDS a file's audio falls in; None if it says Castilian or has no Spanish."""
    audio = [s for s in streams if s.get("Type") == "Audio"]
    titles = [s.get("Title") or "" for s in audio if (s.get("Language") or "").lower() in SPANISH_TRACK]
    if any(CASTILIAN_TRACK.search(title) for title in titles):
        return None
    if titles and all(LATINO_TRACK.search(title) for title in titles):
        return TRACK_FIELDS[0]
    if named_castilian:
        return None
    if titles:
        return TRACK_FIELDS[1]
    return TRACK_FIELDS[2] if any((s.get("Language") or "").lower() in NO_LANGUAGE for s in audio) else None


def library_tracks(jellyfin, page=500):
    """Every Movies and Series item with its tracks: Jellyfin has read them all, titles included,
    so nothing touches the debrid mount."""
    for library in jellyfin("Library/VirtualFolders"):
        if media_folder(library) not in TRACK_LIBRARIES:
            continue
        start = 0
        while True:
            items = jellyfin(f"Items?ParentId={library['ItemId']}&Recursive=true&IncludeItemTypes=Episode,Movie"
                             f"&Fields=MediaStreams,Path&StartIndex={start}&Limit={page}")["Items"]
            yield from items
            if len(items) < page:
                break
            start += page


def castilian_files(calls):
    """Names of the library files imported from a release that says Castellano. From the import
    history: a file renamed on import keeps no trace of its release, least of all from a pack."""
    names = set()
    for call in calls.values():
        for record in call(f"history/since?date=2000-01-01T00:00:00Z&eventType={IMPORTED}") or []:
            data = record.get("data") or {}
            if SAYS_CASTILIAN.search(f"{record.get('sourceTitle')} {data.get('droppedPath')}"):
                names.add(os.path.basename(data.get("importedPath") or ""))
    return names


def latino_tick(state, jellyfin, calls, files, now, interval=86400, retry=7 * 86400, report_after=4):
    """Once a day, search for a Castilian copy of files in the Spanish profile whose Spanish tracks
    all say Latino. The file tags can't tell (both are "spa") and a release name can hide it, so the
    audio checks pass these: only the track titles show them. By episode: a season search finds
    packs only, and Rick and Morty's Castilian copies are single episodes. Weekly per file, and
    after report_after searches the Library check names what still has none. Spanish only.
    """
    if not SPANISH:
        return 0
    with state.lock:
        latino = state.data.setdefault("latino", {"due": 0, "jobs": {}})
        if now < latino["due"]:
            return 0
        latino["due"] = now + 3600  # A failed read retries in an hour, not every scan.
        state.save()
    told = castilian_files(calls)
    counts = collections.Counter()
    found = set()
    for item in library_tracks(jellyfin):
        name = os.path.basename(item.get("Path") or "")
        field = track_verdict(item.get("MediaStreams") or [], name in told)
        counts[field] += 1
        if field == TRACK_FIELDS[0]:
            found.add(name)
    entries = {os.path.basename(entry["file"].get("path") or ""): (kind, entry) for kind, kind_files in files.items()
               for entry in kind_files if entry["profile"] == SPANISH_PROFILE}
    due = collections.defaultdict(list)
    with state.lock:
        jobs = latino["jobs"]
        for name in set(jobs) - found:
            del jobs[name]  # Replaced, or no longer followed.
        for name in sorted(found & set(entries)):
            kind, entry = entries[name]
            job = jobs.setdefault(name, {"label": entry["label"], "searches": 0, "due": 0})
            if job["due"] <= now and job["searches"] < report_after:
                due[kind, entry["id"]].append((name, entry))
        latino["unsaid"] = [counts[TRACK_FIELDS[1]], counts[TRACK_FIELDS[2]]]
        latino["due"] = now + interval
        state.save()
    searched = 0
    for (kind, ident), group in due.items():
        call = calls[kind]
        if search_backlog(call):
            continue
        if kind == "radarr":
            command = {"name": "MoviesSearch", "movieIds": [group[0][1]["id"]]}
        else:
            entry = group[0][1]
            ids = {e["file"]["id"] for _, e in group}
            episodes = call(f"episode?seriesId={entry['seriesId']}&seasonNumber={entry['season']}")
            command = {"name": "EpisodeSearch",
                       "episodeIds": [e["id"] for e in episodes if e.get("episodeFileId") in ids]}
        response = call("command", command)
        with state.lock:
            for name, _ in group:
                jobs[name].update(searches=jobs[name]["searches"] + 1, due=now + retry)
            state.save()
        searched += 1
        print(f"latino search: {kind} {group[0][1]['label']}, {len(group)} files, command={response['id']}", flush=True)
    return searched


SUBTITLE_LIMITED = "opensubtitlescom"  # About 20 downloads a day, and nothing else finds these.


def bazarr_api(path, form=None, method=None):
    request = urllib.request.Request("http://bazarr:6767/api/" + path, method=method,
                                     data=urllib.parse.urlencode(form).encode() if form else None,
                                     headers={"X-API-KEY": os.environ["BAZARR_API_KEY"]})
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def subtitle_tick(state, bazarr, now, rest=20 * 3600):
    """Spend OpenSubtitles' daily downloads on series first, before Bazarr's own search reaches the
    anime on its wanted list, much of it dubbed. When the limit clears, search one show per scan,
    smallest gap first so shows get finished. Hitting the limit ends the round; the next starts when
    it clears. A round that gets through every show rests, and Bazarr has what's left."""
    with state.lock:
        round_ = state.data.setdefault("subtitles", {})
        if now < round_.get("due", 0):
            return None
    provider = next((p for p in bazarr("providers")["data"] if p.get("name") == SUBTITLE_LIMITED), {})
    if provider.get("status") != "Good":
        with state.lock:
            round_.pop("queue", None)
            state.save()
        return None
    if any(job.get("status") in ("pending", "running") and "Synced" not in job.get("job_name", "")
           for job in bazarr("system/jobs")["data"]):
        return None
    queue = round_.get("queue")
    if queue is None:
        shows = [s for s in bazarr("series?start=0&length=-1")["data"]
                 if s.get("episodeMissingCount") and "anime" not in (s.get("tags") or [])]
        queue = [{"id": s["sonarrSeriesId"], "title": s.get("title", "?")}
                 for s in sorted(shows, key=lambda s: s["episodeMissingCount"])]
    show = queue.pop(0) if queue else None
    if show:
        bazarr("series", {"seriesid": show["id"], "action": "search-missing"}, "PATCH")
        print(f"subtitles: searching {show['title']}, {len(queue)} shows left this round", flush=True)
    with state.lock:
        round_["queue"] = queue
        if not queue:
            round_.pop("queue")
            round_["due"] = now + rest
        state.save()
    return show


def duplicate_tick(state, kind, records, notify):
    """Tell the phone once per show (or film) when a later grab covers an episode already queued
    and is no better: what the old search loop did. A later grab with a higher resolution, or the
    same resolution and a higher score, is Sonarr/Radarr upgrading, as with a season pack (or a 4K
    one) after single episodes. Per-season entries Decypharr splits from one pack have no grab
    date and don't count."""
    field, owner_field = ("episodeId", "seriesId") if kind == "sonarr" else ("movieId", "movieId")
    grabs, titles, owners = {}, {}, {}
    for record in records:
        if record.get("added") and record.get("downloadId") and record.get(field):
            resolution = ((record.get("quality") or {}).get("quality") or {}).get("resolution") or 0
            grabs.setdefault(record[field], {})[record["downloadId"]] = (
                record["added"], (resolution, record.get("customFormatScore") or 0))
            titles[record["downloadId"]] = record.get("title", "?")
            owners[record["downloadId"]] = record.get(owner_field)
    flagged = {}
    for by_download in grabs.values():
        best, earlier = None, []
        for download, (_, score) in sorted(by_download.items(), key=lambda item: item[1]):
            if best is not None and score <= best:
                flagged.setdefault(owners[download], set()).update(earlier + [download])
            best = score if best is None else max(best, score)
            earlier.append(download)
    # One key per show (or film): new grabs for a show already reported don't alert again.
    groups = {f"{kind}:{owner}": sorted(ids) for owner, ids in flagged.items()}
    with state.lock:
        known = state.data.setdefault("duplicateAlerts", {})
        for key in [k for k in known if k.startswith(kind + ":") and k not in groups]:
            del known[key]  # Resolved; alert again if it comes back.
        new = sorted(key for key in groups if key not in known)
    if not new:
        return
    app = kind.capitalize()
    try:
        notify({"title": f"{app} is downloading the same thing twice",
                "message": "Two downloads cover the same episodes. Remove the worse one in the queue (tap):\n"
                           + "\n".join(f"- {titles[i]}" for key in new for i in groups[key]),
                "priority": 3, "tags": ["warning"], "click": agent_api.link(kind, "/activity/queue")})
    except Exception as error:
        print(f"duplicate alert: {kind} failed ({scan_error(error)}); will retry later", flush=True)
        return
    with state.lock:
        for key in new:
            state.data["duplicateAlerts"][key] = time.time()
        state.save()


def worker(state):
    while True:
        files, calls = {}, {}
        for kind, port in (("sonarr", 8989), ("radarr", 7878)):
            key = os.environ.get(kind.upper() + "_API_KEY")
            if not key:
                continue
            try:
                base = f"http://{kind}:{port}"
                call = lambda path, body=None, method=None, base=base, key=key: api(base, key, path, body, method)
                calls[kind] = call
                if kind == "radarr":
                    import_tick(state, call, time.time())
                    anime_film_tick(call)
                else:
                    pack_import_tick(state, call, time.time())
                    folder_import_tick(state, call, time.time())
                    refused_spanish_tick(state, call, time.time())
                    dropped_pack_tick(state, call, time.time())
                    if SKIP_FILLER:
                        filler_tick(state, call, time.time())
                    if os.environ.get("SEERR_API_KEY"):
                        try:
                            full_request_tick(state, call, time.time(), seerr_api)
                        except OSError as error:  # Seerr down: Sonarr's scan goes on.
                            print(f"full request: skipped ({scan_error(error)})", flush=True)
                stuck_tick(call, time.time(), state=state, kind=kind, paused=bool(debrid.down(state)))
                retry_tick(state, call, kind, time.time(), notify=deliver_alert)
                files[kind] = library(call, kind)
                dub_tick(state, call, kind, files[kind])
                upgrade_tick(state, call, kind, time.time(), notify=deliver_alert, files=files[kind],
                             lookup=spanish_on_offer)
                duplicate_tick(state, kind, agent_api.queue_records(call), agent_api.notify)
            except Exception as error:
                print(f"recovery scan: {kind} failed ({scan_error(error)}); will retry later", flush=True)
                scan_health(state, kind, time.time(), agent_api.notify, error)
            else:
                scan_health(state, kind, time.time(), agent_api.notify)
        # Only with both libraries read, so a failed scan doesn't send half a digest.
        if len(files) == sum(bool(os.environ.get(k + "_API_KEY")) for k in ("SONARR", "RADARR")):
            read_check_tick(state, [e for app in files.values() for e in app], time.time(),
                            paused=bool(debrid.down(state)), outage=lambda start: debrid.down_since(state, start))
            try:
                digest_tick(state, [e for app in files.values() for e in app], time.time(), agent_api.notify,
                            subtitles=(lambda: missing_subtitles(bazarr_api))
                            if os.environ.get("BAZARR_API_KEY") else None,
                            misfiled=lambda: wrong_files(calls["sonarr"]) if "sonarr" in calls else None,
                            unused=unused_torrents)
            except Exception as error:
                print(f"library digest: failed ({scan_error(error)}); will retry later", flush=True)
            try:
                group_tick(state, calls, [e for app in files.values() for e in app], time.time())
            except Exception as error:
                print(f"release groups: failed ({scan_error(error)}); will retry later", flush=True)
            if os.environ.get("JELLYFIN_API_KEY"):
                try:
                    title_tick(state, jellyfin_api, time.time())
                except OSError as error:
                    print(f"titles: failed ({scan_error(error)}); will retry later", flush=True)
                try:
                    first_scan_tick(state, jellyfin_api, [e for app in files.values() for e in app], time.time())
                except OSError as error:
                    print(f"first scan: failed ({scan_error(error)}); will retry later", flush=True)
                try:
                    subtitle_cache_tick(state, jellyfin_api, time.time(), paused=bool(debrid.down(state)))
                except OSError as error:
                    print(f"subtitles ahead: failed ({scan_error(error)}); will retry later", flush=True)
                try:
                    latino_tick(state, jellyfin_api, calls, files, time.time())
                except OSError as error:
                    print(f"latino search: failed ({scan_error(error)}); will retry later", flush=True)
            if os.environ.get("BAZARR_API_KEY"):
                try:
                    subtitle_tick(state, bazarr_api, time.time())
                except OSError as error:
                    print(f"subtitles: failed ({scan_error(error)}); will retry later", flush=True)
            daily = []
            try:
                new_media_tick(state, calls, time.time(), daily.append)
            except Exception as error:
                print(f"new media: failed ({scan_error(error)}); will retry later", flush=True)
            try:
                fixed_tick(state, time.time(), daily.append)
            except Exception as error:
                print(f"fixed by itself: failed ({scan_error(error)}); will retry later", flush=True)
            if daily:
                try:
                    agent_api.notify(library_message(daily), os.environ.get("NTFY_MEDIA_TOPIC") or "homeserver-media")
                except Exception as error:
                    print(f"library message: not sent ({scan_error(error)})", flush=True)
        # Searches are budgeted per scan and delayed per item, so scanning often only means a new
        # request is picked up sooner. Seerr's webhook wakes the scan; until the requested show
        # reaches Sonarr, it looks again every 30 seconds.
        wake.wait(30 if rush_pending(state, time.time()) else 300)
        wake.clear()


def rss_mb(status="/proc/self/status"):
    """Resident memory in MB (0 where /proc can't tell)."""
    try:
        return next(int(line.split()[1]) // 1024 for line in open(status) if line.startswith("VmRSS:"))
    except (OSError, StopIteration, ValueError):
        return 0


def memory_report(rss, frames, names):
    """What every thread is doing, from this file's functions only: "worker > pack_import_tick > …"."""
    here = os.path.abspath(__file__)
    lines = [f"memory: {rss} MB, {len(frames)} threads"]
    for ident, frame in frames.items():
        chain = []
        while frame:
            if os.path.abspath(frame.f_code.co_filename) == here or frame.f_code.co_filename.endswith("agent.py"):
                chain.append(frame.f_code.co_name)
            frame = frame.f_back
        lines.append(f"  {names.get(ident, ident)}: {' > '.join(reversed(chain)) or '(waiting)'}")
    return lines


def memory_watch(limit=400, interval=5, quiet=3600):
    """Log what runs when memory passes limit MB, at most once per quiet seconds. Without it, when the
    service runs out of its memory limit (giant packs can do it), nothing says which step
    held the memory."""
    reported = 0
    while True:
        rss = rss_mb()
        if rss >= limit and time.time() - reported >= quiet:
            reported = time.time()
            names = {t.ident: t.name for t in threading.enumerate()}
            print("\n".join(memory_report(rss, sys._current_frames(), names)), flush=True)
        time.sleep(interval)


def downgrade_guard(body, content_type):
    """The reason to refuse an add Sonarr or Radarr sends, or None (also when it can't answer, and
    for any language but Spanish: the dub it keeps is a Spanish one)."""
    if not SPANISH:
        return None
    category, names = request_releases(body, content_type)
    port, check = {"sonarr": (8989, downgrade), "radarr": (7878, film_downgrade)}.get(category, (None, None))
    key = os.environ.get(category.upper() + "_API_KEY")
    if not key or not check:
        return None
    call = lambda path: api(f"http://{category}:{port}", key, path)
    try:
        return next(filter(None, (check(call, name) for name in names)), None)
    except Exception as error:
        print(f"downgrade guard: skipped ({scan_error(error)})", flush=True)
        return None


def finished_check(state):
    """What the proxy runs on the download client's list of torrents, before Sonarr sees it."""
    key = os.environ.get("SONARR_API_KEY")

    def check(data):
        if not key:
            return
        try:
            pack_check(state, lambda path: api("http://sonarr:8989", key, path), json.loads(data), time.time())
        except Exception as error:
            print(f"recovery extras: skipped ({scan_error(error)})", flush=True)
    return check


def handler(state, upstream, agent=None, guard=None, finished=None):
    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, body, headers=None):
            self.send_response(status)
            for key, value in (headers or {}).items():
                if key.lower() not in {"connection", "transfer-encoding", "content-length", "server", "date"}:
                    self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def proxy(self):
            path = urllib.parse.urlsplit(self.path).path
            # Digits only: a negative length would make read() wait until the client hangs up.
            length = self.headers.get("Content-Length") or "0"
            if not (length.isascii() and length.isdigit()):
                self.close_connection = True
                return self.reply(400, b"Bad Content-Length")
            length = int(length)
            if path == "/health" and self.command == "GET":
                return self.reply(200, b"ok")
            if path == "/status" and self.command == "GET":
                with state.lock:
                    result = {"permanentHashes": sum(e["permanent"] for e in state.data["hashes"].values()),
                              "temporaryHashes": sum(not e["permanent"] and e["until"] > time.time()
                                                     for e in state.data["hashes"].values()),
                              "retryJobs": len(state.data["jobs"]),
                              "exhaustedJobs": sum(j["attempts"] >= 6 for j in state.data["jobs"].values()),
                              "notificationsEnabled": bool(os.environ.get("RECOVERY_ALERT_WEBHOOK_URL")),
                              "exhaustedItems": [{"key": key, "label": job.get("label", key),
                                                  "attempts": job["attempts"],
                                                  "alertedAt": job.get("alertedAt")}
                                                 for key, job in state.data["jobs"].items()
                                                 if job["attempts"] >= 6]}
                return self.reply(200, json.dumps(result).encode(), {"Content-Type": "application/json"})
            if path == "/spanish" and self.command == "GET":
                return self.reply(200, json.dumps(spanish_report(state, time.time())).encode(),
                                  {"Content-Type": "application/json"})
            if path == "/seerr" and self.command == "POST" and os.environ.get("SEERR_API_KEY"):
                # Seerr sends its own API key as the Authorization header.
                if not hmac.compare_digest(self.headers.get("Authorization", "").encode(), os.environ["SEERR_API_KEY"].encode()):
                    return self.reply(401, b"Unauthorized")
                try:
                    body = json.loads(self.rfile.read(min(length, 65536)) or b"{}") if length else {}
                except ValueError:
                    return self.reply(400, b'{"error": "body must be JSON"}')
                if isinstance(body, dict) and seerr_hook(state, body, time.time()):
                    wake.set()
                return self.reply(200, b'{"ok": true}', {"Content-Type": "application/json"})
            if path.startswith("/agent/") and agent:
                try:
                    body = json.loads(self.rfile.read(min(length, 65536)) or b"{}") if length else {}
                except ValueError:
                    return self.reply(400, b'{"error": "body must be JSON"}')
                query = urllib.parse.urlsplit(self.path).query
                status, payload = agent_api.route(agent, self.command, path, query, body if isinstance(body, dict) else {})
                if self.command == "POST" and status == 200:
                    print(f"agent action: {path} {body.get('app')} ok", flush=True)
                return self.reply(status, json.dumps(payload).encode(), {"Content-Type": "application/json"})
            if not path.startswith("/api/v2/"):
                return self.reply(404, b"Not found")
            if length > 16 * 1024 * 1024:
                return self.reply(413, b"Request too large")
            body = self.rfile.read(length)
            hashes = set()
            adding = path == "/api/v2/torrents/add" and self.command == "POST"
            if adding:
                try:
                    hashes = request_hashes(body, self.headers.get("Content-Type", ""), resolve_torrent_url)
                except RefusedURL as refused:
                    print(f"recovery: refused a torrent link on host {refused}", flush=True)
                    return self.reply(400, f"Torrent link refused: arr-recovery doesn't fetch from {refused}. "
                                           "Add the host to TORRENT_URL_HOSTS to allow it.".encode())
                except (ValueError, UnicodeError, IndexError):
                    return self.reply(400, b"Could not identify torrent")
                except (urllib.error.URLError, TimeoutError, OSError):
                    return self.reply(502, b"Torrent metadata temporarily unavailable")
                if any(state.denied(h) for h in hashes):
                    print("recovery: skipped known rejected/cooling torrent " + ",".join(sorted(hashes)), flush=True)
                    return self.reply(400, REFUSED_BEFORE)
                reason = guard and guard(body, self.headers.get("Content-Type", ""))
                if reason:
                    # Permanent, so Sonarr's next search can't send the same release again.
                    state.record(hashes, "permanent")
                    print(f"downgrade guard: refused {','.join(sorted(hashes))}: {reason}", flush=True)
                    return self.reply(400, REFUSED_DUB)
            headers = {k: v for k, v in self.headers.items()
                       if k.lower() not in {"host", "connection", "content-length"}}
            req = urllib.request.Request(upstream + self.path, data=body if length else None,
                                         headers=headers, method=self.command)
            try:
                with urllib.request.urlopen(req, timeout=120) as response:
                    status, data, response_headers = response.status, response.read(), dict(response.headers)
            except urllib.error.HTTPError as error:
                status, data, response_headers = error.code, error.read(), dict(error.headers)
                error.close()
            except (urllib.error.URLError, TimeoutError, OSError):
                if adding:
                    state.record(hashes, "temporary")
                return self.reply(502, b"Download service temporarily unavailable")
            if adding:
                kind = failure_kind(status, data)
                if kind:
                    state.record(hashes, kind)
                    print(f"recovery handoff: {kind} failure status={status} hashes={','.join(sorted(hashes))}", flush=True)
            if finished and status == 200 and path == "/api/v2/torrents/info":
                finished(data)
            self.reply(status, data, response_headers)

        do_GET = proxy
        do_POST = proxy

        def log_message(self, fmt, *args):
            pass  # Never log credential-bearing query strings or request bodies.

    return Handler


if __name__ == "__main__":
    state = State(os.environ.get("RECOVERY_STATE_FILE", "/state/recovery.json"))
    threading.Thread(target=worker, args=(state,), daemon=True, name="worker").start()
    threading.Thread(target=memory_watch, daemon=True, name="memory").start()
    threading.Thread(target=debrid.watch, args=(state, agent_api.notify, file_readable), daemon=True,
                     name="debrid").start()
    agent = agent_api.Agent(state)
    # Taps on the read-only agent's suggestion buttons, through ntfy.
    threading.Thread(target=agent_api.listen, args=(agent,), daemon=True, name="approvals").start()
    server = ThreadingHTTPServer(("0.0.0.0", 8282), handler(state, "http://decypharr:8282", agent, downgrade_guard,
                                                     finished_check(state)))
    print("arr-recovery listening on :8282", flush=True)
    server.serve_forever()
