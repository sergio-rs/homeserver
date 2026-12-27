"""MEDIA_LANGUAGE in .env: Spanish keeps its rules, any other language (English when unset) gets the plain
setup, and arr-recovery's Spanish checks stay out of its way."""
import contextlib
import io
import json
import os
import re
import runpy
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
table = runpy.run_path(str(ROOT / "scripts/language.py"))
language = table["language"]
setup = runpy.run_path(str(ROOT / "scripts/arr-init.py"))
media = runpy.run_path(str(ROOT / "scripts/media-init.py"))
seerr = runpy.run_path(str(ROOT / "scripts/seerr-init.py"))
recovery = {}
for code, audio in (("es", ""), ("en", ""), ("es-419", ""), ("es", "original")):
    with mock.patch.dict(os.environ, {"MEDIA_LANGUAGE": code, "MEDIA_AUDIO": audio}):
        recovery[f"{code} {audio}".strip()] = runpy.run_path(str(ROOT / "services/arr-recovery/app.py"))
ES, EN = language({"MEDIA_LANGUAGE": "es"}), language({})
SPANISH_WORDS = re.compile(r"castellano|latino|spanish|español|brazilian|dub", re.I)


class LanguageTableTests(unittest.TestCase):
    def test_english_when_unset_or_unknown(self):
        self.assertEqual(language({}).code, "en")
        self.assertEqual(language({"MEDIA_LANGUAGE": ""}).code, "en")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(language({"MEDIA_LANGUAGE": "xx"}).code, "en")
        self.assertIn("MEDIA_LANGUAGE is 'xx'", err.getvalue())

    def test_doctor_reports_a_language_nobody_knows(self):
        hs = runpy.run_path(str(ROOT / "homeserver"))
        modules = hs["load_modules"]()

        def problems(value):
            env = {"COMPOSE_PROFILES": "media", "MEDIA_LANGUAGE": value}
            with tempfile.TemporaryDirectory() as tmp:
                found = hs["check"](modules, env, Path(tmp) / ".env", docker=False)
            return [(p["level"], p["message"], p["fix"]) for p in found if "MEDIA_LANGUAGE" in p["message"]]
        self.assertEqual(problems("xx"), [(
            "error", "MEDIA_LANGUAGE is 'xx', which is no language this server knows, so everything would be set up "
            "in English", f"./homeserver env set MEDIA_LANGUAGE <{', '.join(table['ROWS'])}>")])
        for known in ("es", " ES ", "en", "", "pt-br", "es-419", "ja"):
            self.assertEqual(problems(known), [], known)

    def test_doctor_reports_a_country_or_an_audio_choice_nobody_knows(self):
        hs = runpy.run_path(str(ROOT / "homeserver"))
        with tempfile.TemporaryDirectory() as tmp:
            found = hs["check"](hs["load_modules"](), {"COMPOSE_PROFILES": "media", "MEDIA_COUNTRY": "Spain", "MEDIA_AUDIO": "both"},
                                Path(tmp) / ".env", docker=False)
        found = [(p["level"], p["fix"]) for p in found if "MEDIA_" in p["message"]]
        self.assertEqual(found, [("error", "./homeserver env set MEDIA_COUNTRY <two letters: GB, AT, CA, MX...>"),
                                 ("error", "./homeserver env set MEDIA_AUDIO <dubbed or original>")])
        self.assertEqual(table["problems"]({"MEDIA_LANGUAGE": "de", "MEDIA_COUNTRY": "at", "MEDIA_AUDIO": "Original"}), [])

    def test_the_country_is_the_languages_unless_set(self):
        self.assertEqual([language(env).country for env in (
            {}, {"MEDIA_COUNTRY": "gb"}, {"MEDIA_LANGUAGE": "de"}, {"MEDIA_LANGUAGE": "de", "MEDIA_COUNTRY": "AT"},
            {"MEDIA_LANGUAGE": "es-419"}, {"MEDIA_LANGUAGE": "es-419", "MEDIA_COUNTRY": "AR"}, {"MEDIA_LANGUAGE": "pt-BR"})],
            ["US", "GB", "DE", "AT", "MX", "AR", "BR"])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(language({"MEDIA_LANGUAGE": "de", "MEDIA_COUNTRY": "Austria"}).country, "DE")

    def test_every_language_is_one_sonarr_radarr_and_the_question_know(self):
        apps = json.loads((ROOT / "tests/fixtures/arr-languages.json").read_text())
        for code, lang in table["LANGUAGES"].items():
            with self.subTest(code):
                for name in filter(None, (lang.arr, lang.also)):
                    self.assertIn(name, apps["sonarr"])
                    self.assertIn(name, apps["radarr"])
                self.assertEqual(language({"MEDIA_LANGUAGE": code.upper()}).code, code)
                self.assertEqual((len(lang.iso3), len(lang.country)), (3, 2))
        # A row's name and profile are how Bazarr's profiles and the quality profile are found: they never change.
        self.assertEqual({code: (lang.name, lang.profile) for code, lang in table["LANGUAGES"].items()
                          if code in ("en", "es", "fr", "de", "it", "pt")},
                         {"en": ("English", "1080p + 4K"), "es": ("Español", "ES - 1080p + 4K"), "fr": ("Français", "1080p + 4K"),
                          "de": ("Deutsch", "1080p + 4K"), "it": ("Italiano", "1080p + 4K"), "pt": ("Português", "1080p + 4K")})

    def test_every_code_is_one_its_app_takes(self):
        # tests/fixtures/app-languages.py reads each app's own lists at the version compose pins.
        apps = json.loads((ROOT / "tests/fixtures/app-languages.json").read_text())
        jellyfin = apps["jellyfin"]
        for code, lang in table["LANGUAGES"].items():
            with self.subTest(code):
                self.assertIn(lang.subtitles, apps["bazarr"])
                self.assertIn(lang.locale, apps["seerr"])
                self.assertIn(lang.iso3, jellyfin["languages"][lang.metadata])
                self.assertIn(lang.country, jellyfin["countries"])
        # Each variant's own code where the app has one, never the plain language's.
        self.assertEqual({code: (lang.metadata, lang.subtitles, lang.locale) for code, lang in table["LANGUAGES"].items() if "-" in code},
                         {"es-419": ("es-419", "ea", "es-MX"), "pt-BR": ("pt-br", "pb", "pt-BR")})

    def test_codes_are_read_as_written_by_hand(self):
        self.assertEqual(language({"MEDIA_LANGUAGE": " ES "}), ES)
        self.assertEqual((ES.iso3, ES.country, ES.arr, ES.profile), ("spa", "ES", "Spanish", "ES - 1080p + 4K"))
        self.assertEqual(language({"MEDIA_LANGUAGE": "es-ES"}), ES)
        self.assertEqual(language({"MEDIA_LANGUAGE": "pt"}).locale, "pt-PT")


