#!/usr/bin/env python3
"""What one household's settings turn into: every payload the setup scripts send to Jellyfin, Seerr,
Sonarr, Radarr and Bazarr, the Torrentio adapter's options, tags and title
lookups, arr-recovery's switches and the hour of its daily message, and the download agent's
playbook and prompt. One JSON document, the same on every run.

    python3 tests/language_snapshot.py [--root DIR] [KEY=VALUE ...]

Without KEY=VALUE it renders the first owner's server: MEDIA_LANGUAGE=es TZ=Europe/Madrid and the names
of the made-up Spanish sources below. --root
renders another checkout (an older commit) with this same script, so two commits can be compared:
tests/fixtures/language-es.json is this output for the commit before MEDIA_COUNTRY and the other
languages came, and tests/test_language_snapshot.py keeps it true.
"""
import contextlib
import io
import json
import os
import runpy
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SETTINGS = ("MEDIA_LANGUAGE", "MEDIA_COUNTRY", "MEDIA_AUDIO", "TZ", "LIBRARY_MESSAGE_HOUR", "TORRENTIO_OPTIONS", "TORRENTIO_SPANISH_SOURCES",
            "REAL_DEBRID_API_KEY", "TORBOX_API_KEY", "AGENT_REPORT_LANGUAGE", "AGENT_MODE", "SEERR_API_KEY")
DEFAULT = {"MEDIA_LANGUAGE": "es", "TZ": "Europe/Madrid", "TORRENTIO_SPANISH_SOURCES": "DubSite, LatinSite"}
PROFILES = ["ES - 1080p + 4K", "1080p + 4K", "Anime - original audio"]
ES, GB, MX, FR, DE = "🇪🇸", "🇬🇧", "🇲🇽", "🇫🇷", "🇩🇪"


def quiet():
    return contextlib.redirect_stdout(io.StringIO())


def jellyfin(root, env):
    media = runpy.run_path(str(root / "scripts/media-init.py"))
    sent = []

    def request(method, url, body=None, headers=None):
        path = url.split("/", 3)[3]
        sent.append([method, path, body])
        return {"System/Info/Public": {"StartupWizardCompleted": False},
                "Users/AuthenticateByName": {"AccessToken": "t", "User": {"Id": "u"}},
                "System/Configuration/encoding": {}, "Users/u": {"Configuration": {}},
                "Auth/Keys": {"Items": [{"AppName": "homepage", "AccessToken": "k"}]}}.get(path)
    with mock.patch.dict(media["jellyfin"].__globals__, request=request, wait_healthy=lambda url: None,
                         container_ip=lambda name: "172.18.0.8", set_env=lambda key, value: None), \
            mock.patch("os.makedirs"), quiet():  # the Requests folders under the made-up LIBRARY_DIR
        media["jellyfin"]({"TS_TAILNET": "tail.ts.net", "JELLYFIN_USER": "me", "JELLYFIN_PASSWORD": "pw",
                           "LIBRARY_DIR": "/lib", **env})
    return {"requests": sent, "new_user_prefs": media["playback_prefs"](media["language"](env))}


def seerr(root, env):
    script = runpy.run_path(str(root / "scripts/seerr-init.py"))
    sent = []

    def call(method, url, body=None, headers=None):
        path = url.split("/api/", 1)[1]
        sent.append([method, path, body])
        if path.endswith("qualityprofile"):
            return [{"id": i, "name": name} for i, name in enumerate(PROFILES, 1)]
        return {"v1/settings/public": {"initialized": True, "mediaServerType": 2},
                "v1/settings/main": {"apiKey": "k"}, "v1/settings/notifications/webhook": {"enabled": True},
                "v1/auth/me": {"id": 1}}.get(path, [] if method == "GET" or path.endswith("sync") else {})
    full = {"JELLYFIN_USER": "me", "JELLYFIN_PASSWORD": "pw", "TS_TAILNET": "tail.ts.net", "LIBRARY_DIR": "/lib",
            "RADARR_API_KEY": "r", "SONARR_API_KEY": "s", **env}
    with mock.patch.dict(script["main"].__globals__, call=call, load_env=lambda: full, set_env=lambda k, v: None,
                         container_ip=lambda name: "10.0.0.1"), quiet():
        script["main"]()
    return sent


