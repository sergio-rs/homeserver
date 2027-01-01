"""Friends: the public form gives nothing away, only you decide, and the accounts are exactly what you allowed."""
import http.server
import json
import os
import re
import runpy
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
page = runpy.run_path(str(ROOT / "services/friends/app.py"))
host = runpy.run_path(str(ROOT / "scripts/friends.py"))
G = page["join"].__globals__
CODE, OTHER = "A" * 22, "B" * 22
SHARE = "https://login.tailscale.com/admin/invite/abc123"
OWNER = "me@example.com"
FOLDERS = ("links", "accounts", "invites", "requests", "decisions", "people", "results")


def folder():
    data = Path(tempfile.mkdtemp())
    for name in FOLDERS:
        (data / name).mkdir()
    return data


def put(data, where, code, value):
    (data / where / f"{page['id_of'](code)}.json").write_text(json.dumps(value))


def got(data, where, code):
    path = data / where / f"{page['id_of'](code)}.json"
    return json.loads(path.read_text()) if path.exists() else None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class PageTests(unittest.TestCase):
    def setUp(self):
        self.data = G["DATA"] = folder()
        G["ROLE"], G["TAILNET"], G["OWNER"], G["NAME"] = "join", "example.ts.net", OWNER, "Ohara"
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), page["Handler"])
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.host = f"127.0.0.1:{server.server_port}"

    def ask(self, path="/", fields=None, **headers):
        request = urllib.request.Request(f"http://{self.host}{path}", headers={k.replace("_", "-"): v for k, v in headers.items()},
                                         data=urllib.parse.urlencode(fields, doseq=True).encode() if fields is not None else None)
        try:
            with urllib.request.build_opener(NoRedirect).open(request) as reply:
                return reply.status, reply.read().decode(), reply.headers
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode(), error.headers

    def open(self, code=CODE, **fields):
        """What the page's script does with the code after the #."""
        return self.ask("/", {"code": code, **fields})

    def invite(self, code=CODE, created=None):
        created = created or time.time()
        put(self.data, "links", code, {"code": code, "label": "Ana <3", "created": created})
        put(self.data, "invites", code, {"created": created})

    def yours(self, fields=None, **headers):
        G["ROLE"] = "admin"
        return self.ask("/", fields, **{"x_tsdproxy_username": OWNER, "Origin": f"https://{self.host}", **headers})

    def test_without_a_link_there_is_nothing_and_nothing_is_written(self):
        self.invite(OTHER, created=1)  # too old
        for path in ("/", "/" + CODE, "/people/setup", "/%2e%2e/people/setup"):
            status, body, _ = self.ask(path)
            self.assertNotIn("<form", body)
            self.assertNotIn("Ohara", body)  # nor whose it is
        for code in ("", CODE, OTHER, "../people/setup", page["id_of"](OTHER)):
            status, body, _ = self.open(code, user="ana", service=["films"])
            self.assertEqual((status, "<form" in body), (404, False), code)
        self.assertEqual(list((self.data / "requests").iterdir()), [])

    def test_the_code_is_in_no_address_and_no_file_the_form_can_read(self):
        self.yours({"action": "invite", "label": "Eve"})
        file, = (self.data / "links").iterdir()
        code = json.loads(file.read_text())["code"]
        self.assertIn(f"https://join.example.ts.net/#{code}", self.yours()[1])
        G["ROLE"] = "join"
        self.open(code, user="eve", service=["films"])
        for name in ("invites", "requests", "results"):
            for path in (self.data / name).iterdir():
                self.assertNotIn(code, str(path) + path.read_text())
                self.assertNotIn("Eve", path.read_text())

    def test_the_form_takes_one_request_and_keeps_the_first(self):
        self.invite()
        self.assertIn("<form", self.open()[1])
        self.assertEqual(self.open(user="ana", service=["films", "requests", "root"])[0], 200)
        self.open(user="eve", service=["books"])
        self.assertEqual(got(self.data, "requests", CODE), {"user": "ana", "services": ["films", "requests"]})
        self.assertNotIn("<form", self.open()[1])

    def test_only_what_you_offer_is_in_the_form(self):
        self.invite()
        (self.data / "results/setup.json").write_text('{"missing": ["films", "requests"]}')
        body = self.open()[1]
        self.assertEqual([s in body for s in ('value="films"', 'value="requests"', 'value="books"')], [False, False, True])
        self.assertEqual(self.open(user="ana", service=["films"])[0], 422)
        self.open(user="ana", service=["films", "books"])
        self.assertEqual(got(self.data, "requests", CODE)["services"], ["books"])

    def test_one_service_alone_needs_no_choosing(self):
        self.invite()
        (self.data / "results/setup.json").write_text('{"missing": ["films", "requests"]}')
        body = self.open()[1]
        self.assertNotIn('type="checkbox"', body)
        self.assertIn('type="hidden" name="service" value="books"', body)

    def test_asking_for_titles_is_not_offered_without_films(self):
        self.invite()
        (self.data / "results/setup.json").write_text('{"missing": ["films"]}')
        self.assertNotIn('value="requests"', self.open()[1])
        (self.data / "results/setup.json").write_text('{"missing": ["films", "books"]}')
        self.assertEqual(self.open()[0], 404)

    def test_each_password_says_if_it_expired(self):
        self.invite()
        now = time.time()
        put(self.data, "results", CODE, {"state": "ready", "box": page["seal"](CODE, {
            "user": "ana", "services": ["films", "books"], "passwords": {"films": "old-one", "books": "new-one"},
            "until": {"films": now - 1, "books": now + 60}, "invites": {"films": SHARE, "books": SHARE}})})
        body = self.open()[1]
        self.assertEqual((body.count(page["T"]["expired"]), body.count("••••••••")), (1, 1))

    def test_your_welcome_is_shown_as_text_and_only_with_a_link(self):
        self.invite()
        G["TEXT"] = "Come <b>aboard</b>"
        self.addCleanup(G.update, TEXT="")
        self.assertIn("Come &lt;b&gt;aboard&lt;/b&gt;", self.open()[1])
        self.assertNotIn("aboard", self.ask("/")[1])

    def test_the_page_looks_again_by_itself_only_while_something_is_coming(self):
        self.invite()
        put(self.data, "requests", CODE, {"user": "ana", "services": ["books"]})
        for state, live in (("waiting", True), ("working", True), ("no", False), ("gone", False)):
            put(self.data, "results", CODE, {"state": state})
            self.assertEqual("data-live" in self.open()[1], live, state)

    def test_a_bad_answer_is_explained_and_not_kept(self):
        self.invite()
        for fields in ({"user": "a b", "service": ["films"]}, {"user": "../x", "service": ["films"]}, {"user": "José", "service": ["films"]},
                       {"user": "ana"}, {"user": "ana", "service": ["requests"]}):
            status, body, _ = self.open(**fields)
            self.assertEqual((status, 'role="alert"' in body), (422, True), fields)
        self.assertNotIn("<script>x", self.open(user='"><script>x', service=["films"])[1])
        self.assertIsNone(got(self.data, "requests", CODE))
        self.assertEqual(self.open(user="a" * 5000)[0], 413)

    def result(self, until):
        return {"state": "ready", "box": page["seal"](CODE, {
            "user": "ana", "services": ["films", "requests"], "passwords": {"films": "abcd-efgh"},
            "until": {"films": until, "requests": until}, "invites": {"films": SHARE, "requests": SHARE + "2"}})}

    def test_the_steps_open_with_the_link_and_the_passwords_when_asked_for(self):
        self.invite(created=1)  # an answered link outlives its 14 days
        put(self.data, "results", CODE, self.result(time.time() + 60))
        status, body, headers = self.open()
        self.assertEqual(status, 200)
        self.assertNotIn("abcd-efgh", body)
        self.assertIn(SHARE, body)
        self.assertIn("https://jellyfin.example.ts.net", body)
        self.assertNotIn("kavita", body.lower())
        self.assertEqual((headers["Cache-Control"], headers["Referrer-Policy"]), ("no-store", "no-referrer"))
        self.assertIn("abcd-efgh", self.open(show="1")[1])

    def test_your_own_page_over_the_books_is_what_they_open(self):
        self.invite()
        put(self.data, "results", CODE, {"state": "ready", "box": page["seal"](CODE, {
            "user": "ana", "services": ["books"], "passwords": {"books": "abcd-efgh"}, "until": {"books": time.time() + 60},
            "invites": {"books": SHARE}, "front": {"machine": "library", "invite": SHARE + "9"}})})
        body = self.open()[1]
        self.assertIn(f'href="https://library.example.ts.net/#{CODE}"', body)
        self.assertNotIn('href="https://kavita', body)
        self.assertEqual((f'href="{SHARE}9"' in body, f'href="{SHARE}"' in body), (True, True))
        self.assertEqual(("abcd-efgh" in body, "<details>" in body), (False, True))
        shown = self.open(show="1")[1]
        self.assertEqual(("abcd-efgh" in shown, "<details open>" in shown), (True, True))

    def test_your_page_on_the_internet_needs_nothing_installed(self):
        """Only what still needs Tailscale has its steps, and Kavita's details wait for whoever wants another app."""
        self.invite()
        def ready(services, kavita=SHARE, **fields):
            put(self.data, "results", CODE, {"state": "ready", "box": page["seal"](CODE, {
                "user": "ana", "services": services, "passwords": {s: "abcd-efgh" for s in services if s != "books" or kavita},
                "until": {s: time.time() + 60 for s in services}, "invites": {"films": SHARE + "2", "books": kavita}, "front": {"machine": "library", "invite": SHARE + "9"}, "door": "https://books.example.com"})})
            return self.open(**fields)[1]
        opens = f'href="https://books.example.com/#{CODE}"'
        alone = ready(["books"], kavita="")
        self.assertIn(opens, alone)
        for not_there in ("tailscale", "kavita", "<details", "<ol", "abcd-efgh", 'name="show"', 'href=""'):
            self.assertNotIn(not_there, alone.lower())
        other = ready(["books"])
        self.assertEqual((opens in other, "<details>" in other, f'href="{SHARE}"' in other, "<ol" in other, "abcd-efgh" in other), (True, True, True, False, False))
        self.assertIn("abcd-efgh", ready(["books"], show="1").split("<details open>")[1])
        both = ready(["films", "books"])
        self.assertLess(both.index(opens), both.index("<ol"), "the books come first")
        steps = both.split("<ol")[1]
        self.assertEqual((f'href="{SHARE}2"' in steps, f'href="{SHARE}"' in steps, both.count("tailscale.com/download")), (True, False, 1))

    def test_a_password_past_its_week_never_shows(self):
        """Even if the host hasn't run since to erase it."""
        self.invite()
        put(self.data, "results", CODE, self.result(time.time() - 1))
        self.assertNotIn("abcd-efgh", self.open(show="1")[1])

    def test_what_a_friend_gets_is_locked(self):
        box = self.result(1)["box"]
        self.assertEqual(page["unseal"](CODE, box)["user"], "ana")
        self.assertNotIn(b"ana", bytes.fromhex(box))
        for code, text in ((OTHER, box), (CODE, box[:-1] + "%x" % (int(box[-1], 16) ^ 1)), (CODE, "%x" % (int(box[0], 16) ^ 1) + box[1:])):
            with self.assertRaises(ValueError):
                page["unseal"](code, text)

    def test_your_page_is_only_yours(self):
        self.invite()
        for name in ("", "guest@example.com", "me@example.com.evil"):
            for fields in (None, {"action": "invite", "label": "Eve"}):
                status, body, _ = self.yours(fields, x_tsdproxy_username=name)
                self.assertEqual((status, "Ana" in body), (403, False), name)
        G["OWNER"] = ""  # not set: nobody, not even somebody without a name
        self.assertEqual(self.yours(x_tsdproxy_username="")[0], 403)
        self.assertEqual(len(list((self.data / "links").iterdir())), 1)

    def person(self, **more):
        self.invite()
        put(self.data, "people", CODE, {"user": "ana", "asked": ["films", "books"], "state": "waiting", "services": [], **more})

    def press(self, **fields):
        return self.yours({"id": page["id_of"](CODE), **fields})

    def test_your_page_shows_the_request_and_writes_what_you_ticked(self):
        self.person()
        (self.data / "people/setup.json").write_text('{"missing": ["books"]}')
        body = self.yours()[1]
        self.assertIn("Ana &lt;3", body)
        self.assertRegex(body, r'value="books" disabled')
        self.assertEqual(self.press(action="allow", service="films")[0], 303)
        self.assertEqual(got(self.data, "decisions", CODE), {"services": ["films"]})

    def test_a_chat_gets_a_picture_and_the_tab_an_icon(self):
        for role in ("join", "admin"):
            G["ROLE"] = role
            for path, kind, start in (("/icon.svg", "image/svg+xml", b"<svg"), ("/icon.png", "image/png", b"\x89PNG"), ("/preview.jpg", "image/jpeg", b"\xff\xd8")):
                with urllib.request.urlopen(f"http://{self.host}{path}") as reply:
                    data = reply.read()
                    self.assertEqual((reply.headers["Content-Type"], int(reply.headers["Content-Length"])), (kind, len(data)))
                    self.assertTrue(data.startswith(start))
                    self.assertLess(len(data), 300_000, "WhatsApp shows no picture over 300 KB")
        G["ROLE"] = "join"
        body = self.ask()[1]
        self.assertIn('property="og:image" content="https://join.example.ts.net/preview.jpg"', body)
        self.assertIn('href="/icon.svg"', body)
        self.assertNotIn("Ohara", body)
        self.assertEqual(self.ask("/preview.png")[0], 404)

    def test_a_folder_of_your_own_goes_over_its_look_file_by_file(self):
        own = Path(tempfile.mkdtemp())
        for name, text in {"look.css": ":root{--bg:#123456}@font-face{font-family:Own;src:url(own.woff2)}", "own.woff2": "wOF2", "scene.svg": '<svg class="scene own"></svg>',
                           "preview.json": '{"en": "A \\"tree\\"", "es": "Un árbol"}', "notes.txt": "mine"}.items():
            (own / name).write_text(text)
        def served(look):
            with unittest.mock.patch.dict(os.environ, {"LOOK": str(look)}):
                other = runpy.run_path(str(ROOT / "services/friends/app.py"))
            other["join"].__globals__.update(DATA=self.data, TAILNET="example.ts.net")
            with unittest.mock.patch.dict(G, {name: other[name] for name in ("PICTURES", "PREVIEW", "SCENE", "STYLE", "BAR")}):
                return self.ask()[1], self.ask("/own.woff2"), [self.ask(f"/{name}")[0] for name in ("icon.svg", "notes.txt", "look.css", "preview.json", "scene.svg")], other["PICTURES"]["/icon.png"]
        body, font, others, icon = served(own)
        for part in ('name="theme-color" content="#123456"', 'class="scene own"', "url(own.woff2)", 'og:image:alt" content="A &quot;tree&quot;"'):
            self.assertIn(part, body)
        self.assertEqual((font[0], font[2]["Content-Type"], font[1]), (200, "font/woff2", "wOF2"))
        self.assertEqual((others, icon), ([200, 404, 404, 404, 404], page["PICTURES"]["/icon.png"]), "what it doesn't have is the default's, and nothing else is served")
        self.assertIn("font-src 'self'", self.ask()[2]["Content-Security-Policy"])
        body, font, *_ = served(own / "none")
        self.assertIn('name="theme-color" content="#0b1622"', body)
        self.assertEqual(font[0], 404)

    def test_each_page_speaks_the_browsers_language(self):
        self.invite()
        en, es = page["EN"], page["ES"]
        for accept, words in (("es-ES,es;q=0.9,en;q=0.8", es), ("en-GB,en;q=0.9,es;q=0.8", en), ("gl,es;q=0.9,en;q=0.8", es), ("en;q=0.1, es;q=0.5", es),
                              ("es;q=0,en", en), ("fr-FR,fr;q=0.9", en), ("*", en), ("es;q=x", en), (";;,,q", en),
                              ("fr,\tes;q=0.9", es), ("en;q=0.9,es;q=1.1", en)):
            with self.subTest(accept):
                self.assertIn(words["send"], self.ask("/", {"code": CODE}, Accept_Language=accept)[1])
                body = self.ask("/", Accept_Language=accept)[1]
                self.assertIn(page["e"](words["nothing"]), body)
                self.assertIn(f'<html lang="{"es" if words is es else "en"}">', body)
        for words in (es, en):  # a chat's preview says no language
            with unittest.mock.patch.object(type(page["T"]), "words", words):
                self.assertIn(words["invite"], self.ask("/")[1])
        G["ROLE"] = "admin"
        self.assertIn(es["title_admin"], self.ask("/", Accept_Language="es", X_TSDProxy_Username=OWNER)[1])
        self.assertIn(en["title_admin"], self.ask("/", Accept_Language="en", X_TSDProxy_Username=OWNER)[1])

    def test_with_one_service_your_page_has_no_boxes(self):
        self.person(asked=["books"])
        (self.data / "people/setup.json").write_text('{"missing": ["films", "requests"]}')
        body = self.yours()[1]
        self.assertNotIn('type="checkbox"', body)
        self.assertIn('type="hidden" name="service" value="books"', body)
        put(self.data, "people", CODE, {"user": "ana", "asked": ["books"], "state": "ready", "services": ["books"]})
        body = self.yours()[1]
        self.assertNotIn('value="allow"', body)
        self.assertIn('value="none"', body)

    def boxes(self):
        """What the first card would send: the ticked boxes that aren't disabled."""
        return re.findall(r'value="(films|requests|books)" checked>', self.yours()[1])

    def test_a_ticked_box_is_always_one_that_can_be_sent(self):
        everything = ["films", "requests", "books"]
        self.person(asked=everything)
        (self.data / "people/setup.json").write_text('{"missing": ["films"]}')
        self.assertEqual(self.boxes(), ["books"])
        self.assertNotRegex(self.yours()[1], "checked disabled")
        self.person(state="ready", services=["films"], error="down", wanted=everything)
        (self.data / "people/setup.json").write_text('{"missing": ["films", "books"]}')
        self.assertEqual(self.boxes(), ["films", "requests"])
        self.assertNotRegex(self.yours()[1], "checked disabled")

    def test_a_link_without_a_name_doesnt_break_your_page(self):
        self.invite()
        put(self.data, "links", CODE, {"code": CODE, "label": "", "created": time.time()})
        self.assertEqual(self.yours()[0], 200)

    def test_nothing_ticked_is_not_a_removal(self):
        self.person()
        self.press(action="allow")
        self.assertIsNone(got(self.data, "decisions", CODE))
        self.press(action="none")
        self.assertEqual(got(self.data, "decisions", CODE), {"services": []})

    def test_a_failed_removal_offers_only_the_removal(self):
        self.person(state="ready", services=["books"], error="down", wanted=[])
        body = self.yours()[1]
        self.assertNotIn('value="allow"', body)
        self.assertIn('value="none"', body)

    def test_another_site_cant_press_your_buttons(self):
        for origin in ("", "https://evil.example", "null"):
            self.assertEqual(self.yours({"action": "invite", "label": "Eve"}, Origin=origin)[0], 403)
        self.assertEqual(list((self.data / "links").iterdir()), [])
        self.invite()
        self.press(action="cancel")
        self.assertEqual([*(self.data / "links").iterdir(), *(self.data / "invites").iterdir()], [])

    def test_the_public_page_has_none_of_yours(self):
        self.ask("/", {"action": "invite", "label": "Eve"}, Origin=f"https://{self.host}", x_tsdproxy_username=OWNER)
        self.assertEqual(list((self.data / "links").iterdir()), [])

    def test_both_languages_have_the_same_words(self):
        self.assertEqual(page["ES"].keys(), page["EN"].keys())