def jellyfin_setup(lang_env, sent=None, wizard_done=False, libraries=()):
    """The requests media-init's Jellyfin setup sends: [(method, path, body)]."""
    sent = [] if sent is None else sent

    def request(method, url, body=None, headers=None):
        path = url.split("/", 3)[3]
        sent.append((method, path, body))
        return {"System/Info/Public": {"StartupWizardCompleted": wizard_done},
                "Users/AuthenticateByName": {"AccessToken": "t", "User": {"Id": "u"}},
                "Library/VirtualFolders": [{"Name": name} for name in libraries],
                "System/Configuration/encoding": {}, "Users/u": {"Configuration": {}},
                "Auth/Keys": {"Items": [{"AppName": "homepage", "AccessToken": "k"}]}}.get(path)
    with mock.patch.dict(media["jellyfin"].__globals__, request=request, wait_healthy=lambda url: None, container_ip=lambda name: "172.18.0.8",
                         set_env=lambda key, value: None), contextlib.redirect_stdout(io.StringIO()):
        media["jellyfin"]({"TS_TAILNET": "tail.ts.net", **lang_env})
    return sent


class JellyfinTests(unittest.TestCase):
    def payloads(self, lang_env):
        sent = jellyfin_setup(lang_env)
        startup = next(b for m, p, b in sent if p == "Startup/Configuration")
        library = next(b for m, p, b in sent if p.startswith("Library/VirtualFolders"))["LibraryOptions"]
        user = next(b for m, p, b in sent if p.startswith("Users/Configuration"))
        return startup, library, user

    def test_spanish_as_before(self):
        startup, library, user = self.payloads({"MEDIA_LANGUAGE": "es"})
        self.assertEqual(startup, {"ServerName": "homeserver", "UICulture": "en-US",
                                   "MetadataCountryCode": "ES", "PreferredMetadataLanguage": "es"})
        self.assertEqual(library, {"PreferredMetadataLanguage": "es", "MetadataCountryCode": "ES",
                                   "EnableRealtimeMonitor": True, "SubtitleDownloadLanguages": ["spa"],
                                   "SkipSubtitlesIfAudioTrackMatches": True})
        self.assertEqual(user, {"AudioLanguagePreference": "spa", "SubtitleLanguagePreference": "spa",
                                "SubtitleMode": "Smart", "PlayDefaultAudioTrack": False,
                                "RememberAudioSelections": True, "RememberSubtitleSelections": True})

    def test_english_when_unset(self):
        startup, library, user = self.payloads({})
        self.assertEqual((startup["MetadataCountryCode"], startup["PreferredMetadataLanguage"]), ("US", "en"))
        self.assertEqual((library["MetadataCountryCode"], library["SubtitleDownloadLanguages"]), ("US", ["eng"]))
        self.assertEqual((user["AudioLanguagePreference"], user["SubtitleLanguagePreference"]), ("eng", "eng"))

    def test_the_films_library_is_named_in_the_language(self):
        def names(lang_env):
            return [urllib.parse.parse_qs(p.split("?", 1)[1])["name"][0]
                    for m, p, b in jellyfin_setup(lang_env) if p.startswith("Library/VirtualFolders")]
        self.assertEqual(names({"MEDIA_LANGUAGE": "es"}), ["Películas", "Series", "Anime"])
        self.assertEqual(names({}), ["Movies", "Series", "Anime"])

    def test_the_requests_folders_exist_before_jellyfin_is_told_of_them(self):
        with tempfile.TemporaryDirectory() as library:  # Jellyfin answers 400 to a library path that isn't there
            sent = jellyfin_setup({"LIBRARY_DIR": library})
            self.assertEqual(sorted(os.listdir(library)), ["anime", "movies", "series"])
        films = next(p for m, p, b in sent if p.startswith("Library/VirtualFolders"))
        self.assertEqual(urllib.parse.parse_qs(films.split("?", 1)[1])["paths"], ["/media/movies", f"{library}/movies"])

    def test_a_library_folder_that_cannot_be_made_stops_the_setup_before_jellyfin_calls_it_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "library").write_text("")  # nothing can be made inside: as in a folder that is root's
            sent = []
            with self.assertRaises(OSError):
                jellyfin_setup({"LIBRARY_DIR": f"{tmp}/library"}, sent)
        self.assertEqual([p for m, p, b in sent if m == "POST"], [], "nothing was changed, so the next run starts over")

    def test_a_setup_cut_off_after_the_wizard_is_finished_by_the_next_run(self):
        account = {"JELLYFIN_USER": "user", "JELLYFIN_PASSWORD": "pw"}
        sent = [p for m, p, b in jellyfin_setup(account, wizard_done=True, libraries=["Movies"]) if m == "POST"]
        self.assertFalse([p for p in sent if p.startswith("Startup/")], "the wizard is not run twice")
        self.assertEqual([urllib.parse.parse_qs(p.split("?", 1)[1])["name"][0] for p in sent if p.startswith("Library/VirtualFolders")],
                         ["Series", "Anime"], "the library already there is not made again")
        self.assertIn("Auth/Keys?app=homepage", sent)

    def test_a_jellyfin_that_is_set_up_is_left_alone(self):
        for env in ({"JELLYFIN_USER": "user", "JELLYFIN_PASSWORD": "pw", "JELLYFIN_API_KEY": "k"}, {}):  # {}: set up by hand
            self.assertEqual([p for m, p, b in jellyfin_setup(env, wizard_done=True) if m == "POST" and "encoding" not in p], [])

    def test_french(self):
        startup, library, user = self.payloads({"MEDIA_LANGUAGE": "fr"})
        self.assertEqual((startup["MetadataCountryCode"], user["AudioLanguagePreference"]), ("FR", "fre"))

    def test_the_country_is_apart_from_the_language(self):
        for env, expected in (({"MEDIA_COUNTRY": "GB"}, ("en", "GB")), ({"MEDIA_LANGUAGE": "de", "MEDIA_COUNTRY": "at"}, ("de", "AT")),
                              ({"MEDIA_LANGUAGE": "pt-BR"}, ("pt-br", "BR")), ({"MEDIA_LANGUAGE": "es-419", "MEDIA_COUNTRY": "AR"}, ("es-419", "AR")),
                              ({"MEDIA_LANGUAGE": "pt"}, ("pt", "PT")), ({"MEDIA_LANGUAGE": "zh"}, ("zh", "CN"))):
            startup, library, user = self.payloads(env)
            self.assertEqual((startup["PreferredMetadataLanguage"], startup["MetadataCountryCode"]), expected)
            self.assertEqual((library["PreferredMetadataLanguage"], library["MetadataCountryCode"]), expected)

    def test_original_audio_plays_the_files_own_track_with_subtitles(self):
        startup, library, user = self.payloads({"MEDIA_LANGUAGE": "nl", "MEDIA_AUDIO": "original"})
        self.assertEqual(user, {"AudioLanguagePreference": "", "SubtitleLanguagePreference": "dut", "SubtitleMode": "Smart",
                                "PlayDefaultAudioTrack": True, "RememberAudioSelections": True, "RememberSubtitleSelections": True})
        self.assertEqual(library["SubtitleDownloadLanguages"], ["dut"])