def arrs(root, env):
    """Radarr and Sonarr on a fresh install: everything arr-init creates in each, and what it changes."""
    setup = runpy.run_path(str(root / "scripts/arr-init.py"))
    languages = json.loads((HERE / "fixtures/arr-languages.json").read_text())
    made = {}

    class FakeArr(setup["Arr"]):
        def __init__(self, name, port, api_version, key):
            self.name, self.store, self.puts = name, {}, []
            made[name] = self

        def get(self, path):
            qualities = setup["QUALITIES"] + setup["REMUX_4K_QUALITIES"] + setup["SD_QUALITIES"] + ["Raw-HD"]
            if path == "language":
                return [{"id": i, "name": n} for n, i in languages[self.name].items()]
            if path == "qualityprofile/schema":
                return {"items": [{"quality": {"id": i, "name": n}, "allowed": False} for i, n in enumerate(qualities)],
                        "formatItems": [{"format": cf["id"], "score": 0} for cf in self.store.get("customformat", [])]}
            if path.endswith("/schema"):
                return [{"implementation": impl, "fields": []} for impl in ("QBittorrent", "MediaBrowser", "IMDbListImport")]
            if path.startswith("config/"):
                return {"id": 1, "logLevel": "info"}
            return list(self.store.get(path, []))

        def post(self, path, body):
            if path.endswith("/test"):
                return None
            body = dict(body, id=len(self.store.get(path, [])) + 1)
            self.store.setdefault(path, []).append(body)
            return body

        def put(self, path, body):
            self.puts.append([path, body])
            return body

    full = {"RADARR_API_KEY": "r", "SONARR_API_KEY": "s", "LIBRARY_DIR": "/lib", "JELLYFIN_API_KEY": "j", **env}
    with mock.patch.dict(setup["radarr"].__globals__, Arr=FakeArr), quiet():
        setup["radarr"](full)
        setup["sonarr"](full)
    lang = setup["language"](env)
    return {**{name: {"created": arr.store, "changed": arr.puts} for name, arr in made.items()},
            "bazarr": {"providers": setup["bazarr_providers"]([], "", lang),
                       "providers_with_subx_key": setup["bazarr_providers"]([], "key", lang),
                       "profiles": setup["bazarr_profiles"]([], lang),
                       "settings": [[*key, value] for key, value in setup["BAZARR_SETTINGS"].items()]}}


def torrentio(title, flags, infohash, source="DubSite"):
    return {"name": "[TB+]", "infoHash": infohash * 40, "title": f"{title}\n👤 5 💾 1.2 GB ⚙️ {source}\n{' / '.join(flags)}"}


def aiostreams(name, infohash, languages=(), tracks=(), subtitles=(), probed=True):
    parsed = {"languages": list(languages), "seasonPack": False, "audioTracks": [{"lang": l, "title": t} for l, t in tracks],
              "subtitleTracks": [{"lang": l} for l in subtitles], **({"mediaInfoQuality": "probe"} if probed else {})}
    return {"streamData": {"type": "debrid", "service": {"id": "torbox", "cached": True}, "filename": name, "size": 2 * 1024 ** 3,
                           "torrent": {"infoHash": infohash * 40, "seeders": 3}, "parsedFile": parsed}}


