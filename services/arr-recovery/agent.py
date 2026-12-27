"""Guarded actions for the troubleshooting agent (services/arr-agent).

The agent has no API keys and no route to the *arrs: this module is its only way in. It can look
at problems, items and interactive-search results, and take the steps a person takes to unstick a
request: search again, grab a release it has just seen, re-queue a stuck download with a
blocklist, or import files the *arr proposed. It can't delete library files, change settings or
touch anything outside the download queue. Every action is counted per item and per day.

In read-only mode (AGENT_MODE) an action is checked the same way but only saved, as a suggestion:
the agent's report on the phone gets a button for it, and a tap carries it out (approvals below).
"""
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

APPS = {"radarr": 7878, "sonarr": 8989}
QUEUE_GRACE = 3600            # arr-recovery and the *arrs get an hour before the agent looks.
STUCK_AFTER = 6 * 3600        # Cached Real-Debrid downloads finish in minutes; hours means stuck.
RELEASE_TTL = 3600            # A grab must use a release listed by /agent/releases this recently.
MAX_ACTIONS_PER_ITEM = 6      # Per item per day.
MAX_ACTIONS_PER_DAY = 40
SUGGESTION_TTL = 24 * 3600    # A button on the phone works for a day; the next check suggests again.
MAX_SUGGESTIONS = 12          # Waiting at once.
PROBLEM_STATES = {"importBlocked", "importFailed", "failedPending", "failed"}
VIDEO = re.compile(r"\.(mkv|mp4|avi|m4v|ts|webm)$", re.I)


class Refused(Exception):
    """The request is outside what the agent may do; the message says why."""