def seerr_setup(lang_env):
    """What seerr-init sends to Seerr: [(method, path, body)]."""
    sent = []
    names = [ES.profile, EN.profile, "Anime - original audio"]

    def call(method, url, body=None, headers=None):
        path = url.split("/api/", 1)[1]
        sent.append((method, path, body))
        if path.endswith("qualityprofile"):
            return [{"id": i, "name": name} for i, name in enumerate(names, 1)]
        return {"v1/settings/public": {"initialized": True, "mediaServerType": 2},
                "v1/settings/main": {"apiKey": "k"}, "v1/settings/notifications/webhook": {"enabled": True},
                "v1/auth/me": {"id": 1}}.get(path, [] if method == "GET" or path.endswith("sync") else {})
    env = {"JELLYFIN_USER": "me", "JELLYFIN_PASSWORD": "pw", "TS_TAILNET": "tail.ts.net", "LIBRARY_DIR": "/lib",
           "RADARR_API_KEY": "r", "SONARR_API_KEY": "s", **lang_env}
    with mock.patch.dict(seerr["main"].__globals__, call=call, load_env=lambda: env, set_env=lambda k, v: None,
                         container_ip=lambda name: "10.0.0.1"), contextlib.redirect_stdout(io.StringIO()):
        seerr["main"]()
    return sent


