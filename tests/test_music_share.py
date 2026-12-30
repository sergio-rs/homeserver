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


class ApiTests(unittest.TestCase):
    """What another app reads and asks for: nothing private in it, and no order from a page of somebody else's."""

    def setUp(self):
        MusicShareTests.setUp(self)
        self.leave("links.json", [{"url": "https://open.spotify.com/playlist/a", "name": "Night", "playlist": "p1", "seen": ["x", "y"],
                                   "waiting": [{"artist": "Rowan", "title": "Night Train", "since": 5.5, "batch": "b1"},
                                               {"artist": "Ash", "title": "Morning", "since": 5, "format": "flac"}]}])
        self.leave("better.json", {"at": 9, "ok": True, "swapped": [], "songs": [
            {"id": "aa", "artist": "Rowan", "title": "Night Train", "format": "MP3", "state": "none", "can": ["forget", "search"]},
            {"id": "bb", "artist": "Ash", "title": "Morning", "format": "MP3", "state": "queued", "can": ["forget"]}]})

    def leave(self, name, what):
        (self.data / name).write_text(json.dumps(what))

    def ask(self, path, body=None, **headers):
        if body is not None:
            headers = {"Content-Type": "application/json", "Origin": self.url, **headers}
        request = urllib.request.Request(self.url + path, headers={k.replace("_", "-"): v for k, v in headers.items() if v},
                                         data=body if body is None or isinstance(body, bytes) else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(request) as answer:
                raw = answer.read()
                return answer.status, json.loads(raw) if raw else None, answer.headers
        except urllib.error.HTTPError as error:
            raw = error.read()
            return error.code, json.loads(raw) if raw else None, error.headers

    def waiting(self, kind):
        return [file.read_text().strip() for file in (self.data / "inbox").glob("*." + kind)]

    def test_it_tells_what_is_followed_and_what_is_looked_for(self):
        said = self.ask("/api/requests")[1]
        self.assertEqual(said["followed"], [{"name": "Night", "url": "https://open.spotify.com/playlist/a", "playlist": "p1", "tracks": 2,
                                             "coming": [{"artist": "Rowan", "title": "Night Train", "since": 5}], "missing": [], "can": ["unfollow"]}])
        self.assertEqual(said["better"]["counts"],
                         {"downloading": 0, "queued": 1, "none": 1, "unsearched": 0, "wrong": 0, "unfiled": 0})
        self.assertEqual(said["checked"], {"followed": None, "better": {"at": 9, "ok": True}})

    def test_before_any_pass_each_part_is_null(self):
        (self.data / "links.json").unlink()
        (self.data / "better.json").unlink()
        said = self.ask("/api/requests")[1]
        self.assertEqual((said["followed"], said["better"], said["inbox"]), (None, None, {"waiting": [], "refused": []}))

    def test_an_answer_that_did_not_change_is_not_sent_again(self):
        tag = self.ask("/api/requests")[2]["ETag"]
        self.assertEqual(self.ask("/api/requests", If_None_Match=tag)[:2], (304, None))
        self.ask("/api/better", {"id": "aa", "do": "search"})
        self.assertEqual(self.ask("/api/requests", If_None_Match=tag)[0], 200)

    def test_an_order_waits_in_the_inbox_once_and_shows_as_pending(self):
        self.assertEqual(self.ask("/api/better", {"id": "aa", "do": "search"})[0], 204)
        self.assertEqual([json.loads(text) for text in self.waiting("better")], [{"id": "aa", "do": "search"}])
        self.assertEqual([song.get("pending") for song in self.ask("/api/requests")[1]["better"]["songs"]], ["search", None])
        self.assertEqual(self.ask("/api/better", {"id": "aa", "do": "forget"})[:2], (409, {"error": "busy"}))

    def test_an_order_the_song_does_not_take_is_refused(self):
        self.assertEqual(self.ask("/api/better", {"id": "bb", "do": "search"})[0], 409)
        self.assertEqual(self.ask("/api/better", {"id": "zz", "do": "forget"})[0], 404)
        for body in ({"id": "aa", "do": "play"}, {"id": 1, "do": "forget"}, {}, [], b"{", b"[" * 20000):
            self.assertEqual(self.ask("/api/better", body)[:2], (400, {"error": "request"}), str(body)[:40])
        self.assertEqual(self.waiting("better"), [])

    def lost(self, **changes):
        self.leave("links.json", [{"url": "https://x/a", "name": "Night", "playlist": "p1", "seen": [], "waiting": [],
                                   "missed": [{"artist": "Rowan", "title": "Morning", "duration_s": 300, "at": 7}], **changes}])
        return self.ask("/api/requests")[1]["followed"][0]["missing"][0]

    def test_a_lost_track_can_be_looked_for_again_once(self):
        song = self.lost()
        script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/music-sync.py"))
        self.assertEqual(song, {"id": script["missed_id"]({"url": "https://x/a"}, {"artist": "Rowan", "title": "Morning", "duration_s": 300}),
                                "artist": "Rowan", "title": "Morning", "at": 7, "can": ["search"]})
        order = {"url": "https://x/a", "do": "search", "id": song["id"]}
        self.assertEqual(self.ask("/api/followed", order)[0], 204)
        self.assertEqual([json.loads(text) for text in self.waiting("followed")], [order])
        link = self.ask("/api/requests")[1]["followed"][0]
        self.assertEqual((link["missing"][0]["pending"], "pending" in link), ("search", False))
        self.assertEqual(self.ask("/api/followed", order)[:2], (409, {"error": "busy"}))
        self.assertEqual(self.ask("/api/followed", {**order, "id": "zz"})[:2], (404, {"error": "song"}))

    def test_a_list_is_unfollowed_once_and_nothing_more_is_asked_of_it(self):
        song, order = self.lost(), {"url": "https://x/a", "do": "unfollow"}
        self.assertEqual(self.ask("/api/followed", order)[0], 204)
        self.assertEqual(self.ask("/api/requests")[1]["followed"][0]["pending"], "unfollow")
        self.assertEqual(self.ask("/api/followed", order)[0], 409)
        self.assertEqual(self.ask("/api/followed", {**order, "do": "search", "id": song["id"]})[0], 409)
        self.assertEqual(self.ask("/api/followed", {**order, "url": "https://x/b"})[:2], (404, {"error": "list"}))
        for body in ({"url": "https://x/a", "do": "search"}, {"url": 1, "do": "unfollow"}, {"url": "https://x/a", "do": "forget"}):
            self.assertEqual(self.ask("/api/followed", body)[:2], (400, {"error": "request"}))

    def test_without_a_playlist_yet_there_is_nowhere_to_put_a_lost_track(self):
        song = self.lost(playlist=None)
        self.assertEqual(song["can"], [])
        self.assertEqual(self.ask("/api/followed", {"url": "https://x/a", "do": "search", "id": song["id"]})[0], 409)

    def test_a_link_is_taken_once(self):
        link = {"url": "https://music.youtube.com/playlist?list=PL_ab&si=who"}
        self.assertEqual(self.ask("/api/links", link)[0], 204)
        self.assertEqual(self.waiting("url"), ["https://music.youtube.com/playlist?list=PL_ab"])
        self.assertEqual(self.ask("/api/requests")[1]["inbox"]["waiting"][0]["url"], self.waiting("url")[0])
        self.assertEqual(self.ask("/api/links", link)[:2], (409, {"error": "followed"}))
        self.assertEqual(self.ask("/api/links", {"url": "https://open.spotify.com/playlist/a"})[0], 409)
        self.assertEqual(self.ask("/api/links", {"url": "a song"})[:2], (400, {"error": "link"}))
        self.assertEqual(self.ask("/api/links", {"url": None})[:2], (400, {"error": "request"}))

    def test_a_page_somebody_else_made_can_order_nothing(self):
        order = {"id": "aa", "do": "forget"}
        for headers in ({"Origin": "https://example.com"}, {"Origin": None}, {"Origin": "null"}, {"Content_Type": None},
                        {"Content_Type": "text/plain"}):
            sent = {name.replace("_", "-"): value for name, value in headers.items()}
            body = {"Content-Type": "application/json", "Origin": self.url, **sent}
            request = urllib.request.Request(self.url + "/api/better", json.dumps(order).encode(),
                                             {k: v for k, v in body.items() if v})
            with self.assertRaises(urllib.error.HTTPError) as refused:
                urllib.request.urlopen(request)
            self.assertEqual(refused.exception.code, 403, headers)
        self.assertEqual(self.waiting("better"), [])

    def test_a_file_that_is_not_an_order_breaks_nothing(self):
        (self.data / "inbox").mkdir()
        for n, text in enumerate(("[", "{}", "[]", '{"id": [], "do": "forget"}')):
            (self.data / f"inbox/{n}.better").write_text(text)
        (self.data / "inbox/8.followed").write_text('{"do": "search", "url": "https://x/a"}')
        (self.data / "inbox/9.better").write_bytes(b"\xff\xfe")
        self.assertEqual(self.ask("/api/requests")[0], 200)
        self.assertEqual(self.ask("/api/better", {"id": "aa", "do": "forget"})[0], 204)

    def test_a_full_inbox_says_so(self):
        for n in range(G["MAX_WAITING"]):
            app["save"](f"https://open.spotify.com/playlist/{n}")
        self.assertEqual(self.ask("/api/better", {"id": "aa", "do": "forget"})[:2], (503, {"error": "full"}))


if __name__ == "__main__":
    unittest.main()