class App:
    """An app that can be down, stop half way, or do it and lose the answer."""
    def __init__(self, name, log):
        self.name, self.log, self.people, self.down, self.half, self.lost, self.during, self.linked = name, log, {}, False, False, False, None, []

    def check(self):
        if self.down:
            raise RuntimeError(f"{self.name} is down")

    def taken(self, person):
        self.check()
        return any(user == person["user"] for user, _ in self.people.values()) if self.name != "requests" else person["films"] in self.linked

    def find(self, person, password):
        self.check()
        if self.name == "requests" and not person["films"]:
            raise AssertionError("asked for nobody's account")
        return next((id for id, (_, owner) in self.people.items() if owner == person["id"]), None)

    def add(self, person, password, note):
        self.check()
        id = f"{self.name}{len(self.log)}"
        self.people[id] = (person["user"], person["id"])
        self.log.append(("add", self.name))
        if self.during:
            self.during()
        if self.lost:
            raise RuntimeError(f"{self.name} didn't answer")
        note(id)
        if self.half:
            raise RuntimeError(f"{self.name} stopped half way")

    def close(self):
        self.log.append(("close", self.name))

    def remove(self, id):
        self.check()
        self.people.pop(id, None)
        self.log.append(("remove", self.name))


class AccountsTests(unittest.TestCase):
    def setUp(self):
        self.data, self.log, self.alerts, self.clock = folder(), [], [], 1000
        self.apps = {s: App(s, self.log) for s in host["SHARES"]}
        self.env = {"TS_TAILNET": "example.ts.net", "SEERR_API_KEY": "x", **{key: SHARE for key in host["SHARES"].values()}}
        self.friends = host["Friends"](self.data, self.env, {s: lambda a=a: a for s, a in self.apps.items()},
                                       self.alerts.append, lambda: self.clock)
        self.friend(CODE, "Ana")

    def friend(self, code, label, user="ana"):
        put(self.data, "links", code, {"code": code, "label": label, "created": 900})
        put(self.data, "requests", code, {"user": user, "services": ["films", "requests", "books"]})

    def seen(self, code=CODE):
        result = got(self.data, "results", code)
        return got(self.data, "people", code), result, page["unseal"](code, result["box"]) if "box" in result else {}

    def answer(self, *services):
        put(self.data, "decisions", CODE, {"services": list(services)})
        self.friends.apply()
        self.assertEqual(list((self.data / "decisions").iterdir()), [])
        return self.seen()

    def has(self):
        return {s for s, app in self.apps.items() if app.people}

    def test_a_request_is_told_once_and_makes_nothing(self):
        self.friends.apply()
        self.friends.apply()
        self.assertEqual([a["title"] for a in self.alerts], ["Ana asks for access"])
        self.assertEqual(self.alerts[0]["click"], "https://friends.example.ts.net")
        self.assertEqual((self.log, self.seen()[1]), ([], {"state": "waiting"}))

    def test_a_page_over_the_books_set_later_reaches_the_links_already_sent(self):
        self.assertIsNone(self.answer("films", "books")[2]["front"])
        until = self.seen()[2]["until"]
        self.clock += 60
        self.env.update(FRIENDS_BOOKS_PAGE="library", FRIENDS_INVITE_BOOKS_PAGE=SHARE + "9")
        self.friends.apply()
        self.assertEqual((self.seen()[2]["front"], self.seen()[2]["until"]), ({"machine": "library", "invite": SHARE + "9"}, until))
        for bad in ({"FRIENDS_BOOKS_PAGE": "evil.example/x"}, {"FRIENDS_INVITE_BOOKS_PAGE": "https://evil.example"}, {"FRIENDS_BOOKS_PAGE": ""}):
            self.assertIsNone(host["books_page"]({**self.env, **bad}), bad)
        before = self.seen()[1]
        self.friends.apply()
        self.assertEqual(self.seen()[1], before, "nothing changed: nothing is written again")
        self.assertIsNone(self.answer("films")[2]["front"])

    def test_a_page_on_the_internet_offers_the_books_without_kavitas_invite(self):
        self.env.update(FRIENDS_INVITE_KAVITA="", FRIENDS_BOOKS_PAGE="library", FRIENDS_INVITE_BOOKS_PAGE=SHARE + "9", FRIENDS_BOOKS_DOOR="https://Books.example.com/")
        given = self.answer("films", "books")[2]
        self.assertEqual((given["door"], given["front"], given["services"]), ("https://books.example.com", {"machine": "library", "invite": SHARE + "9"}, ["films", "books"]))
        self.assertEqual((list(given["passwords"]), given["invites"]["books"]), (["films"], ""), "no way to Kavita: its password stays here")
        self.assertEqual(json.loads((self.data / "results/setup.json").read_text()), {"missing": []})
        self.env["FRIENDS_BOOKS_DOOR"] = ""                # taken back: the links already sent change by themselves
        self.friends.apply()
        self.assertEqual(self.seen()[2]["services"], ["films"], "no way to the books is left, so the link doesn't speak of them")
        self.assertEqual(json.loads((self.data / "results/setup.json").read_text()), {"missing": ["books"]})

    def test_kavitas_password_comes_and_goes_with_its_invite(self):
        self.env.update(FRIENDS_BOOKS_DOOR="https://books.example.com")
        given = self.answer("films", "books")[2]
        self.assertEqual(set(given["passwords"]), {"films", "books"})
        self.env["FRIENDS_INVITE_KAVITA"] = ""
        self.friends.apply()
        self.assertEqual((set(self.seen()[2]["passwords"]), self.seen()[2]["invites"]["books"]), ({"films"}, ""))
        before = self.seen()[1]
        self.friends.apply()
        self.assertEqual(self.seen()[1], before, "nothing changed: nothing is written again")
        self.env["FRIENDS_INVITE_KAVITA"] = SHARE
        self.friends.apply()
        self.assertEqual(self.seen()[2]["passwords"], given["passwords"])

    def test_a_password_they_arent_shown_isnt_the_one_for_films(self):
        self.env.update(FRIENDS_BOOKS_DOOR="https://books.example.com")
        self.answer("films", "books")
        made = got(self.data, "accounts", CODE)["services"]
        self.assertNotEqual(made["films"]["password"], made["books"]["password"])

    def test_with_the_page_taken_off_the_internet_a_link_with_books_alone_waits(self):
        self.env.update(FRIENDS_BOOKS_DOOR="https://books.example.com", FRIENDS_INVITE_KAVITA="")
        self.assertEqual(self.answer("books")[1]["state"], "ready")
        self.env["FRIENDS_BOOKS_DOOR"] = ""
        for _ in range(2):
            self.friends.apply()
            self.assertEqual(self.seen()[1], {"state": "working"})
        self.env["FRIENDS_INVITE_KAVITA"] = SHARE          # a way again, by Tailscale
        self.friends.apply()
        self.assertEqual((self.seen()[2]["services"], self.seen()[2]["invites"]["books"]), (["books"], SHARE))
        self.env["FRIENDS_BOOKS_DOOR"] = "https://new.example.com"
        self.friends.apply()
        self.assertEqual(self.seen()[2]["door"], "https://new.example.com")

    def test_without_that_page_an_invite_taken_away_changes_no_link(self):
        password = self.answer("films")[2]["passwords"]["films"]
        self.env["FRIENDS_INVITE_JELLYFIN"] = ""
        self.assertEqual(self.answer("films", "books")[2]["passwords"]["films"], password)

    def test_only_an_https_address_with_no_path_is_a_page_on_the_internet(self):
        self.assertEqual(host["books_door"]({"FRIENDS_BOOKS_DOOR": "https://a-b.example.ts.net:8443"}), "https://a-b.example.ts.net:8443")
        for bad in ("", "books", "http://books.example.com", "https://books", "https://1.2.3.4", "https://me@books.example.com", "https://books.example.com/x", "https://books.example.com/#",
                    "https://books.example.com?x", 'https://books.example.com"', "https://books.example.com\n.evil", "https://books.example.com:84443", "javascript:alert(1)"):
            self.assertEqual(host["books_door"]({"FRIENDS_BOOKS_DOOR": bad}), "", bad)

    def test_part_then_all_then_none(self):
        _, _, given = self.answer("films")
        self.assertEqual((self.has(), given["services"], list(given["invites"])), ({"films"}, ["films"], ["films"]))
        password = given["passwords"]["films"]
        _, _, given = self.answer("films", "requests", "books")
        self.assertEqual((given["passwords"]["films"], set(given["passwords"])), (password, {"films", "books"}))
        self.assertEqual(self.log.count(("add", "films")), 1)
        person, result, _ = self.answer()
        self.assertEqual((self.has(), person["state"], result), (set(), "gone", {"state": "gone"}))
        self.assertNotIn(password, (self.data / "accounts" / f"{page['id_of'](CODE)}.json").read_text())

    def test_declined_makes_nothing(self):
        person, result, _ = self.answer()
        self.assertEqual((self.log, person["state"], result["state"]), ([], "no", "no"))

    def test_no_page_can_read_a_password(self):
        given = self.answer("films", "books")[2]
        seen = "".join(p.read_text() for f in ("people", "results") for p in (self.data / f).iterdir()) + json.dumps(self.alerts)
        self.assertNotIn(given["passwords"]["films"], seen)

    def test_passwords_go_after_a_week_each_on_its_own(self):
        self.answer("films")
        self.clock += 6 * 86400
        self.answer("films", "books")
        self.clock += 2 * 86400
        self.friends.apply()
        self.assertEqual(list(self.seen()[2]["passwords"]), ["books"])
        self.clock += 7 * 86400
        self.friends.apply()
        self.assertEqual(self.seen()[2]["passwords"], {})
        self.assertNotIn("-", json.dumps([s["password"] for s in got(self.data, "accounts", CODE)["services"].values()]))

    def test_somebody_elses_account_is_never_touched(self):
        self.apps["books"].people["owner"] = ("ana", None)
        self.assertEqual(self.answer("films", "books")[0]["user"], "ana2")
        self.answer()
        self.assertEqual(self.apps["books"].people, {"owner": ("ana", None)})
        user = self.answer("films")[0]["user"]
        self.apps["books"].people["owner"] = (user, None)  # taken since, and a friend's name doesn't change
        self.assertIn("already a user", self.answer("films", "books")[0]["error"])
        self.assertEqual(self.apps["books"].people, {"owner": (user, None)})

    def test_what_stops_half_way_or_loses_the_answer_is_made_anew(self):
        for fault in ("half", "lost"):
            with self.subTest(fault):
                setattr(self.apps["books"], fault, True)
                person, result, given = self.answer("films", "books")
                self.assertEqual((given["services"], person["wanted"], bool(person["error"])), (["films"], ["films", "books"], True))
                setattr(self.apps["books"], fault, False)
                person, _, given = self.answer("films", "books")
                self.assertEqual((person["state"], person.get("error"), set(given["passwords"])), ("ready", None, {"films", "books"}))
                self.assertEqual([len(self.apps[s].people) for s in ("films", "books")], [1, 1])
                self.answer()
                self.assertEqual(self.has(), set())

    def test_an_account_cut_before_its_limits_is_never_published(self):
        self.apps["films"].half = True
        person, result, _ = self.answer("films")
        self.assertEqual((person["services"], result), (["films"], {"state": "working"}))
        self.apps["films"].down, self.apps["films"].half = True, False
        self.assertNotIn("box", self.answer("films")[1])  # not cleared yet: still not theirs
        self.assertIn("is down", self.seen()[0]["error"])

    def test_an_app_that_is_down_doesnt_keep_the_others_open(self):
        self.answer("films", "requests", "books")
        self.apps["requests"].down = True
        person = self.answer()[0]
        self.assertEqual((self.has(), person["services"], person["wanted"]), ({"requests"}, ["requests"], []))
        self.assertIn("is down", person["error"])
        self.apps["requests"].down = False
        self.assertEqual((self.answer()[0]["state"], self.has()), ("gone", set()))

    def test_an_answer_given_meanwhile_is_done_next(self):
        self.apps["films"].during = lambda: put(self.data, "decisions", CODE, {"services": []})
        put(self.data, "decisions", CODE, {"services": ["films"]})
        self.friends.apply()
        self.assertEqual((self.has(), self.seen()[0]["state"], list((self.data / "decisions").iterdir())), (set(), "gone", []))

    def test_an_answer_cut_by_a_restart_is_done_again(self):
        self.friends.apply()
        (self.data / "decisions" / f"{page['id_of'](CODE)}.work").write_text('{"services": ["films"]}')
        self.friends.apply()
        self.assertEqual(self.has(), {"films"})

    def test_the_public_page_cant_hide_a_friend_or_change_what_was_asked(self):
        self.answer("films")
        put(self.data, "requests", CODE, {"user": "root", "services": ["books"]})
        self.assertEqual(self.answer("films")[0]["user"], "ana")
        (self.data / "requests" / f"{page['id_of'](CODE)}.json").unlink()
        self.assertEqual((self.answer()[0]["state"], self.has()), ("gone", set()))

    def test_a_hostile_request_is_ignored_and_the_others_go_on(self):
        path = self.data / "requests" / f"{page['id_of'](CODE)}.json"
        secret = self.data / "secret"
        secret.write_text('{"user": "secret", "services": ["films"]}')
        self.friend(OTHER, "Bea", "bea")
        path.unlink()
        faults = [lambda: path.symlink_to(secret), lambda: os.mkfifo(path), path.mkdir, lambda: path.write_text("[" * 60000),
                  lambda: path.write_text(" " * 70000 + '{"user": "ana", "services": ["films"]}'), lambda: path.write_bytes(b"\xff"),
                  *(lambda v=v: path.write_text(json.dumps(v)) for v in (
                      [], {"user": ["ana"], "services": ["films"]}, {"user": "ana\n", "services": ["films"]}, {"user": "ana", "services": "films"},
                      {"user": "ana", "services": ["requests"]}, {"user": "ana", "services": [{}]}))]
        for fault in faults:
            fault()
            self.friends.apply()
            self.assertEqual((got(self.data, "accounts", CODE), got(self.data, "people", OTHER)["state"]), (None, "waiting"))
            path.rmdir() if path.is_dir() else path.unlink()
        put(self.data, "requests", "C" * 22, {"user": "eve", "services": ["films"]})  # nobody's link
        self.friends.apply()
        self.assertEqual([a["title"] for a in self.alerts], ["Bea asks for access"])

    def test_ones_trouble_doesnt_keep_the_others_waiting(self):
        self.friend(OTHER, "Bea", "bea")
        first = min(CODE, OTHER, key=page["id_of"])
        put(self.data, "links", first, {"code": first})  # no label
        self.assertFalse(self.friends.apply())
        self.assertEqual(len(self.alerts), 1)

    def test_seerr_takes_nobody_by_itself(self):
        self.answer("films")
        self.assertLess(self.log.index(("close", "requests")), self.log.index(("add", "films")))

    def test_seerr_is_closed_even_if_requests_arent_offered(self):
        self.env["FRIENDS_INVITE_REQUESTS"] = ""
        self.answer("films")
        self.assertIn(("close", "requests"), self.log)

    def test_a_seerr_account_you_made_is_never_touched(self):
        self.answer("films")
        self.apps["requests"].linked = [got(self.data, "accounts", CODE)["services"]["films"]["id"]]
        self.assertIn("didn't make", self.answer("films", "requests")[0]["error"])
        self.answer()
        self.assertEqual([x for x in self.log if x[1] == "requests" and x[0] != "close"], [])

    def test_a_lost_seerr_account_is_found_after_jellyfin_is_gone(self):
        self.apps["requests"].lost = True
        self.answer("films", "requests")
        self.apps["requests"].down = True
        self.assertEqual((self.answer()[0]["services"], self.has()), (["requests"], {"requests"}))
        self.apps["requests"].down = False
        self.assertEqual((self.answer()[0]["state"], self.has()), ("gone", set()))

    def test_what_cant_be_read_is_never_taken_for_nothing(self):
        self.answer("films")
        record = self.data / "accounts" / f"{page['id_of'](CODE)}.json"
        work = self.data / "decisions" / f"{page['id_of'](CODE)}.work"
        whole = record.read_text()
        for path, text in ((record, "{"), (work, "{")):
            path.write_text(text)
            self.assertFalse(self.friends.apply())
            self.assertEqual((path.read_text(), self.has()), (text, {"films"}))
            record.write_text(whole)

    def test_an_approval_taken_back_is_never_shown(self):
        self.apps["films"].during = lambda: put(self.data, "decisions", CODE, {"services": []})
        states, write = [], self.friends.write
        self.friends.write = lambda folder, id, value: (states.append(value.get("state")) if folder == "results" else None, write(folder, id, value))
        put(self.data, "decisions", CODE, {"services": ["films"]})
        self.friends.apply()
        self.assertEqual([s for s in states if s], ["waiting", "gone"])
        self.assertEqual([a["title"] for a in self.alerts], ["Ana asks for access"])

    def test_the_week_starts_when_the_password_is_shown(self):
        write = self.friends.write

        def cut(folder, id, value):
            if folder == "results" and "box" in value:
                raise OSError("no space")
            write(folder, id, value)
        self.friends.write = cut
        put(self.data, "decisions", CODE, {"services": ["films"]})
        self.assertFalse(self.friends.apply())
        self.friends.write = write
        self.clock += 8 * 86400
        self.friends.apply()
        self.assertEqual((list(self.seen()[2]["passwords"]), self.log.count(("add", "films"))), (["films"], 1))

    def test_a_link_past_its_time_isnt_brought_back(self):
        self.clock = 900 + 15 * 86400
        self.friends.apply()
        self.assertEqual((self.alerts, got(self.data, "accounts", CODE)), ([], None))

    def test_requests_need_films(self):
        self.assertIn("need films", self.answer("requests")[0]["error"])
        self.assertEqual(self.has(), set())

    def test_nothing_is_given_without_its_tailscale_link(self):
        for link in ("", "https://evil.example/admin/invite/x", "javascript:alert(1)"):
            self.env["FRIENDS_INVITE_KAVITA"] = link
            person = self.answer("books")[0]
            self.assertEqual((self.has(), "FRIENDS_INVITE_KAVITA" in person["error"]), (set(), True))
            self.assertEqual(json.loads((self.data / "people/setup.json").read_text()), {"missing": ["books"]})

    def test_the_weekly_limit_is_always_a_limit(self):
        self.assertEqual((host["weekly"](None), host["weekly"]("5, 2")), ((2, 1), (5, 2)))
        for value in ("0,1", "00,01", "1,000", "-1,2", "3", "many"):
            with self.assertRaises(RuntimeError):
                host["weekly"](value)