class SeerrTests(unittest.TestCase):
    def check(self, lang_env, profile, locale, region):
        sent = seerr_setup(lang_env)
        self.assertEqual(next(b for m, p, b in sent if p == "v1/user/1/settings/main"),
                         {"locale": locale, "discoverRegion": region})
        for app in ("radarr", "sonarr"):
            self.assertEqual(next(b for m, p, b in sent if p == f"v1/settings/{app}" and m == "POST")["activeProfileName"],
                             profile)

    def test_spanish_as_before(self):
        self.check({"MEDIA_LANGUAGE": "es"}, "ES - 1080p + 4K", "es", "ES")

    def test_regions(self):
        self.check({"MEDIA_COUNTRY": "GB"}, "1080p + 4K", "en", "GB")
        self.check({"MEDIA_LANGUAGE": "de", "MEDIA_COUNTRY": "AT"}, "1080p + 4K", "de", "AT")
        self.check({"MEDIA_LANGUAGE": "pt-BR"}, "1080p + 4K", "pt-BR", "BR")
        self.check({"MEDIA_LANGUAGE": "es-419", "MEDIA_COUNTRY": "AR"}, "1080p + 4K", "es-MX", "AR")
        self.check({"MEDIA_LANGUAGE": "es", "MEDIA_AUDIO": "original"}, "1080p + 4K", "es", "ES")


