import os
import runpy
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import urllib.request
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
with mock.patch.dict(os.environ, {"MEDIA_LANGUAGE": "es"}):  # the Spanish checks
    recovery = runpy.run_path(str(ROOT / "services/arr-recovery/app.py"))

DUBBED = {"mediaInfo": {"audioLanguages": "jpn/spa/eng"}}
JAPANESE = {"mediaInfo": {"audioLanguages": "jpn"}}


def sonarr(profile="Anime - original audio", formats=(), files=None, episodes=((1, 10), (2, 11))):
    """A fake Sonarr call: a parse of a release covering `episodes` (id, file id)."""
    files = {10: DUBBED, 11: DUBBED} if files is None else files
    def call(path):
        if path.startswith("parse?"):
            return {"series": {"id": 7, "title": "Chainsaw Man", "qualityProfileId": 3},
                    "episodes": [{"id": e, "episodeFileId": f} for e, f in episodes],
                    "customFormats": [{"name": name} for name in formats]}
        if path == "qualityprofile":
            return [{"id": 3, "name": profile}]
        if path == "episodefile?seriesId=7":
            return [dict(file, id=file_id) for file_id, file in files.items()]
        raise AssertionError(path)
    return call


class DowngradeTests(unittest.TestCase):
    downgrade = staticmethod(recovery["downgrade"])

    def test_refuses_undubbed_release_over_dubbed_files(self):
        reason = self.downgrade(sonarr(), "[SubsPlease] Chainsaw Man - 01 [1080p] [SubsES]")
        self.assertIn("Chainsaw Man", reason)

    def test_allows_dubbed_release(self):
        self.assertIsNone(self.downgrade(sonarr(formats=["Anime Castellano dub"]), "x"))
        self.assertIsNone(self.downgrade(sonarr(formats=["Anime Latino dub"]), "x"))

    def test_allows_release_that_only_fills_gaps(self):
        self.assertIsNone(self.downgrade(sonarr(episodes=((1, 0), (2, 0))), "x"))

    def test_refuses_release_that_fills_a_gap_over_a_dubbed_file(self):
        reason = self.downgrade(sonarr(episodes=((1, 10), (2, 0))), "x")
        self.assertIn("1 episode(s)", reason)

    def test_allows_upgrade_of_files_without_a_dub(self):
        self.assertIsNone(self.downgrade(sonarr(files={10: JAPANESE, 11: JAPANESE}), "x"))

    def test_refuses_batch_over_a_mix_of_dubbed_and_undubbed_files(self):
        # A whole-series batch replaces every dubbed episode as long as one other episode has no dub.
        reason = self.downgrade(sonarr(files={10: DUBBED, 11: JAPANESE}), "[Erai-raws] Bleach - 001 ~ 366")
        self.assertIn("1 episode(s)", reason)

    def test_other_profiles_are_left_alone(self):
        self.assertIsNone(self.downgrade(sonarr(profile="Spanish dub"), "x"))

    def test_unparsed_release_is_allowed(self):
        self.assertIsNone(self.downgrade(lambda path: {}, "x"))


def torrent(name):
    name = name.encode()
    return b"d4:infod6:lengthi1e4:name" + str(len(name)).encode() + b":" + name + b"ee"


def radarr(profile="Anime - original audio", formats=(), file=DUBBED):
    """A fake Radarr call: a parse of a release of a film holding `file`."""
    def call(path):
        if path.startswith("parse?"):
            return {"movie": {"id": 59, "title": "Spirited Away", "qualityProfileId": 3, "movieFile": file},
                    "customFormats": [{"name": name} for name in formats]}
        if path == "qualityprofile":
            return [{"id": 3, "name": profile}]
        raise AssertionError(path)
    return call


