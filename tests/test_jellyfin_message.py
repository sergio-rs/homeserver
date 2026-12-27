"""The queue of messages that scripts/jellyfin-message.py leaves for Jellyfin users."""
import runpy
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/jellyfin-message.py"))
USER = {"Id": "5f1c2d3e-0000-4000-8000-000000000001", "Name": "Rosa"}
OTHER = {"Id": "5f1c2d3e-0000-4000-8000-000000000002", "Name": "admin"}
NOW = datetime(2026, 10, 31, 12, 0, tzinfo=timezone.utc)


def session(id="tv", user=USER, device="LG Smart TV", remote=True, commands=("DisplayMessage",), playing=False,
            last="2026-10-31T11:59:00.0000000Z"):
    s = {"Id": id, "UserId": user["Id"].replace("-", ""), "DeviceName": device, "SupportsRemoteControl": remote,
         "Capabilities": {"SupportedCommands": list(commands)}, "LastActivityDate": last}
    if playing:
        s["NowPlayingItem"] = {"Name": "Kaze"}
    return s


class FakeJellyfin:
    def __init__(self, *sessions):
        self.sessions = list(sessions)
        self.posted = []
        self.reads = []

    def call(self, method, path, body=None):
        if method == "GET":
            self.reads.append(path)
            return self.sessions
        self.posted.append((path, body))


class TargetTests(unittest.TestCase):
    def test_the_app_they_used_last(self):
        tv = session("tv", last="2026-10-31T11:50:00.0000000Z")
        phone = session("phone", last="2026-10-31T11:59:00.0000000Z")
        self.assertEqual(script["target"]([tv, phone], USER["Id"]), phone)

    def test_nothing_while_they_watch_something_on_any_device(self):
        self.assertIsNone(script["target"]([session("tv", playing=True), session("phone")], USER["Id"]))

    def test_only_an_app_that_can_show_it_right_now(self):
        self.assertIsNone(script["target"]([session(remote=False)], USER["Id"]))  # closed, still listed
        self.assertIsNone(script["target"]([session(commands=())], USER["Id"]))

    def test_never_someone_elses_session(self):
        self.assertIsNone(script["target"]([session(user=OTHER)], USER["Id"]))

    def test_user_ids_match_with_or_without_dashes(self):
        s = session()
        s["UserId"] = USER["Id"].upper()
        self.assertEqual(script["target"]([s], USER["Id"].replace("-", "")), s)


class DeliverTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.notices = []

    def leave(self, title="Ola!", text="Añadinvos aí en favoritos", user=USER, now=NOW, days=14):
        return script["leave"](self.folder, user, title, text, days, now)

    def deliver(self, jf, now=NOW, send=None, dry_run=False):
        script["deliver"](jf, self.folder, send or self.notices.append, now, dry_run)

    def test_a_message_goes_once_and_the_phone_is_told(self):
        self.leave()
        jf = FakeJellyfin(session(device="Nova+5+Pro"))
        self.deliver(jf)
        self.deliver(jf)
        self.assertEqual(jf.posted, [("/Sessions/tv/Message", {"Header": "Ola!", "Text": "Añadinvos aí en favoritos"})])
        self.assertEqual([(m["title"], m["message"], m["group"]) for m in self.notices],
                         [("Jellyfin message sent to Rosa", '"Ola!", on Nova 5 Pro.', "family")])
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_it_waits_while_they_watch_and_keeps_the_message(self):
        self.leave()
        jf = FakeJellyfin(session(playing=True))
        self.deliver(jf)
        self.assertEqual(jf.posted, [])
        self.assertEqual(len(script["waiting"](self.folder)), 1)
        jf.sessions = [session()]
        self.deliver(jf)
        self.assertEqual(len(jf.posted), 1)

    def test_only_recently_used_apps_are_asked_for(self):
        self.leave()
        jf = FakeJellyfin()
        self.deliver(jf)
        self.assertEqual(jf.reads, ["/Sessions?activeWithinSeconds=300"])

    def test_two_messages_for_one_person_go_a_run_apart_oldest_first(self):
        self.leave(title="First")
        self.leave(title="Second", now=NOW + timedelta(seconds=1))
        jf = FakeJellyfin(session())
        self.deliver(jf)
        self.assertEqual([body["Header"] for _, body in jf.posted], ["First"])
        self.deliver(jf)
        self.assertEqual([body["Header"] for _, body in jf.posted], ["First", "Second"])

    def test_two_people_get_theirs_in_the_same_run(self):
        self.leave(title="Theirs")
        self.leave(title="Mine", user=OTHER)
        jf = FakeJellyfin(session("tv"), session("firefox", user=OTHER))
        self.deliver(jf)
        self.assertEqual(sorted(path for path, _ in jf.posted),
                         ["/Sessions/firefox/Message", "/Sessions/tv/Message"])

    def test_a_failed_notice_doesnt_send_the_message_again(self):
        self.leave()
        jf = FakeJellyfin(session())

        def down(_):
            raise OSError("ntfy is down")

        self.deliver(jf, send=down)
        self.deliver(jf, send=down)
        self.assertEqual(len(jf.posted), 1)

    def test_a_failed_send_keeps_the_message(self):
        self.leave()

        class Down(FakeJellyfin):
            def call(self, method, path, body=None):
                if method == "POST":
                    raise OSError("Jellyfin is restarting")
                return super().call(method, path, body)

        with self.assertRaises(OSError):
            self.deliver(Down(session()))
        self.assertEqual(len(script["waiting"](self.folder)), 1)

    def test_an_expired_message_is_dropped_and_the_phone_is_told(self):
        self.leave(days=14)
        jf = FakeJellyfin(session())
        self.deliver(jf, now=NOW + timedelta(days=14))
        self.assertEqual(jf.posted, [])
        self.assertEqual([m["title"] for m in self.notices], ["Jellyfin message for Rosa expired"])
        self.assertIn("in 14 days", self.notices[0]["message"])
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_an_expiry_is_retried_until_the_phone_has_heard(self):
        self.leave(days=1)

        def down(_):
            raise OSError("ntfy is down")

        with self.assertRaises(OSError):
            self.deliver(FakeJellyfin(), now=NOW + timedelta(days=2), send=down)
        self.assertEqual(len(script["waiting"](self.folder)), 1)

    def test_a_half_written_message_isnt_read(self):
        self.leave()
        (self.folder / "20261031-120001-abcd.part").write_text('{"id"')
        self.assertEqual(len(script["waiting"](self.folder)), 1)

    def test_dry_run_changes_nothing(self):
        self.leave()
        self.leave(user=OTHER, days=1, now=NOW - timedelta(days=2))
        jf = FakeJellyfin(session())
        self.deliver(jf, dry_run=True)
        self.assertEqual(jf.posted, [])
        self.assertEqual(self.notices, [])
        self.assertEqual(len(script["waiting"](self.folder)), 2)


if __name__ == "__main__":
    unittest.main()