class FakeArr(setup["Arr"]):
    """Sonarr or Radarr as arr-init sees it on a fresh install, keeping what it's sent."""
    made = {}

    def __init__(self, name, port, api_version, key):
        self.name, self.store = name, {}
        FakeArr.made[name] = self

    def get(self, path):
        qualities = setup["QUALITIES"] + setup["REMUX_4K_QUALITIES"] + setup["SD_QUALITIES"] + ["Raw-HD"]
        if path == "language":  # each app's own numbering, from its source
            return [{"id": i, "name": n} for n, i in json.loads((ROOT / "tests/fixtures/arr-languages.json").read_text())[self.name].items()]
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
        return body


def arr_setup(lang_env):
    """{app: FakeArr} after arr-init's Radarr and Sonarr setup."""
    env = {"RADARR_API_KEY": "r", "SONARR_API_KEY": "s", "LIBRARY_DIR": "/lib", "JELLYFIN_API_KEY": "j", **lang_env}
    with mock.patch.dict(setup["radarr"].__globals__, Arr=FakeArr), contextlib.redirect_stdout(io.StringIO()):
        setup["radarr"](env)
        setup["sonarr"](env)
    return dict(FakeArr.made)


def scores(arr, profile):
    names = {cf["id"]: cf["name"] for cf in arr.store["customformat"]}
    return {names[fi["format"]]: fi["score"] for fi in profile["formatItems"] if fi["score"]}


class ArrTests(unittest.TestCase):
    def test_spanish_keeps_its_formats_and_scores(self):
        for app, arr in arr_setup({"MEDIA_LANGUAGE": "es"}).items():
            self.assertEqual([cf["name"] for cf in arr.store["customformat"]], list(setup["format_specs"](app, 3)))
            main, anime = arr.store["qualityprofile"]
            self.assertEqual((main["name"], anime["name"]), ("ES - 1080p + 4K", "Anime - original audio"))
            self.assertEqual(scores(arr, main), setup["SPANISH_SCORES"])
            self.assertEqual(scores(arr, anime), setup["ANIME_SCORES"])
            self.assertEqual(main["minFormatScore"], setup["MIN_FORMAT_SCORE"])
        radarr = arr.made["radarr"]
        self.assertEqual(radarr.store["qualityprofile"][0]["language"], {"id": -1, "name": "Any"})

    def test_english_gets_a_plain_profile_preferring_english(self):
        for app, arr in arr_setup({}).items():
            formats = {cf["name"]: cf for cf in arr.store["customformat"]}
            self.assertEqual([n for n in formats if SPANISH_WORDS.search(n)], [])
            self.assertEqual(formats["Preferred language"]["specifications"][0]["fields"][0]["value"], 1)
            main, anime = arr.store["qualityprofile"]
            self.assertEqual((main["name"], anime["name"]), ("1080p + 4K", "Anime - original audio"))
            self.assertEqual(scores(arr, main), {"Preferred language": 1000, "2160p": 100, "1080p": 50})
            self.assertEqual(scores(arr, anime), {"Anime multi-subs": 100, "2160p": 10})
            # Remuxes and DVDs only came in as Castilian.
            allowed = {q["quality"]["name"] for q in main["items"][-1]["items"]}
            self.assertFalse(allowed & {"Remux-2160p", "DVD"})
        radarr = arr.made["radarr"]
        self.assertEqual(radarr.store["qualityprofile"][0]["language"], {"id": -1, "name": "Any"})
        self.assertEqual(radarr.store["autotagging"][0]["name"], "Anime")

    def languages(self, arr):
        return {cf["name"]: cf["specifications"][0]["fields"][0]["value"] for cf in arr.store["customformat"]
                if cf["name"].startswith("Preferred language")}

    def test_brazil_and_latin_america_get_each_apps_own_id_and_the_other_variant_second(self):
        # Sonarr and Radarr number languages apart from 26 up.
        for code, ids in (("pt-BR", {"radarr": (30, 18), "sonarr": (33, 18)}), ("es-419", {"radarr": (37, 3), "sonarr": (34, 3)})):
            for app, arr in arr_setup({"MEDIA_LANGUAGE": code}).items():
                with self.subTest(code, app=app):
                    self.assertEqual(self.languages(arr), dict(zip(("Preferred language", "Preferred language (other variant)"), ids[app])))
                    main = arr.store["qualityprofile"][0]
                    self.assertEqual(main["name"], "1080p + 4K")
                    self.assertEqual(scores(arr, main), {"Preferred language": 1000, "Preferred language (other variant)": 500,
                                                         "2160p": 100, "1080p": 50})
                    # None of Spain's rules: a Latino or a Brazilian dub is what this household wants.
                    self.assertEqual([cf["name"] for cf in arr.store["customformat"] if "atino" in cf["name"] or "razil" in cf["name"]], [])

    def test_original_audio_prefers_no_language(self):
        for code in ("de", "es"):
            for app, arr in arr_setup({"MEDIA_LANGUAGE": code, "MEDIA_AUDIO": "original"}).items():
                with self.subTest(code, app=app):
                    main, anime = arr.store["qualityprofile"]
                    self.assertEqual((main["name"], anime["name"]), ("1080p + 4K", "Anime - original audio"))
                    self.assertEqual(scores(arr, main), {"2160p": 100, "1080p": 50})
                    self.assertEqual(self.languages(arr), {})

    def test_a_language_the_app_does_not_have_stops_the_setup(self):
        arr = FakeArr("sonarr", 0, "v3", "k")
        with self.assertRaises(SystemExit) as stop:
            setup["language_id"](arr, "Klingon")
        self.assertIn("sonarr has no language named 'Klingon'", str(stop.exception))