def call(app, path, body=None, method=None):
    if app not in APPS:
        raise Refused("app must be radarr or sonarr")
    key = os.environ.get(app.upper() + "_API_KEY", "")
    request = urllib.request.Request(f"http://{app}:{APPS[app]}/api/v3/{path}",
        data=json.dumps(body).encode() if body is not None else None, method=method,
        headers={"X-Api-Key": key, "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=180) as response:
        data = response.read()
        return json.loads(data) if data else None


def queue_records(call, size=1000, include=""):
    """The whole queue. Sonarr lists a pack once per episode, so a few packs run past one page.
    include adds Sonarr/Radarr's include… options, as "&includeEpisode=true"."""
    records = []
    for page in range(1, 51):
        result = call(f"queue?page={page}&pageSize={size}{include}")
        records.extend(result.get("records", []))
        if page * size >= result.get("totalRecords", 0) or not result.get("records"):
            break
    return records


def age(value, now):
    if not value:
        return 0
    return now - datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def messages(record):
    return [m for s in record.get("statusMessages") or [] for m in [s.get("title", "")] + (s.get("messages") or []) if m]


def queue_problem(app, record, now):
    """Why a queue entry needs attention, or None while it's progressing normally."""
    if age(record.get("added"), now) < QUEUE_GRACE:
        return None
    state = record.get("trackedDownloadState")
    if state in PROBLEM_STATES or record.get("trackedDownloadStatus") in ("warning", "error"):
        return state or record.get("trackedDownloadStatus")
    if record.get("status") in ("failed", "warning"):
        return record["status"]
    if record.get("status") in ("downloading", "queued", "paused", "delay") and age(record.get("added"), now) > STUCK_AFTER:
        return "stuck " + record["status"]
    return None


def problems(state, now=None, call=call):
    """Everything that needs a person (or the agent). Cheap: no searches, no LLM."""
    now = time.time() if now is None else now
    found = []
    for app in APPS:
        if not os.environ.get(app.upper() + "_API_KEY"):
            continue
        downloads = {}
        for record in queue_records(lambda path: call(app, path)):
            reason = queue_problem(app, record, now)
            if not reason:
                continue
            # One problem per download: a stuck pack is one problem, not one per episode.
            key = f"{app}:queue:{record.get('downloadId') or record['id']}"
            if key in downloads:
                problem = downloads[key]
                problem["episodes"] += 1
                if problem["episodeId"] != record.get("episodeId"):
                    problem["episodeId"] = None
                if problem["seasonNumber"] != record.get("seasonNumber"):
                    problem["seasonNumber"] = None
                continue
            downloads[key] = {"key": key, "app": app, "kind": "queue", "reason": reason,
                              "label": record.get("title", "?"), "queueId": record["id"],
                              "movieId": record.get("movieId"), "seriesId": record.get("seriesId"),
                              "episodeId": record.get("episodeId"), "seasonNumber": record.get("seasonNumber"),
                              "episodes": 1, "messages": messages(record)[:6], "added": record.get("added")}
        found.extend(downloads.values())
        for check in call(app, "health"):
            if check.get("type") == "error" or check.get("source") in (
                    "DownloadClientCheck", "IndexerStatusCheck", "IndexerSearchCheck",
                    "RootFolderCheck", "ImportMechanismCheck"):
                found.append({"key": f"{app}:health:{check.get('source')}", "app": app, "kind": "health",
                              "reason": check.get("type"), "label": check.get("message", "")})
    with state.lock:
        for key, job in state.data["jobs"].items():
            if job["attempts"] >= 6:
                app, ident = key.split(":", 1)
                found.append({"key": f"{app}:missing:{ident}", "app": app, "kind": "missing",
                              "reason": f"{job['attempts']} automatic searches found nothing usable",
                              "label": job.get("label", key),
                              ("movieId" if app == "radarr" else "episodeId"): int(ident)})
    return found


class Agent:
    """Holds the action budget and the releases the agent has seen."""

    def __init__(self, state, call=call, clock=time.time):
        self.state, self.call, self.clock = state, call, clock
        self.releases = {}
        self.lock = threading.Lock()

    # --- budget -----------------------------------------------------------------------------

    def spend(self, item):
        now = self.clock()
        with self.state.lock:
            log = self.state.data.setdefault("agentActions", [])
            log[:] = [a for a in log if a["at"] > now - 86400]
            if len(log) >= MAX_ACTIONS_PER_DAY:
                raise Refused(f"daily limit of {MAX_ACTIONS_PER_DAY} actions reached; leave the rest for the person")
            if sum(a["item"] == item for a in log) >= MAX_ACTIONS_PER_ITEM:
                raise Refused(f"{MAX_ACTIONS_PER_ITEM} actions on {item} today already; report it instead")
            log.append({"item": item, "at": now})
            self.state.save()

    # --- reading ----------------------------------------------------------------------------

    def item(self, app, movie_id=None, series_id=None, episode_id=None):
        if app == "radarr" and movie_id:
            movie = self.call(app, f"movie/{int(movie_id)}")
            history = self.call(app, f"history/movie?movieId={int(movie_id)}")
            fields = ("id", "title", "year", "monitored", "hasFile", "isAvailable", "qualityProfileId",
                      "originalLanguage", "tmdbId", "imdbId", "tags")
            return {"movie": {k: movie.get(k) for k in fields}, "history": [slim_history(h) for h in history[:15]]}
        if app == "sonarr" and (series_id or episode_id):
            episode = self.call(app, f"episode/{int(episode_id)}") if episode_id else None
            series_id = int(series_id or episode["seriesId"])
            series = self.call(app, f"series/{series_id}")
            history = self.call(app, f"history/series?seriesId={series_id}")
            fields = ("id", "title", "year", "seriesType", "monitored", "qualityProfileId", "tags",
                      "originalLanguage", "tvdbId", "imdbId")
            result = {"series": {k: series.get(k) for k in fields},
                      "seasons": [{"seasonNumber": s["seasonNumber"], "monitored": s.get("monitored"),
                                   **{k: s.get("statistics", {}).get(k) for k in ("episodeFileCount", "episodeCount", "totalEpisodeCount")}}
                                  for s in series.get("seasons", [])],
                      "history": [slim_history(h) for h in history[:15]]}
            if episode:
                result["episode"] = {k: episode.get(k) for k in ("id", "seasonNumber", "episodeNumber",
                                     "absoluteEpisodeNumber", "title", "airDateUtc", "monitored", "hasFile")}
            return result
        raise Refused("give radarr + movieId, or sonarr + seriesId/episodeId")

    def search_releases(self, app, movie_id=None, episode_id=None, series_id=None, season=None):
        """Interactive search, as in the *arr UI: every release with its score and rejections."""
        params = {"app": app, "movie_id": movie_id, "episode_id": episode_id, "series_id": series_id, "season": season}
        if app == "radarr" and movie_id:
            query, target = f"release?movieId={int(movie_id)}", f"radarr:{int(movie_id)}"
        elif app == "sonarr" and episode_id:
            query, target = f"release?episodeId={int(episode_id)}", f"sonarr:episode:{int(episode_id)}"
        elif app == "sonarr" and series_id and season is not None:
            query = f"release?seriesId={int(series_id)}&seasonNumber={int(season)}"
            target = f"sonarr:series:{int(series_id)}"
        else:
            raise Refused("give radarr + movieId, or sonarr + episodeId, or sonarr + seriesId + seasonNumber")
        results = self.call(app, query)
        now = self.clock()
        with self.lock:
            self.releases = {g: r for g, r in self.releases.items() if r["at"] > now - RELEASE_TTL}
            for r in results:
                self.releases[r["guid"]] = {"app": app, "indexerId": r.get("indexerId"), "target": target,
                                            "title": r.get("title", ""), "params": params, "at": now}
        results.sort(key=lambda r: (not r.get("approved"), -(r.get("customFormatScore") or 0)))
        return [{"guid": r["guid"], "indexerId": r.get("indexerId"), "title": r.get("title"),
                 "indexer": r.get("indexer"), "approved": r.get("approved"),
                 "quality": r.get("quality", {}).get("quality", {}).get("name"),
                 "languages": [l.get("name") for l in r.get("languages") or []],
                 "customFormatScore": r.get("customFormatScore"),
                 "customFormats": [c.get("name") for c in r.get("customFormats") or []],
                 "sizeGB": round((r.get("size") or 0) / 1024 ** 3, 2), "seeders": r.get("seeders"),
                 "fullSeason": r.get("fullSeason"), "rejections": r.get("rejections") or []}
                for r in results[:40]]

    # --- acting -----------------------------------------------------------------------------

    # Each action takes dry: check everything, but return what it would do instead of doing it.

    def grab(self, app, guid, indexer_id, dry=False):
        with self.lock:
            seen = self.releases.get(guid)
        if not seen or seen["app"] != app or seen["at"] < self.clock() - RELEASE_TTL:
            raise Refused("grab only releases listed by `arr releases` in the last hour")
        if seen["indexerId"] != indexer_id:
            raise Refused("indexerId doesn't match the listed release")
        self.released(**seen["params"])
        if dry:
            return "Grab " + short(seen["title"])
        self.spend(seen["target"])
        self.call(app, "release", {"guid": guid, "indexerId": indexer_id})
        return {"grabbed": guid}

    def search(self, app, movie_id=None, episode_ids=None, series_id=None, season=None, dry=False):
        if app == "radarr" and movie_id:
            item, command = f"radarr:{int(movie_id)}", {"name": "MoviesSearch", "movieIds": [int(movie_id)]}
        elif app == "sonarr" and episode_ids:
            ids = [int(i) for i in episode_ids][:50]
            item, command = f"sonarr:episode:{ids[0]}", {"name": "EpisodeSearch", "episodeIds": ids}
        elif app == "sonarr" and series_id and season is not None:
            item = f"sonarr:series:{int(series_id)}"
            command = {"name": "SeasonSearch", "seriesId": int(series_id), "seasonNumber": int(season)}
        else:
            raise Refused("give radarr + movieId, or sonarr + episodeIds, or sonarr + seriesId + seasonNumber")
        self.released(app, movie_id, episode_ids and episode_ids[0], series_id, season)
        if dry:
            return "Search " + self.name(app, movie_id, episode_ids, series_id, season)
        self.spend(item)
        return {"command": self.call(app, "command", command)["id"]}

    def released(self, app, movie_id=None, episode_id=None, series_id=None, season=None):
        """Refuse a search or grab for what isn't out yet. Searches the agent starts are explicit, so
        Radarr/Sonarr skip their availability rule, and before a release they find only knock-offs
        with the same name ("La Odisea (2026) (The Asylum)" for Nolan's The Odyssey)."""
        now = self.clock()
        if app == "radarr" and movie_id:
            movie = self.call(app, f"movie/{int(movie_id)}")
            if not movie.get("isAvailable"):
                dates = [d[:10] for d in (movie.get("digitalRelease"), movie.get("physicalRelease")) if d]
                raise Refused(f"{movie.get('title')} isn't released yet{' (out ' + min(dates) + ')' if dates else ''}: "
                              "anything found now is a fake or a knock-off. Nothing to do until then")
        elif app == "sonarr" and episode_id:
            episode = self.call(app, f"episode/{int(episode_id)}")
            if not episode.get("airDateUtc") or age(episode["airDateUtc"], now) < 0:
                raise Refused("that episode hasn't aired yet: anything found now is a fake. Nothing to do until then")
        elif app == "sonarr" and series_id and season is not None:
            episodes = self.call(app, f"episode?seriesId={int(series_id)}&seasonNumber={int(season)}")
            if not any(e.get("airDateUtc") and age(e["airDateUtc"], now) >= 0 for e in episodes):
                raise Refused("no episode of that season has aired yet: nothing to do until then")

    def name(self, app, movie_id=None, episode_ids=None, series_id=None, season=None):
        """What a search is for, as a button says it: "Dune (2021)", "Bleach S17E43", "Bleach S17"."""
        if app == "radarr":
            movie = self.call(app, f"movie/{int(movie_id)}")
            return f"{movie.get('title', '?')} ({movie.get('year', '?')})"
        if episode_ids:
            episode = self.call(app, f"episode/{int(episode_ids[0])}")
            series_id, season = episode["seriesId"], episode["seasonNumber"]
            more = f" +{len(episode_ids) - 1}" if len(episode_ids) > 1 else ""
            tail = f"S{season:02d}E{episode['episodeNumber']:02d}{more}"
        else:
            tail = f"S{int(season):02d}"
        return f"{self.call(app, f'series/{int(series_id)}').get('title', '?')} {tail}"

    def queue_record(self, app, queue_id):
        records = queue_records(lambda path: self.call(app, path))
        record = next((r for r in records if r["id"] == int(queue_id)), None)
        if not record:
            raise Refused(f"queue item {queue_id} isn't in the {app} queue (already gone?)")
        return record

    def requeue(self, app, queue_id, dry=False):
        """Drop a stuck or failed download, blocklist that release and let the *arr search again."""
        record = self.queue_record(app, queue_id)
        if not queue_problem(app, record, self.clock()):
            raise Refused("that download is progressing normally; only stuck or failed ones can be re-queued")
        if dry:
            return "Re-queue " + short(record.get("title", "?"))
        self.spend(f"{app}:queue:{record.get('downloadId') or record['id']}")
        self.call(app, f"queue/{int(queue_id)}?removeFromClient=true&blocklist=true&skipRedownload=false",
                  method="DELETE")
        return {"removed": record.get("title"), "blocklisted": True, "searchingAgain": True}

    def import_files(self, app, queue_id, files, dry=False):
        """Import files the *arr itself proposed for this download, mapped to this item only."""
        record = self.queue_record(app, queue_id)
        if record.get("status") != "completed":
            raise Refused("only finished downloads can be imported")
        download_id = record.get("downloadId")
        proposals = {p["path"]: p for p in self.call(app, f"manualimport?downloadId={download_id}&filterExistingFiles=false")}
        grab = next((h for h in self.call(app, f"history?downloadId={download_id}&eventType=1").get("records", [])), {})
        if not files:
            raise Refused("list the files to import")
        chosen = []
        for f in files:
            proposal = proposals.get(f.get("path"))
            if not proposal or not VIDEO.search(f["path"]):
                raise Refused(f"{f.get('path')} isn't a video the {app} proposed for this download")
            entry = {"path": f["path"], "downloadId": download_id, "indexerFlags": 0,
                     "quality": proposal.get("quality") or grab.get("quality"),
                     "languages": proposal.get("languages") or grab.get("languages"),
                     "releaseGroup": proposal.get("releaseGroup")}
            if app == "radarr":
                if int(f.get("movieId", 0)) != record.get("movieId"):
                    raise Refused("files can only be imported to the movie this download was grabbed for")
                entry["movieId"] = record["movieId"]
            else:
                episode_ids = [int(i) for i in f.get("episodeIds") or []]
                if not episode_ids:
                    raise Refused("each file needs episodeIds")
                episodes = {e["id"] for e in self.call(app, f"episode?seriesId={record['seriesId']}")}
                if not set(episode_ids) <= episodes:
                    raise Refused("episodeIds must belong to the series this download was grabbed for")
                entry.update(seriesId=record["seriesId"], episodeIds=episode_ids,
                             releaseType=proposal.get("releaseType", "singleEpisode"))
            chosen.append(entry)
        if dry:
            return "Import " + short(record.get("title", "?"))
        self.spend(f"{app}:queue:{download_id}")
        command = self.call(app, "command", {"name": "ManualImport", "importMode": "move", "files": chosen})
        return {"command": command["id"], "files": len(chosen)}


    # --- suggestions (read-only mode) -----------------------------------------------------------

    def suggest(self, path, body, label):
        """Save an action the agent would take, for the owner to approve with a tap. The code in the
        button is the only way to carry it out, once, within SUGGESTION_TTL."""
        if path == "/agent/grab":
            # Kept for the approval: by then the *arr has forgotten the listing, so it's redone.
            with self.lock:
                body = {**body, "listing": self.releases[body["guid"]]["params"]}
        now = self.clock()
        with self.state.lock:
            waiting = self.state.data.setdefault("suggestions", {})
            for code in [c for c, s in waiting.items() if s["at"] < now - SUGGESTION_TTL]:
                del waiting[code]
            same = next((c for c, s in waiting.items() if not s["done"] and (s["path"], s["body"]) == (path, body)), None)
            if not same:
                if sum(not s["done"] for s in waiting.values()) >= MAX_SUGGESTIONS:
                    raise Refused(f"{MAX_SUGGESTIONS} suggestions are already waiting for the owner; report the rest")
                same = secrets.token_urlsafe(12)
                waiting[same] = {"path": path, "body": body, "label": label[:40], "at": now, "done": None}
            else:
                waiting[same]["at"] = now
            self.state.save()
        return {"suggested": label, "note": "Read-only mode: not done. Saved as a suggestion; your report "
                                            "gets a button for it, so the owner can approve it with one tap."}

    def suggestions_since(self, since):
        with self.state.lock:
            waiting = self.state.data.get("suggestions", {})
            return [(c, s["label"]) for c, s in sorted(waiting.items(), key=lambda i: i[1]["at"])
                    if not s["done"] and s["at"] >= since]

    def approve(self, code):
        """Carry out a suggestion whose button was tapped. Returns (title, message) for the phone, or
        None for a code that's unknown or already used (a repeated tap, or someone guessing)."""
        now = self.clock()
        with self.state.lock:
            s = self.state.data.get("suggestions", {}).get(code)
            if not s or s["done"]:
                return None
            s["done"] = now
            self.state.save()
        if s["at"] < now - SUGGESTION_TTL:
            return f"Expired: {s['label']}", "That button was over a day old. The next check suggests again."
        try:
            if s["path"] == "/agent/grab":
                listing = self.search_releases(**s["body"]["listing"])
                if not any(r["guid"] == s["body"]["guid"] for r in listing):
                    raise Refused("that release isn't offered any more; the next check looks again")
            act(self, s["path"], s["body"])
        except Refused as error:
            return f"Not done: {s['label']}", str(error)
        except urllib.error.HTTPError as error:
            return f"Not done: {s['label']}", arr_refusal(error)
        except (urllib.error.URLError, TimeoutError, OSError, KeyError, TypeError, ValueError) as error:
            return f"Not done: {s['label']}", f"The *arr couldn't be reached ({type(error).__name__})."
        print(f"agent suggestion approved: {s['path']} {s['body'].get('app')}", flush=True)
        return f"Done: {s['label']}", "Approved from the phone."


DEBRID_NAMES = {"torbox": "TorBox", "realdebrid": "Real-Debrid"}


def arr_refusal(error):
    """The phone's reason for an *arr error. On a grab, Sonarr only says it couldn't reach
    qBittorrent; Decypharr's answer inside it names each debrid's refusal."""
    try:
        body = error.read()[:8000].decode(errors="replace")
    except OSError:
        body = ""
    finally:
        error.close()
    try:
        answer = json.loads(body)
        body = f"{answer.get('message', '')}\n{answer.get('description', '')}"
    except (ValueError, AttributeError):
        pass
    refused = list(dict.fromkeys(f"{DEBRID_NAMES[name]} {status}" for name, status
                                 in re.findall(r"(torbox|realdebrid) API error: Status: (\d+)", body)))
    if refused:
        return f"Refused by {' and '.join(refused)}: probably not cached any more. The next check looks again."
    return f"{error.code} from the *arr."


def listen(agent, topic=None):
    """Follow the approvals topic on ntfy, where a button's tap posts its code, and carry out each
    one. Remembers the last message, so a restart neither misses taps nor repeats them."""
    url = os.environ.get("NTFY_URL", "")
    topic = topic or os.environ.get("NTFY_APPROVE_TOPIC", "homeserver-approve")
    while url:
        with agent.state.lock:
            since = agent.state.data.get("approvalsSince") or "1h"
        try:
            with urllib.request.urlopen(f"{url}/{topic}/json?since={since}", timeout=120) as stream:
                for line in stream:
                    event = json.loads(line)
                    if event.get("event") != "message":
                        continue
                    for code in str(event.get("message", "")).split()[:MAX_SUGGESTIONS]:
                        said = agent.approve(code)
                        if said:
                            notify({"title": said[0], "message": said[1], "group": "agents",
                                    "tags": ["white_check_mark" if said[0].startswith("Done") else "warning"]})
                    with agent.state.lock:
                        agent.state.data["approvalsSince"] = event["id"]
                        agent.state.save()
        except (OSError, ValueError, KeyError) as error:
            print(f"approvals: ntfy stream ended ({type(error).__name__}); reconnecting", flush=True)
        time.sleep(10)


def short(title):
    """A release name for a button: "[Group] Show.Name.S06.1080p.WEB…" -> "Show Name S06"."""
    title = re.sub(r"^\s*(\[[^]]*\]\s*)+", "", title)
    if " " not in title:
        title = title.replace(".", " ")
    title = re.split(r"\s(?=(?:\d{3,4}p|2160|4K|WEB|BluRay|HDTV|REMUX|COMPLETE|MULTi|DUAL|x26[45])\b)", title,
                     maxsplit=1, flags=re.I)[0]
    return title.strip(" .-[](")[:32] or "?"


# The phone's groups, each its own ntfy topic (scripts/ntfy.py has the same for the host scripts).
GROUPS = {"problems": ("NTFY_TOPIC", "homeserver"), "todo": ("NTFY_TODO_TOPIC", "homeserver-todo"),
          "log": ("NTFY_LOG_TOPIC", "homeserver-log"),
          "media": ("NTFY_MEDIA_TOPIC", "homeserver-media"), "agents": ("NTFY_AGENTS_TOPIC", "homeserver-agents")}
# Where a tap may open: the tailnet's services, the providers and GitHub.
CLICK_HOSTS = ("status.torbox.app", "status.real-debrid.com", "real-debrid.com", "torbox.app", "github.com")


def markdown(text):
    """The body as the ntfy app's Markdown, each line break kept (scripts/ntfy.py has the same)."""
    out = []
    for line in text.split("\n"):
        item = line.lstrip().startswith(("- ", "* "))
        if line.strip() and not item and out and out[-1].lstrip().startswith(("- ", "* ")):
            out.append("")  # a line after a list would join its last item
        out.append(line.rstrip() + "  " if line.strip() else "")
    return "\n".join(out).rstrip()


def link(service, path=""):
    """The tailnet address of a service ("sonarr", "/activity/queue"), None without TS_TAILNET."""
    tailnet = os.environ.get("TS_TAILNET")
    return f"https://{service}.{tailnet}{path}" if tailnet else None


def click_allowed(url):
    host = urllib.parse.urlsplit(url).hostname or ""
    tailnet = os.environ.get("TS_TAILNET")
    return url.startswith("https://") and (host in CLICK_HOSTS or bool(tailnet) and host.endswith("." + tailnet))


def buttons(suggestions):
    """ntfy's buttons (three at most) for suggestions: a tap posts the codes to the approvals topic,
    where listen() picks them up. With more than three, the last button approves the rest."""
    url = link("ntfy", "/" + os.environ.get("NTFY_APPROVE_TOPIC", "homeserver-approve"))
    shown = suggestions if len(suggestions) <= 3 else suggestions[:2] + [
        (" ".join(c for c, _ in suggestions[2:]), f"Also the other {len(suggestions) - 2}")]
    return [{"action": "http", "label": label, "url": url, "method": "POST", "body": code, "clear": True}
            for code, label in shown]


def notify(body, topic=None, agent=None):
    """Forward a message to ntfy (the agent network has no route to it otherwise): title, message,
    priority, tags, and optionally group (problems, todo, log, media, agents), click (a tailnet or provider
    address), sequence_id (a later message with the same id replaces it) and suggestions_since (a
    time: the read-only agent's suggestions since then get buttons)."""
    url = os.environ.get("NTFY_URL", "")
    if not url:
        raise Refused("notifications aren't configured (NTFY_URL)")
    key, default = GROUPS.get(body.get("group"), GROUPS["problems"])
    payload = {"topic": topic or os.environ.get(key) or default,
               "title": str(body.get("title", "Homeserver"))[:120],
               "message": markdown(str(body.get("message", ""))[:3900]) or "(empty)", "markdown": True,
               "priority": min(max(int(body.get("priority", 3)), 1), 5),
               "tags": [str(t)[:40] for t in body.get("tags", [])][:5]}
    # The runner's "open the queue": [app, path], as it can't know the tailnet's name.
    linked = body.get("link")
    if isinstance(linked, list) and len(linked) == 2 and linked[0] in ("sonarr", "radarr") \
            and re.fullmatch(r"/[a-z/]*", str(linked[1])):
        body = {**body, "click": link(linked[0], linked[1])}
    if body.get("click") and click_allowed(str(body["click"])):
        payload["click"] = str(body["click"])
    if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", str(body.get("sequence_id") or "")):
        payload["sequence_id"] = body["sequence_id"]
    suggested = agent.suggestions_since(float(body["suggestions_since"])) \
        if agent and body.get("suggestions_since") is not None and link("ntfy") else []
    if suggested:
        payload["actions"] = buttons(suggested)
    request = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
    urllib.request.urlopen(request, timeout=15).close()
    return {"sent": True}


def slim_history(h):
    return {"date": h.get("date"), "event": h.get("eventType"), "release": h.get("sourceTitle"),
            "message": (h.get("data") or {}).get("message"),
            "reason": (h.get("data") or {}).get("reason")}


ACTIONS = ("/agent/grab", "/agent/search", "/agent/requeue", "/agent/import")


def read_only():
    """AGENT_MODE: "read-only" (the default) lets the agent look at problems, items and releases and
    turns its actions into suggestions for the owner; "act" carries them out, within the limits above."""
    return os.environ.get("AGENT_MODE", "read-only") != "act"


def act(agent, path, body, dry=False):
    if path == "/agent/grab":
        return agent.grab(body.get("app"), body.get("guid"), body.get("indexerId"), dry=dry)
    if path == "/agent/search":
        return agent.search(body.get("app"), body.get("movieId"), body.get("episodeIds"),
                            body.get("seriesId"), body.get("seasonNumber"), dry=dry)
    if path == "/agent/requeue":
        return agent.requeue(body.get("app"), body.get("queueId"), dry=dry)
    return agent.import_files(body.get("app"), body.get("queueId"), body.get("files"), dry=dry)


def route(agent, method, path, query, body):
    """Dispatch /agent/* requests. Returns (status, payload)."""
    q = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
    try:
        if method == "POST" and path in ACTIONS:
            if read_only():
                return 200, agent.suggest(path, body, act(agent, path, body, dry=True))
            return 200, act(agent, path, body)
        if method == "GET" and path == "/agent/problems":
            return 200, problems(agent.state, call=agent.call)
        if method == "GET" and path == "/agent/item":
            return 200, agent.item(q.get("app"), q.get("movieId"), q.get("seriesId"), q.get("episodeId"))
        if method == "GET" and path == "/agent/releases":
            return 200, agent.search_releases(q.get("app"), q.get("movieId"), q.get("episodeId"),
                                              q.get("seriesId"), q.get("seasonNumber"))
        if method == "POST" and path == "/agent/notify":
            return 200, notify(body, agent=agent)
        return 404, {"error": "unknown agent endpoint"}
    except Refused as error:
        return 403, {"error": str(error)}
    except (TypeError, ValueError, KeyError) as error:
        return 400, {"error": f"bad request ({type(error).__name__})"}
    except urllib.error.HTTPError as error:
        detail = error.read()[:500].decode(errors="replace")
        error.close()
        return 502, {"error": f"{error.code} from the *arr", "detail": detail}
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        return 502, {"error": f"*arr unreachable ({type(error).__name__})"}