TORRENTIO_STREAMS = [
    torrentio("Piratas del Caribe En el fin del mundo [4Kremux 2160p][AC3 5.1 Castellano]", [ES], "1"),
    torrentio("Movie 2160p", [ES, GB], "2"),
    torrentio("Black Mirror [HDTV 1080p][Cap.703]", [], "3", "DubSite"),
    torrentio("Juego De Tronos - Temporada 1 [HDTV 720p][Cap.101_110][AC3 5.1 Castellano]", [ES], "4"),
    torrentio("Movie.2019.1080p.WEB-DL.LATINO", [MX], "5", "LatinSite"),
    torrentio("South.Park.S01-S09.1080p.WEB-DL.LAT.ENG", [GB], "6", "OpenTracker"),
    torrentio("The Office US S09E12 Customer Loyalty 1080p AMZN WEB-DL DDP5 1", [GB, ES], "7", "OpenTracker"),
    torrentio("Show.S01E01.1080p.WEB-DL.DUAL", [GB, ES], "8", "OpenTracker"),
    torrentio("Naruto.S01E01.1080p.DUAL.Dublado-OLYMPUS", [ES, GB], "9", "OpenTracker"),
    torrentio("Movie.2020.MULTi.1080p.BluRay", [GB, FR, DE, ES, MX, "🇮🇹", "🇯🇵"], "a", "OpenTracker"),
    torrentio("Dark.S01E01.GERMAN.1080p.WEB.x264", [DE], "b", "OpenTracker"),
    torrentio("Game.of.Thrones.S01E01.1080p.BluRay.x265", [GB], "c", "OpenTracker"),
    torrentio("Juego de tronos S01E01 1080p Castellano", [ES], "d", "OpenTracker"),
]
AIOSTREAMS_STREAMS = [
    aiostreams("Movie.2021.1080p.WEB-DL.mkv", "1", ["English", "Spanish"], [("English", ""), ("Spanish", "Castellano")]),
    aiostreams("Movie.2021.2160p.WEB-DL.mkv", "2", ["English", "Spanish"], [("English", ""), ("Spanish", "Español (Latinoamérica)")]),
    aiostreams("Black.Mirror.S07E01.1080p.NF.WEB-DL.mkv", "3", ["English", "Spanish"], [("English", ""), ("Spanish", "Spanish")]),
    aiostreams("Movie.2021.720p.BluRay.mkv", "4", ["Spanish", "Latino"], [("Spanish", "European"), ("Spanish", "Latin American")]),
    aiostreams("Frieren.S01E01.1080p.CR.WEB-DL.Multi-Subs.mkv", "5", ["Japanese"], [("Japanese", "")], ["English", "Spanish"]),
    aiostreams("Movie.2021.1080p.BluRay.x264.mkv", "6", ["English"], [("English", "")], ["English"]),
    aiostreams("Movie.2021.1080p.Dual-Lat.mkv", "7", ["English", "Latino"], [("English", ""), ("Spanish", "Spanish")]),
    aiostreams("Movie.2021.1080p.SPANISH.WEB.mkv", "8", ["Spanish"], probed=False),
    aiostreams("Film.2021.FRENCH.1080p.WEB.mkv", "9", ["French"], [("French", "VFF")], ["French"]),
]
SERIES = {"title": "Game of Thrones", "seriesType": "standard", "tvdbId": 121361, "tmdbId": 1399, "alternateTitles": [],
          "seasons": [{"seasonNumber": n, "statistics": {"totalEpisodeCount": 10}} for n in (1, 2)]}


def adapter(root, env):
    with mock.patch.dict(os.environ, env):
        app = runpy.run_path(str(root / "services/torznab-torrentio/app.py"))
    fetched, asked = [], []

    def fetch_json(url, **kwargs):
        fetched.append(url)
        if "/meta/" in url:
            return {"meta": {"name": "Game of Thrones", "moviedb_id": 1399, "year": "2011"}}
        return {"streams": []}

    def app_json(url, key):
        asked.append(url)
        return {"name": "Juego de tronos", "originalName": "Game of Thrones"}
    out = {"options": app["CONFIG"]["options"]}
    patches = dict(fetch_json=fetch_json, app_json=app_json, library_series=lambda imdb: dict(SERIES),
                   episode_numbering=lambda imdb: {})
    with mock.patch.dict(app["search"].__globals__, patches), \
            mock.patch.dict(app["CONFIG"], tb_key="", rd_key="", seerr_key="k", cached_only=True):
        app["torrentio_streams"]("series", "tt0944947:1:1")
        out["torrentio_url"] = fetched[-1]
        with mock.patch.dict(app["CONFIG"], tb_key="test"):
            items = {"torrentio": app["streams_to_items"](TORRENTIO_STREAMS),
                     "torrentio_film": app["streams_to_items"](TORRENTIO_STREAMS, 2007),
                     "torrentio_anime": app["streams_to_items"](TORRENTIO_STREAMS, language_flags=False),
                     "aiostreams": app["aiostreams_items"](AIOSTREAMS_STREAMS)}
        out["names"] = {kind: sorted(app["title_names"](kind, "tt0944947")) for kind in ("series", "movie")}
        searches = {"episode": {"t": "tvsearch", "imdbid": "tt0944947", "season": "1", "ep": "1"},
                    "season": {"t": "tvsearch", "imdbid": "tt0944947", "season": "1"},
                    "film": {"t": "movie", "imdbid": "tt0944947"}}
        out["results"] = {f"{source} {name}": [[it["title"], sorted((it.get("ids") or {}).items())]
                                               for it in app["for_arrs"]([dict(i) for i in found], params)]
                          for source, found in items.items() for name, params in searches.items()}
    out["lookups"] = sorted(set(fetched[1:] + asked))
    return out