class BazarrTests(unittest.TestCase):
    def test_spanish_providers_only_for_spanish(self):
        self.assertIn("subtitulamostv", setup["bazarr_providers"]([], "", ES))
        english = setup["bazarr_providers"]([], "key", EN)
        self.assertFalse({"subtitulamostv", "subx"} & set(english))
        self.assertIn("embeddedsubtitles", english)

    def test_english_subtitle_profiles(self):
        plain, anime = setup["bazarr_profiles"]([], EN)
        self.assertEqual([(p["name"], p["items"][0]["language"], p["tag"]) for p in (plain, anime)],
                         [("English", "en", None), ("English (anime)", "en", "anime")])
        self.assertEqual([p["name"] for p in setup["bazarr_profiles"]([], ES)], ["Español", "Español (anime)"])

    def test_regional_subtitles_use_bazarrs_own_codes(self):
        for code, bazarr in (("pt-BR", "pb"), ("es-419", "ea"), ("pt", "pt"), ("ja", "ja")):
            plain, anime = setup["bazarr_profiles"]([], language({"MEDIA_LANGUAGE": code}))
            self.assertEqual((plain["items"][0]["language"], anime["items"][0]["language"]), (bazarr, bazarr))


def radarr_library(app):
    """A Radarr whose files would all be searched again for Spanish: English audio, a Brazilian
    "DUAL" and an anime film without a Spanish dub. Returns call and the commands it was sent."""
    issued = []
    files = [{"id": 11, "mediaInfo": {"audioLanguages": "eng", "audioStreamCount": 1},
              "customFormats": [{"name": "Latino only"}]},  # formats left from a Spanish setup
             {"id": 12, "mediaInfo": {"audioLanguages": "eng/por", "audioStreamCount": 2}},
             {"id": 13, "mediaInfo": {"audioLanguages": "jpn", "audioStreamCount": 1}}]
    movies = [{"id": f["id"] - 10, "title": f"Film {f['id']}", "monitored": True, "movieFile": f,
               "qualityProfileId": 8 if f["id"] == 13 else 7, "tags": []} for f in files]

    def call(path, body=None, method=None):
        if body:
            issued.append(body)
            return {"id": 1}
        if path == "qualityprofile":
            return [{"id": 7, "name": app["MAIN_PROFILE"]}, {"id": 8, "name": "Anime - original audio"}]
        if path == "movie":
            return movies
        if path.startswith("moviefile?"):
            return files
        return {"records": []} if path.startswith("queue") else []
    return call, issued


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "recovery.json"

    def upgrades(self, app):
        call, issued = radarr_library(app)
        files = app["library"](call, "radarr")
        with contextlib.redirect_stdout(io.StringIO()):
            app["upgrade_tick"](app["State"](self.path), call, "radarr", 100, grace=0, budget=5, files=files)
        return files, issued

    def test_its_profile_names_are_arr_inits(self):
        # The container sees only services/arr-recovery, so it can't read scripts/language.py.
        self.assertEqual((recovery["es"]["MAIN_PROFILE"], recovery["en"]["MAIN_PROFILE"]), (ES.profile, EN.profile))
        # Latin American Spanish, and Spanish watched in the original audio, have the plain profile and no Castilian checks.
        for code, audio in (("es-419", ""), ("es", "original")):
            app = recovery[f"{code} {audio}".strip()]
            self.assertEqual((app["SPANISH"], app["MAIN_PROFILE"]),
                             (False, language({"MEDIA_LANGUAGE": code, "MEDIA_AUDIO": audio}).profile))

    def test_spanish_searches_again_for_spanish(self):
        _, issued = self.upgrades(recovery["es"])
        self.assertEqual(sorted(c["movieIds"][0] for c in issued), [1, 2, 3])

    def test_english_reads_the_library_and_searches_nothing_for_spanish(self):
        files, issued = self.upgrades(recovery["en"])
        self.assertEqual(sorted(f["label"] for f in files), ["Film 11 (unknown year)", "Film 12 (unknown year)",
                                                             "Film 13 (unknown year)"])  # the read check covers them
        self.assertEqual(issued, [])

    def test_english_never_deletes_refuses_or_reports_for_spanish(self):
        app, calls = recovery["en"], []

        def call(*args, **kwargs):
            calls.append(args)
            return []
        state = app["State"](self.path)
        brazilian = [{"id": 2, "label": "Film", "file": {"id": 12, "mediaInfo": {"audioLanguages": "eng/por"}}}]
        self.assertEqual(app["dub_tick"](state, call, "radarr", brazilian), 0)
        self.assertEqual(app["refused_spanish_tick"](state, call, 100), 0)
        add = urllib.parse.urlencode({"category": "sonarr", "urls": "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Bleach"})
        with mock.patch.dict(os.environ, {"SONARR_API_KEY": "s"}), \
                mock.patch.dict(app["downgrade_guard"].__globals__, api=lambda *args: calls.append(args) or {}):
            self.assertIsNone(app["downgrade_guard"](add.encode(), "application/x-www-form-urlencoded"))
        self.assertEqual(app["latino_tick"](state, call, {"radarr": call}, {"radarr": brazilian}, 100), 0)
        self.assertFalse(app["group_tick"](state, {"radarr": call}, brazilian, 100))
        self.assertEqual(app["missing_subtitles"](call), {})
        self.assertEqual(calls, [])
        self.assertEqual(recovery["es"]["dub_tick"](recovery["es"]["State"](self.path), lambda *a, **k: [], "radarr",
                                                    brazilian), 1)

    def test_english_after_spanish_neither_imports_castilian_nor_reports_latino(self):
        # A server that was es keeps the Spanish profile on its series and Latino findings in its state.
        app = recovery["en"]
        profiles = lambda *args, **kwargs: [{"id": 1, "name": ES.profile}]
        grab = {"sourceTitle": "The Crown Temporada 3 [Cap.301_310][Castellano]"}
        self.assertIsNone(app["castilian_over"](profiles, {"id": 7, "qualityProfileId": 1}, grab))
        state = app["State"](self.path)
        state.data["latino"] = {"unsaid": [3, 1], "jobs": {"9": {"label": "Film", "searches": 5}}}
        state.data["digest"] = {"due": 0}
        sent = []
        with contextlib.redirect_stdout(io.StringIO()):
            app["digest_tick"](state, [], 100, lambda *args, **kwargs: sent.append(args) or True)
        self.assertFalse(any("Latino" in str(s) or "Spanish" in str(s) for s in sent))

    def test_english_anime_films_leave_the_plain_profile(self):
        app, issued = recovery["en"], []

        def call(path, body=None, method=None):
            if body:
                issued.append(body)
                return {}
            return {"qualityprofile": [{"id": 7, "name": "1080p + 4K"}, {"id": 8, "name": "Anime - original audio"}],
                    "tag": [{"id": 3, "label": "anime"}],
                    "movie": [{"id": 1, "title": "Akira", "tags": [3], "qualityProfileId": 7}]}[path]
        with contextlib.redirect_stdout(io.StringIO()):
            app["anime_film_tick"](call)
        self.assertEqual(issued, [{"movieIds": [1], "qualityProfileId": 8}])


