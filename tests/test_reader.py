"""scripts/reader.py: which series and volume "send kobo frieren 3" means, and what it asks Kavita for.
The series below are what Kavita 0.9.1 made of this library's folder names in a scan: it doesn't know the
Spanish "Tomo", so a volume is a chapter of a series named "<Serie> - Tomo"."""
import json
import runpy
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
reader = runpy.run_path(str(ROOT / "scripts/reader.py"))
LOOSE = -100000


def series(id, name, folder):
    return {"id": id, "name": name, "localizedName": "", "originalName": name, "folderPath": folder, "libraryId": 1}


SERIES = [
    series(1, "Bleach - Tomo", "/manga/Bleach"),
    series(2, "Shinotori - Tomo", "/manga/Shinitori"),
    series(3, "Arco", "/manga/Solo Leveling"),
    series(4, "JoJo's Bizarre Adventure - Tomo", "/manga/JoJo’s"),
    series(5, "Frieren - Tomo", "/manga/Frieren"),
    series(6, "Kimetsu no Yaiba - Tomo", "/manga/Kimetsu no Yaiba"),
    series(7, "El nombre del viento", "/books/El nombre del viento (Patrick Rothfuss)"),
    {**series(8, "Frieren", "/chapters/mangas/MangaDex (ES)"), "libraryId": 2},
]


def chapters(*numbers, volume_id=100):
    return [{"id": volume_id, "minNumber": LOOSE, "chapters": [{"id": volume_id + n, "minNumber": n} for n in numbers]}]


VOLUMES = {1: chapters(1, 2), 2: chapters(2, volume_id=200), 3: chapters(1, 2, volume_id=300), 4: chapters(1, volume_id=400),
           5: chapters(3, 4, volume_id=500), 6: chapters(1, volume_id=600),
           7: [{"id": 700, "minNumber": 1, "chapters": [{"id": 701, "minNumber": LOOSE}]}],
           8: chapters(120, 121, volume_id=800)}


def picked(query, number):
    found, item = reader["pick"](query, number, SERIES, VOLUMES.__getitem__)
    return found["id"], item[0], item[-1]["id"]


class MatchTests(unittest.TestCase):
    def test_the_folder_quirks_and_spelling_find_the_series(self):
        for query, number, id in [("frieren", 3, 5), ("Frieren", 3, 5), ("jojos", 1, 4), ("JoJo’s", 1, 4),
                                  ("jojo's bizarre adventure", 1, 4), ("shinitori", 2, 2), ("shinotori", 2, 2),
                                  ("solo leveling", 1, 3), ("kimetsu", 1, 6), ("kimetsu no yaiva", 1, 6),
                                  ("el nombre del viento", 1, 7), ("nombre del viento", 1, 7)]:
            with self.subTest(query):
                self.assertEqual(picked(query, number)[0], id)

    def test_accents_and_case_do_not_matter(self):
        self.assertEqual(reader["normalize"]("Capítulo ÁRBOL"), reader["normalize"]("capitulo arbol"))
        self.assertEqual(reader["normalize"]("JoJo’s - Tomo"), "jojos")

    def test_a_tomo_kavita_read_as_a_chapter_is_sent_as_that_chapter(self):
        self.assertEqual(picked("frieren", 3), (5, "chapter", 503))

    def test_a_real_volume_is_sent_whole(self):
        self.assertEqual(picked("el nombre del viento", 1), (7, "volume", 700))

    def test_two_series_with_one_name_are_told_apart_by_the_number(self):
        self.assertEqual(picked("frieren", 120), (8, "chapter", 920))

    def test_nothing_close_says_so_instead_of_sending_something_else(self):
        for query in ("naruto", "one piece", "bleac h full color extra"):
            with self.subTest(query), self.assertRaises(SystemExit) as e:
                reader["pick"](query, 1, SERIES, VOLUMES.__getitem__)
            self.assertIn("No series like", str(e.exception))

    def test_a_number_the_series_lacks_says_so(self):
        with self.assertRaises(SystemExit) as e:
            reader["pick"]("frieren", 9, SERIES, VOLUMES.__getitem__)
        self.assertIn("none has a volume or chapter 9", str(e.exception))


