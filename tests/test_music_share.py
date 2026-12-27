"""music-share: the page and manifest a phone installs, and only playlist links reaching the inbox."""
import json
import runpy
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
import http.server
from pathlib import Path

app = runpy.run_path(str(Path(__file__).resolve().parents[1] / "services/music-share/app.py"))
G = app["save"].__globals__


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class MusicShareTests(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp())
        G["DATA"] = self.data
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), app["Handler"])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.addCleanup(self.server.shutdown)

    def share(self, **fields):
        request = urllib.request.Request(self.url + "/share", data=urllib.parse.urlencode(fields).encode())
        try:
            urllib.request.build_opener(NoRedirect).open(request)
        except urllib.error.HTTPError as error:
            return error.code, error.headers.get("Location")

    def inbox(self):
        return [file.read_text() for file in sorted((self.data / "inbox").glob("*"))] if (self.data / "inbox").exists() else []

    def test_a_shared_playlist_lands_in_the_inbox_without_the_sharers_mark(self):
        shared = self.share(title="Night", text="Listen: https://music.youtube.com/playlist?list=PL_ab-12&si=who")
        self.assertEqual(shared, (303, "/?ok"))
        self.assertEqual(self.inbox(), ["https://music.youtube.com/playlist?list=PL_ab-12\n"])
        self.assertTrue(all(file.suffix == ".url" for file in (self.data / "inbox").iterdir()))

    def test_spotify_and_deezer_playlists_are_taken(self):
        self.assertEqual(self.share(url="https://open.spotify.com/playlist/37i9dQ?si=x")[1], "/?ok")
        self.assertEqual(self.share(url="https://www.deezer.com/en/playlist/908622995")[1], "/?ok")
        self.assertEqual(sorted(self.inbox()), ["https://open.spotify.com/playlist/37i9dQ\n",
                                                "https://www.deezer.com/en/playlist/908622995\n"])

    def test_anything_else_is_refused(self):
        for text in ("https://music.youtube.com/watch?v=abc&list=RDabc", "https://example.com/playlist?list=PL1",
                     "http://music.youtube.com/playlist?list=PL1", "a song I like", ""):
            self.assertEqual(self.share(text=text), (303, "/?bad"), text)
        self.assertEqual(self.inbox(), [])

    def test_a_video_is_a_set_only_when_sets_are_on(self):
        self.assertEqual(self.share(text="https://music.youtube.com/watch?v=abc_DEF-123&si=who"), (303, "/?bad"))
        G["SETS"] = True
        self.addCleanup(G.__setitem__, "SETS", False)
        self.assertEqual(self.share(text="https://music.youtube.com/watch?v=abc_DEF-123&si=who"), (303, "/?set"))
        self.assertEqual(self.share(url="https://youtu.be/abc_DEF-123?t=5"), (303, "/?set"))
        self.assertEqual(self.share(text="https://music.youtube.com/playlist?list=PL1"), (303, "/?ok"))
        self.assertEqual(self.share(text="https://example.com/watch?v=abc_DEF-123"), (303, "/?bad"))
        files = sorted((file.suffix, file.read_text()) for file in (self.data / "inbox").iterdir())
        self.assertEqual(files, [(".set", "https://www.youtube.com/watch?v=abc_DEF-123\n")] * 2
                         + [(".url", "https://music.youtube.com/playlist?list=PL1\n")])

    def test_the_page_lists_what_is_followed(self):
        (self.data / "links.json").write_text(json.dumps([
            {"name": "Night <b>", "seen": ["a", "b", "c"], "waiting": [{"artist": "x", "title": "y"}]}]))
        page = urllib.request.urlopen(self.url + "/").read().decode()
        self.assertIn("Night &lt;b&gt;", page)
        self.assertIn("3 tracks · 1 downloading", page)

    def test_the_manifest_puts_it_in_the_share_menu(self):
        manifest = json.loads(urllib.request.urlopen(self.url + "/manifest.webmanifest").read())
        target = manifest["share_target"]
        self.assertEqual((target["action"], target["method"]), ("/share", "POST"))
        self.assertEqual(target["params"], {"title": "title", "text": "text", "url": "url"})
        for icon in manifest["icons"]:
            self.assertTrue(urllib.request.urlopen(self.url + icon["src"]).read().startswith(b"\x89PNG"))
        self.assertIn(b'name="url"', urllib.request.urlopen(self.url + "/").read())


if __name__ == "__main__":
    unittest.main()