class InitQuestionTests(unittest.TestCase):
    """The media module's questions (its [[ask]] entries): init asks them in a terminal, doctor lists them."""
    hs = runpy.run_path(str(ROOT / "homeserver"))
    modules = hs["load_modules"]()

    def test_the_language_list_is_the_table_with_spains_and_portugals_named(self):
        ask = self.modules["media"]["ask"][0]
        names = {o["value"]: o["name"] for o in ask["options"]}
        self.assertEqual(list(names), list(table["LANGUAGES"]))
        self.assertEqual(ask["options"][0], {"value": "en", "name": "English"})  # where the cursor starts
        self.assertEqual({code: name for code, name in names.items() if name != table["LANGUAGES"][code].name},
                         {"es": "Español (España)", "pt": "Português (Portugal)"})
        self.assertEqual(ES.name, "Español")  # Bazarr's profiles carry it

    def test_init_asks_and_saves_the_answers(self):
        hs, offered = self.hs, []

        class Term:
            class s:
                paint = staticmethod(lambda text, style=None: text)
            mark = bar = note = lines = staticmethod(lambda *args: None)

        def choose(term, title, options, **shown):
            offered.append([o[0] for o in options])
            return {"The language you watch in": "pt-BR", "Dubbed or original audio": ""}[title]
        runner = type("Runner", (), {"act": staticmethod(lambda what, fn=None, kind=None: fn()), "tally": {}})
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(hs["ui"], "choose", choose), \
                mock.patch.object(hs["ui"], "ask_text", lambda term, label, help_text, example, secret, pattern, **shown: "gb"):
            env_path, env = Path(tmp) / ".env", {"COMPOSE_PROFILES": "media", "TS_TAILNET": "tail1.ts.net", "APPDATA_DIR": tmp, "AUTO_UPDATE": "yes"}
            (Path(tmp) / "tsdproxy").mkdir()
            (Path(tmp) / "tsdproxy/authkey").write_text("tskey-x")
            env_path.write_text("MEDIA_LANGUAGE=\nTZ=Etc/UTC\n")
            hs["ask_missing"](self.modules, env, env_path, runner, Term)
            self.assertEqual(env_path.read_text(), "MEDIA_LANGUAGE=pt-BR\nTZ=Etc/UTC\nMEDIA_COUNTRY=gb\n")
        self.assertEqual((env["MEDIA_LANGUAGE"], env["MEDIA_COUNTRY"], env.get("MEDIA_AUDIO")), ("pt-BR", "gb", None))  # audio: later
        self.assertEqual((offered[0][0], offered[0][-1], offered[1]), ("en", "", ["dubbed", "original", ""]))
        self.assertEqual(language(env).country, "GB")

    def problems(self, env):
        with tempfile.TemporaryDirectory() as tmp:
            found = self.hs["check"](self.modules, {"COMPOSE_PROFILES": "media", **env}, Path(tmp) / ".env", docker=False)
        return [(p["level"], p["message"], p["fix"], p.get("ask")) for p in found
                if p["module"] == "media" and "not set yet" in p["message"]]

    def test_doctor_lists_what_nobody_answered_with_the_command_that_sets_it(self):
        codes = ", ".join(table["LANGUAGES"])
        self.assertEqual(self.problems({}), [
            ("info", "The language you watch in: not set yet",
             f"./homeserver init asks for it (or ./homeserver env set MEDIA_LANGUAGE <{codes}>)", True),
            ("info", "Your country: not set yet", "./homeserver init asks for it (or ./homeserver env set MEDIA_COUNTRY -)", True),
            ("info", "Dubbed or original audio: not set yet",
             "./homeserver init asks for it (or ./homeserver env set MEDIA_AUDIO <dubbed, original>)", True)])
        self.assertEqual(self.problems({"MEDIA_LANGUAGE": "es", "MEDIA_COUNTRY": "ES", "MEDIA_AUDIO": "dubbed"}), [])

    def test_the_example_env_leaves_the_language_to_the_question(self):
        example = self.hs["read_env"](ROOT / ".env.example")
        self.assertEqual((example["MEDIA_LANGUAGE"], example["MEDIA_COUNTRY"], example["MEDIA_AUDIO"], example["TZ"]),
                         ("", "", "", "Etc/UTC"))


if __name__ == "__main__":
    unittest.main()