class FakeKavita(BaseHTTPRequestHandler):
    calls, lists = [], []

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.do_POST()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        path = self.path.split("?")[0]
        FakeKavita.calls.append((self.command, path, body, self.headers.get("Authorization")))
        if path == "/api/Plugin/authenticate":
            answer = {"token": "t0ken"} if "apiKey=good" in self.path else None
        elif path == "/api/Series/all-v2":
            answer = SERIES
        elif path == "/api/Series/volumes":
            answer = VOLUMES[int(self.path.rsplit("=", 1)[1])]
        elif path == "/api/ReadingList/lists":
            answer = FakeKavita.lists
        elif path == "/api/ReadingList/create":
            FakeKavita.lists.append({"id": 41 + len(FakeKavita.lists), "title": body["title"]})
            answer = FakeKavita.lists[-1]
        else:
            answer = "Reading List updated"
        if answer is None:
            self.send_response(401)
            self.end_headers()
            return
        data = (answer if isinstance(answer, str) else json.dumps(answer)).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class SendTests(unittest.TestCase):
    def setUp(self):
        FakeKavita.calls, FakeKavita.lists = [], []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeKavita)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def writes(self):
        return [(path, body) for method, path, body, _ in FakeKavita.calls if path.startswith("/api/ReadingList/") and path != "/api/ReadingList/lists"]

    def test_send_makes_the_list_once_and_adds_the_volume_to_it(self):
        kavita = reader["Kavita"](self.url, "good")
        self.assertIn("Kobo list", reader["send"](kavita, "kobo", "frieren", 3))
        reader["send"](kavita, "kobo", "frieren", 4)
        self.assertEqual(self.writes(), [
            ("/api/ReadingList/create", {"title": "Kobo"}),
            ("/api/ReadingList/update-by-chapter", {"readingListId": 41, "seriesId": 5, "volumeId": 500, "chapterId": 503}),
            ("/api/ReadingList/update-by-chapter", {"readingListId": 41, "seriesId": 5, "volumeId": 500, "chapterId": 504}),
        ])
        self.assertTrue(all(auth == "Bearer t0ken" for _, path, _, auth in FakeKavita.calls if path != "/api/Plugin/authenticate"))

    def test_each_device_has_its_own_list(self):
        kavita = reader["Kavita"](self.url, "good")
        reader["send"](kavita, "kindle", "el nombre del viento", 1)
        reader["send"](kavita, "kobo", "el nombre del viento", 1)
        self.assertEqual([l["title"] for l in FakeKavita.lists], ["Kindle", "Kobo"])
        self.assertIn(("/api/ReadingList/update-by-volume", {"readingListId": 42, "seriesId": 7, "volumeId": 700}), self.writes())

    def test_a_wrong_key_and_an_unreachable_kavita_end_with_a_message(self):
        for url, key, said in [(self.url, "bad", "Kavita said 401"), ("http://127.0.0.1:9", "good", "Can't reach Kavita")]:
            with self.subTest(said), self.assertRaises(SystemExit) as e:
                reader["main"].__globals__["os"].environ.update({"KAVITA_URL": url, "KAVITA_API_KEY": key})
                reader["main"](["send", "kobo", "frieren", "3"])
            self.assertIn(said, str(e.exception))

    def test_a_failed_sign_in_does_not_print_the_key(self):
        reader["main"].__globals__["os"].environ.update({"KAVITA_URL": self.url, "KAVITA_API_KEY": "s3cret-key"})
        with self.assertRaises(SystemExit) as e:
            reader["main"](["send", "kobo", "frieren", "3"])
        self.assertIn("/api/Plugin/authenticate", str(e.exception))
        self.assertNotIn("s3cret-key", str(e.exception))

    def tearDown(self):
        for k in ("KAVITA_URL", "KAVITA_API_KEY"):
            reader["main"].__globals__["os"].environ.pop(k, None)


if __name__ == "__main__":
    unittest.main()