def first_message(tick, key, state_file, since, args):
    """When a daily tick that last ran at since is next due, to the minute."""
    with mock.patch("builtins.print"):
        for minute in range(1, 2 * 24 * 60 + 1):
            state_file.unlink(missing_ok=True)
            state = args["State"](state_file)
            state.data.update({"newMedia": {"since": since}, "fixed": {"since": since, "events": []}})
            now = since + 60 * minute
            tick(state, now)
            if state.data[key]["since"] != since:
                return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return None


def recovery(root, env):
    sys.path.insert(0, str(root / "services/arr-recovery"))
    with mock.patch.dict(os.environ, env), quiet():
        app = runpy.run_path(str(root / "services/arr-recovery/app.py"))
    out = {name: app[name] for name in ("SPANISH", "MAIN_PROFILE", "SPANISH_PROFILE", "DUB_TAG")}
    ticks = {"newMedia": lambda state, now: app["new_media_tick"](state, {}, now, lambda body: None),
             "fixed": lambda state, now: app["fixed_tick"](state, now, lambda body: None)}
    # Winter dates: Europe/Madrid is an hour ahead of UTC until the clocks change on 28 March 2027.
    last_runs = ["2026-11-26 10:00", "2026-11-26 18:59", "2026-11-26 19:00", "2026-11-26 23:30", "2026-12-31 19:01",
                 "2027-01-15 00:00", "2027-02-28 12:00", "2027-03-26 20:00"]
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, env):
        out["daily message, after one sent at"] = {
            f"{name}, {at} UTC": first_message(tick, name, Path(tmp) / "recovery.json",
                                               datetime.strptime(at + " +0000", "%Y-%m-%d %H:%M %z").timestamp(), app)
            for name, tick in ticks.items() for at in last_runs}
    return out


def agent(root, env):
    with mock.patch.dict(os.environ, env):
        runner = runpy.run_path(str(root / "services/arr-agent/runner.py"))
        playbook = (runner["playbook"]() if "playbook" in runner
                    else (root / "services/arr-agent/workspace/AGENTS.md").read_text())
        problems = [{"label": "Dark S01E03", "kind": "stuck"}]
        return {"playbook": playbook, "also_read": (root / "services/arr-agent/workspace/CLAUDE.md").read_text(),
                "prompts": {mode: runner["make_prompt"](problems, problems, mode) for mode in ("act", "read-only")}}


def render(root, env=None):
    env = dict(DEFAULT if env is None else env)
    with mock.patch.dict(os.environ):
        for key in SETTINGS:
            os.environ.pop(key, None)
        os.environ["TZ"] = env.get("TZ", "UTC")
        time.tzset()
        return {"settings": env, "jellyfin": jellyfin(root, env), "seerr": seerr(root, env), **arrs(root, env),
                "torznab_torrentio": adapter(root, env),
                "arr_recovery": recovery(root, env), "arr_agent": agent(root, env)}


def dumps(snapshot):
    return json.dumps(snapshot, ensure_ascii=False, indent=1, sort_keys=True, default=sorted) + "\n"


if __name__ == "__main__":
    args = sys.argv[1:]
    root = Path(args.pop(args.index("--root") + 1)).resolve() if "--root" in args else HERE.parent
    pairs = dict(a.split("=", 1) for a in args if "=" in a)
    sys.stdout.write(dumps(render(root, pairs or None)))
