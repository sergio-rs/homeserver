"""scripts/manga-init.py: what it asks of Suwayomi and Kavita for what they already have and what .env wants.
Suwayomi and Kavita are fakes that answer like Suwayomi v2.4.2512 and Kavita v0.9.1.4 did on this server."""
import contextlib
import io
import json
import runpy
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
script = runpy.run_path(str(ROOT / "scripts/manga-init.py"))
STORE = "https://example.org/index.min.json"


MANGADEX = {"pkgName": "eu.kanade.tachiyomi.extension.all.mangadex", "name": "MangaDex", "lang": "all"}
LECTOR = {"pkgName": "eu.kanade.tachiyomi.extension.es.lector", "name": "Lector Manga", "lang": "es"}
SETTLED = {"autoDownloadNewChapters": False, "excludeEntryWithUnreadChapters": True,
           "excludeUnreadChapters": False, "excludeNotStarted": False}
COMICS = {"id": 1, "name": "Manga", "type": 0, "folders": ["/library/manga"], "folderWatching": False,
          "includeInDashboard": True, "includeInRecommended": False, "includeInSearch": True, "manageCollections": True,
          "manageReadingLists": True, "allowScrobbling": True, "allowMetadataMatching": True, "enableMetadata": True,
          "removePrefixForSortName": False, "inheritWebLinksFromFirstChapter": False, "defaultLanguage": "es",
          "collapseSeriesRelationships": False, "excludePatterns": ["*.tmp"], "libraryFileTypes": [1, 3],
          "metadataProvider": 3}


class Fake:
    """Suwayomi's GraphQL and Kavita's REST API. calls: every request; writes: what changed something."""

    def __init__(self, stores=(), installed=(), settings=None, libraries=()):
        self.stores = [{"indexUrl": u, "name": "Example"} for u in stores]
        self.extensions = [{**e, "isInstalled": e["pkgName"] in installed} for e in (MANGADEX, LECTOR)]
        self.settings = dict(settings or {k: True for k in SETTLED})
        self.libraries = [dict(lib) for lib in libraries]
        self.calls, self.writes = [], []

    def request(self, method, url, body=None, headers=None):
        self.calls.append(url)
        if ":4567/api/graphql" in url:
            return json.dumps({"data": self.graphql(body["query"], body["variables"])})
        return json.dumps(self.kavita(method, url.split("://", 1)[1].split("/", 1)[1], body, headers))

    def graphql(self, query, variables):
        if "addExtensionStore" in query:
            self.writes.append(("store", variables["u"]))
            self.stores.append({"indexUrl": variables["u"], "name": "Example"})
            return {"addExtensionStore": {"extensionStore": self.stores[-1]}}
        if "extensionStores" in query:
            return {"extensionStores": {"nodes": self.stores}}
        if "fetchExtensions" in query:
            return {"fetchExtensions": {"extensions": self.extensions if self.stores else []}}
        if "updateExtension" in query:
            self.writes.append(("install", variables["id"]))
            ext = next(e for e in self.extensions if e["pkgName"] == variables["id"])
            ext["isInstalled"] = True
            return {"updateExtension": {"extension": ext}}
        if "setUserSettings" in query:
            self.writes.append(("settings", variables["s"]))
            self.settings.update(variables["s"])
            return {"setUserSettings": {"userSettings": self.settings}}
        if "userSettings" in query:
            return {"userSettings": self.settings}
        raise AssertionError(query)

    def kavita(self, method, path, body, headers):
        if path.startswith("api/Plugin/authenticate?"):
            return {"token": "jwt"}
        assert headers == {"Authorization": "Bearer jwt"}, headers
        if (method, path) == ("GET", "api/Library/libraries"):
            return self.libraries
        self.writes.append((path.split("?")[0].rsplit("/", 1)[1], body if body is not None else path.split("=")[1]))
        if path == "api/Library/create":
            self.libraries.append({**body, "id": 7, "libraryFileTypes": body["fileGroupTypes"]})
        return None