class ContainerTests(unittest.TestCase):
    """What each container may see is the whole point of having two."""
    services = dict(re.findall(r"^  (friends-\w+):\n((?:    .*\n|\n)+)", (ROOT / "stacks/friends/compose.yaml").read_text().split("\nnetworks:")[0], re.M))

    def mounts(self, name):
        return dict(re.findall(r"^      - \S+:/data/(\w+)(:ro)?$", self.services[name], re.M))

    def test_folders(self):
        self.assertEqual(self.mounts("friends-join"), {"invites": ":ro", "results": ":ro", "requests": ""})
        self.assertEqual(self.mounts("friends-admin"), {"people": ":ro", "links": "", "invites": "", "decisions": ""})

    def test_only_the_backups_reach_the_record(self):
        mounts = {(p.parent.name, m) for p in ROOT.glob("stacks/*/compose.yaml")
                  for m in re.findall(r"^\s+- (\$\{APPDATA_DIR\}(?:/friends(?:/accounts)?)?/?:\S+)", p.read_text(), re.M)}
        self.assertEqual(mounts, {("backups", "${APPDATA_DIR}:/sources/appdata:ro")})

    def test_the_public_page_opens_nothing_on_the_server(self):
        bridge = re.search(r"  friends-join:\n    internal: true\n(?:    .*\n)*?      com\.docker\.network\.bridge\.name: (\S+)",
                           (ROOT / "stacks/friends/compose.yaml").read_text())[1]
        self.assertIn(f'iifname "{bridge}*" ct state new drop', (ROOT / "scripts/bootstrap-host.sh").read_text())

    def test_only_the_form_is_public_and_neither_has_a_key(self):
        public = [p for p in ROOT.glob("stacks/*/compose.yaml") if "tailscale_funnel" in p.read_text()]
        self.assertEqual(public, [ROOT / "stacks/friends/compose.yaml"])
        self.assertIn("tailscale_funnel", self.services["friends-join"])
        self.assertNotIn("tailscale_funnel", self.services["friends-admin"])
        for text in self.services.values():
            self.assertNotRegex(text, r"API_KEY|PASSWORD|TOKEN|FRIENDS_INVITE|docker\.sock")

    def test_each_is_alone_on_a_network_with_no_way_out(self):
        networks = (ROOT / "stacks/friends/compose.yaml").read_text().split("\nnetworks:")[1]
        for name, text in self.services.items():
            self.assertIn(f"networks: [{name}]", text)
            self.assertRegex(networks, rf"  {name}:\n    internal: true")


if __name__ == "__main__":
    unittest.main()