class FilmDowngradeTests(unittest.TestCase):
    downgrade = staticmethod(recovery["film_downgrade"])

    def test_refuses_undubbed_release_over_a_dubbed_film(self):
        self.assertIn("Spirited Away", self.downgrade(radarr(), "Spirited Away 2001 2160p"))

    def test_allows_a_dubbed_release(self):
        self.assertIsNone(self.downgrade(radarr(formats=["Anime Castellano dub"]), "x"))

    def test_allows_a_film_without_the_dub_to_lose(self):
        self.assertIsNone(self.downgrade(radarr(file=JAPANESE), "x"))

    def test_ignores_other_profiles_and_unknown_films(self):
        self.assertIsNone(self.downgrade(radarr(profile="ES - 1080p + 4K"), "x"))
        self.assertIsNone(self.downgrade(lambda path: {}, "x"))


class AnimeFilmTests(unittest.TestCase):
    def tick(self, movies, tags=({"id": 1, "label": "anime"},)):
        sent = []
        def call(path, body=None, method=None):
            if method:
                sent.append((path, body))
                return None
            return {"qualityprofile": [{"id": 7, "name": "ES - 1080p + 4K"}, {"id": 8, "name": "Anime - original audio"}],
                    "tag": list(tags), "movie": movies}[path]
        recovery["anime_film_tick"](call)
        return sent

    def test_moves_tagged_films_off_the_spanish_profile(self):
        sent = self.tick([{"id": 1, "title": "Akira", "tags": [1], "qualityProfileId": 7},
                          {"id": 2, "title": "Done", "tags": [1], "qualityProfileId": 8},
                          {"id": 3, "title": "Heat", "tags": [], "qualityProfileId": 7}])
        self.assertEqual(sent, [("movie/editor", {"movieIds": [1], "qualityProfileId": 8})])

    def test_nothing_to_do_before_the_tag_exists(self):
        self.assertEqual(self.tick([{"id": 1, "tags": [1], "qualityProfileId": 7}], tags=()), [])


class RequestReleasesTests(unittest.TestCase):
    releases = staticmethod(recovery["request_releases"])

    def test_magnet_names_and_category(self):
        body = urllib.parse.urlencode({"category": "sonarr", "urls": "magnet:?xt=urn:btih:" + "a" * 40 +
                                       "&dn=" + urllib.parse.quote("Monster - 006 [SubsES]")}).encode()
        self.assertEqual(self.releases(body, "application/x-www-form-urlencoded"),
                         ("sonarr", ["Monster - 006 [SubsES]"]))

    def test_torrent_file_name(self):
        boundary = "b0undary"
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"category\"\r\n\r\nsonarr\r\n"
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"torrents\"; filename=\"x.torrent\"\r\n"
                "Content-Type: application/x-bittorrent\r\n\r\n").encode() + torrent("Chainsaw Man S01") + \
               f"\r\n--{boundary}--\r\n".encode()
        self.assertEqual(self.releases(body, f"multipart/form-data; boundary={boundary}"),
                         ("sonarr", ["Chainsaw Man S01"]))


class GuardProxyTests(unittest.TestCase):
    def test_refused_add_never_reaches_decypharr_and_stays_refused(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = recovery["State"](Path(tmp.name) / "recovery.json")
        seen = []
        class Upstream(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"Ok.")
            def log_message(self, *args):
                pass
        guard = lambda body, content_type: "dubbed" if b"Japanese" in body else None
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        proxy = ThreadingHTTPServer(("127.0.0.1", 0), recovery["handler"](
            state, f"http://127.0.0.1:{upstream.server_port}", guard=guard))
        for server in (upstream, proxy):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
        def add(hashchar, name):
            data = urllib.parse.urlencode({"urls": f"magnet:?xt=urn:btih:{hashchar * 40}&dn={name}"}).encode()
            req = urllib.request.Request(f"http://127.0.0.1:{proxy.server_port}/api/v2/torrents/add", data=data)
            try:
                with urllib.request.urlopen(req) as response:
                    return response.status
            except urllib.error.HTTPError as error:
                return error.code
        self.assertEqual(add("a", "Japanese"), 400)
        self.assertTrue(state.denied("a" * 40))
        self.assertEqual(add("b", "Dub"), 200)
        self.assertEqual(len(seen), 1)


if __name__ == "__main__":
    unittest.main()