class MangaInitTests(unittest.TestCase):
    def setUp(self):
        self.drive = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.drive)
        self.mangas = self.drive / "library/manga-downloads/mangas"
        self.env = {"MEDIA_DRIVE": str(self.drive), "MANGA_DOWNLOADS_DIR": str(self.drive / "library/manga-downloads"),
                    "KAVITA_API_KEY": "the-key", "MANGA_EXTENSION_REPO": STORE,
                    "MANGA_SOURCES": "mangadex, Lector Manga"}

    def download(self, name="MangaDex (ES)/Frieren/Chapter 1.cbz"):
        (self.mangas / name).parent.mkdir(parents=True, exist_ok=True)
        (self.mangas / name).write_bytes(b"cbz")

    def run_init(self, fake, env=None, containers=("suwayomi", "kavita")):
        main = script["main"]
        out = io.StringIO()
        ips = {"suwayomi": "172.18.0.5", "kavita": "172.18.0.6"}
        with mock.patch.dict(main.__globals__, {"load_env": lambda: dict(self.env if env is None else env),
                                                "container_ip": lambda name: ips[name] if name in containers else "",
                                                "request": fake.request}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            main()
        return out.getvalue()

    def test_nothing_chosen_changes_nothing_and_says_how_to_choose(self):
        fake = Fake()
        env = {k: v for k, v in self.env.items() if k not in ("MANGA_EXTENSION_REPO", "MANGA_SOURCES")}
        out = self.run_init(fake, env)
        self.assertEqual(fake.calls, [])
        self.assertIn("./homeserver env set MANGA_EXTENSION_REPO <address>", out)

    def test_suwayomi_off_is_one_line_and_no_call(self):
        fake = Fake()
        out = self.run_init(fake, containers=("kavita",))
        self.assertEqual((fake.calls, out.strip().count("\n")), ([], 0))
        self.assertIn("Suwayomi is off", out)

    def test_a_first_run_adds_the_store_installs_the_sources_and_makes_the_library(self):
        self.download()
        fake = Fake(libraries=[COMICS])
        out = self.run_init(fake)
        writes = dict((kind, []) for kind, _ in fake.writes)
        for kind, what in fake.writes:
            writes[kind].append(what)
        self.assertEqual(writes["store"], [STORE])
        self.assertEqual(writes["install"], [MANGADEX["pkgName"], LECTOR["pkgName"]])
        self.assertEqual(writes["settings"], [{"excludeUnreadChapters": False, "excludeNotStarted": False,
                                               "autoDownloadNewChapters": False}])
        created = writes["create"][0]
        self.assertEqual(created["folders"], ["/library/manga-downloads/mangas"])
        self.assertEqual((created["name"], created["type"], created["id"]), ("Manga chapters", 0, 0))
        self.assertEqual((created["fileGroupTypes"], created["defaultLanguage"], created["metadataProvider"],
                          created["manageCollections"], created["excludePatterns"]), ([1, 3], "es", 3, False, ["*.tmp"]))
        self.assertEqual(writes["scan"], ["7"])
        self.assertTrue(out.endswith("Manga: configured.\n"), out)
        self.assertNotIn("the-key", out)

    def test_a_second_run_changes_nothing(self):
        self.download()
        fake = Fake(libraries=[COMICS])
        self.run_init(fake)
        again = Fake(stores=[STORE], installed=[MANGADEX["pkgName"], LECTOR["pkgName"]], settings=fake.settings,
                     libraries=fake.libraries)
        out = self.run_init(again)
        self.assertEqual(again.writes, [])
        self.assertEqual(out, "Manga: configured.\n")

    def test_before_the_first_download_kavita_gets_no_library_and_no_folder_is_made(self):
        # Kavita v0.9.1.4 aborts a scan, with an error in its log, when a library's folder is empty.
        (self.mangas / "MangaDex (ES)").mkdir(parents=True)
        fake = Fake(libraries=[COMICS])
        out = self.run_init(fake)
        self.assertFalse([u for u in fake.calls if ":5000" in u])
        self.assertIn("After your first one, run make manga-init again", out)

    def test_an_unknown_source_is_named_and_fails_but_the_others_are_installed(self):
        self.download()
        fake = Fake()
        with self.assertRaises(SystemExit) as stop:
            self.run_init(fake, {**self.env, "MANGA_SOURCES": "Nope Scans,MangaDex"})
        self.assertIn("Nope Scans", str(stop.exception.code))
        self.assertIn(("install", MANGADEX["pkgName"]), fake.writes)
        self.assertIn("create", [k for k, _ in fake.writes])

    def test_a_library_that_already_shows_the_downloads_is_left_alone(self):
        self.download()
        for folders in (["/library/manga-downloads/mangas/"], ["/library/manga-downloads/mangas/MangaDex (ES)"]):
            mine = {**COMICS, "id": 3, "name": "Capítulos", "folders": folders}
            fake = Fake(stores=[STORE], installed=[MANGADEX["pkgName"], LECTOR["pkgName"]], settings=SETTLED, libraries=[mine])
            self.assertEqual((self.run_init(fake), fake.writes), ("Manga: configured.\n", []))

    def test_without_a_kavita_key_suwayomi_is_still_set_up(self):
        fake = Fake()
        out = self.run_init(fake, {k: v for k, v in self.env.items() if k != "KAVITA_API_KEY"})
        self.assertIn(("store", STORE), fake.writes)
        self.assertFalse([u for u in fake.calls if ":5000" in u])
        self.assertIn("./homeserver env set KAVITA_API_KEY -", out)

    def test_downloads_outside_the_library_skip_kavita(self):
        fake = Fake()
        out = self.run_init(fake, {**self.env, "MANGA_DOWNLOADS_DIR": str(self.drive / "manga-downloads")})
        self.assertFalse([u for u in fake.calls if ":5000" in u])
        self.assertFalse((self.drive / "manga-downloads").exists())
        self.assertIn(f"./homeserver env set MANGA_DOWNLOADS_DIR {self.drive}/library/manga-downloads", out)

    def test_auto_download_turns_on_for_series_with_unread_chapters_too(self):
        fake = Fake(stores=[STORE], installed=[MANGADEX["pkgName"]], settings=SETTLED)
        self.run_init(fake, {**self.env, "MANGA_SOURCES": "MangaDex", "MANGA_AUTO_DOWNLOAD": "true"})
        self.assertIn(("settings", {"autoDownloadNewChapters": True, "excludeEntryWithUnreadChapters": False}), fake.writes)

    def test_a_kavita_without_libraries_gets_the_defaults(self):
        body = script["new_library"]([], "Manga chapters", "/library/x")
        self.assertEqual((body["folderWatching"], body["includeInSearch"], body["enableMetadata"], body["fileGroupTypes"]),
                         (True, True, False, [1, 2, 3, 4]))

    def test_the_library_always_asks_for_the_manga_metadata_provider(self):
        """Kavita answers 400 "The field MetadataProvider is invalid" to a manga library with another one."""
        books = {"id": 1, "name": "Novels", "type": 2, "folders": ["/library/books"], "metadataProvider": 2}
        for libraries in ([], [books]):
            self.assertEqual(script["new_library"](libraries, "Manga chapters", "/library/x")["metadataProvider"], 3)


class BoundaryTests(unittest.TestCase):
    def test_a_graphql_error_is_raised_and_control_characters_are_read(self):
        gql = script["gql"]
        with mock.patch.dict(gql.__globals__, request=lambda *a: '{"data": {"x": "a\tb\x01"}}'):
            self.assertEqual(gql("u", "{ x }"), {"x": "a\tb\x01"})
        with mock.patch.dict(gql.__globals__, request=lambda *a: '{"data": null, "errors": [{"message": "bad"}]}'):
            with self.assertRaisesRegex(RuntimeError, "bad"):
                gql("u", "{ x }")

    def test_a_refused_key_is_not_in_the_error(self):
        class Refuse(BaseHTTPRequestHandler):
            def do_POST(self):
                self.send_response(401)
                self.end_headers()
                self.wfile.write(b"no")

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Refuse)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with self.assertRaises(RuntimeError) as failed:
            script["Kavita"](f"http://127.0.0.1:{server.server_port}", "secret-key")
        self.assertIn("401", str(failed.exception))
        self.assertNotIn("secret-key", str(failed.exception))


if __name__ == "__main__":
    unittest.main()
