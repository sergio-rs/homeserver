"""The live messages that scripts/jellyfin-alerts.py sends about a shared Jellyfin user."""
import runpy
import unittest
from pathlib import Path

script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/jellyfin-alerts.py"))
USER = "5f1c2d3e-0000-4000-8000-000000000001"


def entry(id, kind, name, date, user=USER.replace("-", "")):
    return {"Id": id, "Type": kind, "Name": name, "Date": date, "UserId": user}


ENTRIES = [  # newest first, as Jellyfin returns them
    entry(7, "SessionEnded", "Rosa has disconnected from Nova", "2026-10-19T20:41:00Z"),
    entry(6, "VideoPlaybackStopped", "Rosa has finished playing Tres amigos on Nova",
          "2026-10-19T20:40:00.1234567Z"),
    entry(5, "VideoPlayback", "admin is playing Duelo on Firefox", "2026-10-19T20:05:00Z", user="someoneelse"),
    entry(4, "AuthenticationSucceeded", "Rosa successfully authenticated", "2026-10-19T19:59:30Z"),
    entry(3, "VideoPlayback", "Rosa is playing Tres amigos on Nova", "2026-10-19T19:30:00Z"),
    entry(2, "SessionStarted", "Rosa is online from Nova+5", "2026-10-19T19:29:00Z"),
    entry(1, "VideoPlaybackStopped", "Rosa has finished playing Kaze on Nova", "2026-10-19T19:00:00Z"),
]


class AlertsTests(unittest.TestCase):
    def shown(self, found):
        return [(m["title"], m["message"]) for m in found]

    def test_new_plays_of_the_user_oldest_first_without_connects(self):
        found = script["alerts"](ENTRIES, [USER], ["Rosa"], 1)
        self.assertEqual(self.shown(found), [("Rosa is watching Tres amigos", "On Nova."),
                                             ("Rosa watched Tres amigos", "1 h 10 min, on Nova.")])
        self.assertEqual({m["group"] for m in found}, {"family"})
        self.assertEqual(found[0]["sequence_id"], found[1]["sequence_id"])  # the stop replaces the start
        self.assertEqual([m["priority"] for m in found], [3, 2])

    def test_stop_says_how_long_even_when_the_start_was_already_sent(self):
        self.assertEqual(self.shown(script["alerts"](ENTRIES, [USER], ["Rosa"], 5)),
                         [("Rosa watched Tres amigos", "1 h 10 min, on Nova.")])

    def test_stop_without_its_start_has_no_duration(self):
        self.assertEqual(self.shown(script["alerts"](ENTRIES, [USER], ["Rosa"], 0))[0],
                         ("Rosa watched Kaze", "On Nova."))

    def test_one_message_per_episode_a_sitting(self):
        # One evening: an episode started again and again, then another show.
        log = [("18:42:00", "playing", "Kaze 2"), ("18:44:00", "playing", "Kaze 2"),
               ("18:45:30", "finished", "Kaze 2"), ("18:46:00", "playing", "Kaze 2"),
               ("18:46:20", "finished", "Kaze 2"), ("18:46:40", "playing", "Kaze 1"),
               ("18:52:00", "playing", "Kaze 2"), ("18:52:30", "finished", "Kaze 2"),
               ("18:53:00", "playing", "La ciudad dormida"), ("18:55:00", "playing", "La ciudad dormida"),
               ("19:18:00", "finished", "La ciudad dormida")]
        entries = [entry(i, "VideoPlayback" if verb == "playing" else "VideoPlaybackStopped",
                         f"Rosa {'is playing' if verb == 'playing' else 'has finished playing'} {title} on Nova",
                         f"2026-10-20T{at}Z") for i, (at, verb, title) in enumerate(log, 1)]
        found = script["alerts"](entries, [USER], ["Rosa"], 0)
        self.assertEqual([m["title"] for m in found], [
            "Rosa is watching Kaze 2", "Rosa watched Kaze 2", "Rosa is watching Kaze 1",
            "Rosa is watching La ciudad dormida", "Rosa watched La ciudad dormida"])
        self.assertEqual(found[-1]["message"], "23 min, on Nova.")
        self.assertEqual(found[-1]["sequence_id"], found[-2]["sequence_id"])
        self.assertNotEqual(found[-1]["sequence_id"], found[0]["sequence_id"])
        # Not yet a minute old: left for the next run, which sees whether it was short.
        self.assertEqual([m["title"] for m in script["alerts"](entries, [USER], ["Rosa"], 0, upto=1)],
                         ["Rosa is watching Kaze 2"])
        self.assertEqual(script["alerts"](entries, [USER], ["Rosa"], 3, upto=5), [])

    def test_nothing_new(self):
        self.assertEqual(script["alerts"](ENTRIES, [USER], ["Rosa"], 7), [])
        self.assertEqual(script["alerts"](ENTRIES, ["another-user"], [], 0), [])

    def test_a_locked_account_is_a_problem(self):
        locked = [entry(9, "UserLockedOut", "Rosa has been locked out", "2026-10-19T21:00:00Z")]
        alert, = script["alerts"](locked, [USER], ["Rosa"], 7)
        self.assertEqual((alert["title"], alert["group"], alert["priority"]), ("Jellyfin account locked", "problems", 4))
        self.assertEqual(script["alerts"](locked, ["another-user"], [], 7), [])

    def test_failed_sign_in_is_matched_by_name(self):
        failed = [
            {"Id": 9, "Type": "AuthenticationFailed", "Name": "Failed login attempt from rosa",
             "ShortOverview": "IP address: 172.18.0.10", "Date": "2026-10-19T21:00:00Z"},
            {"Id": 8, "Type": "AuthenticationFailed", "Name": "Failed login attempt from RosaX",
             "Date": "2026-10-19T21:00:00Z"},
        ]
        alert, = script["alerts"](failed, [USER], ["Rosa"], 7)
        self.assertEqual((alert["title"], alert["group"]), ("Failed Jellyfin sign-in", "family"))
        self.assertTrue(alert["message"].startswith("Failed login attempt from rosa (IP address: 172.18.0.10)."))


# From the server's log, shortened.
LOG = """\
[2026-10-19 04:01:15.338 +02:00] [ERR] [58] Jellyfin.Api.Middleware.ExceptionMiddleware: Error processing request: "Input/output error : '/srv/debrid/__all__/Rick.and.Morty.S09E06.mkv'". URL "GET" "/Videos/181c1c81e3de894a6da9176c5453c821/stream".
[2026-10-19 04:01:23.049 +02:00] [ERR] [39] Jellyfin.Api.Middleware.ExceptionMiddleware: Error processing request. URL "GET" "/videos/181c1c81-e3de-894a-6da9-176c5453c821/hls1/main/0.ts".
MediaBrowser.Common.FfmpegException: FFmpeg exited with code 183
[2026-10-19 04:01:24.000 +02:00] [ERR] [38] Jellyfin.Api.Middleware.ExceptionMiddleware: Error processing request. URL "POST" "/Sessions/Playing/Progress".
[2026-10-19 18:50:07.804 +02:00] [ERR] [12] Jellyfin.Api.Middleware.ExceptionMiddleware: Error processing request: "A task was canceled". URL "GET" "/Videos/8d1ed0a9fbd29a167da2dc2d9e1887e9/stream".
[2026-10-19 18:55:00.000 +02:00] [ERR] [12] Jellyfin.Api.Middleware.ExceptionMiddleware: Error processing request: "Input/output error : 'x'". URL "GET" "/Videos/8d1ed0a9fbd29a167da2dc2d9e1887e9/stream".
"""
ITEM = "181c1c81e3de894a6da9176c5453c821"


def stamp(text):
    return script["datetime"].fromisoformat(text)


class PlayErrorTests(unittest.TestCase):
    def test_reads_the_failed_video_requests(self):
        errors = list(script["request_errors"](LOG, stamp("2026-10-19T00:00:00+00:00")))
        self.assertEqual([(str(t), i, r) for t, i, r in errors], [
            ("2026-10-19 04:01:15.338000+02:00", ITEM, "the file can't be read (debrid)"),
            ("2026-10-19 04:01:23.049000+02:00", ITEM, "transcoding failed (FFmpeg code 183)"),
            ("2026-10-19 18:55:00+02:00", "8d1ed0a9fbd29a167da2dc2d9e1887e9", "the file can't be read (debrid)"),
        ])
        self.assertEqual(len(list(script["request_errors"](LOG, stamp("2026-10-19T02:01:20+00:00")))), 2)

    def test_matched_to_the_play_once_per_item(self):
        entries = [
            {"Id": 3, "Type": "VideoPlayback", "Name": "Rosa is playing Los vecinos - La mudanza on TV",
             "ItemId": ITEM, "UserId": USER.replace("-", ""), "Date": "2026-10-19T02:01:15.5Z"},
            {"Id": 4, "Type": "VideoPlayback", "Name": "admin is playing Sombras - Duelo on Firefox",
             "ItemId": "8d1ed0a9fbd29a167da2dc2d9e1887e9", "UserId": "someoneelse", "Date": "2026-10-19T16:54:59Z"},
        ]
        alerted = {}
        errors = list(script["request_errors"](LOG, stamp("2026-10-19T00:00:00+00:00")))
        alert, = script["play_errors"](errors, entries, {"Rosa": USER}, alerted)
        self.assertEqual((alert["title"], alert["group"], alert["priority"]),
                         ("Rosa couldn't play Los vecinos - La mudanza", "problems", 4))
        self.assertIn("The file can't be read (debrid). Its debrid link", alert["message"])
        self.assertEqual(alerted, {ITEM: "2026-10-19T04:01:15.338000+02:00"})
        self.assertEqual(script["play_errors"](errors, entries, {"Rosa": USER}, alerted), [])

    def test_no_play_near_the_error(self):
        entries = [{"Id": 3, "Type": "VideoPlayback", "Name": "Rosa is playing X on TV", "ItemId": ITEM,
                    "UserId": USER, "Date": "2026-10-19T01:00:00Z"}]
        errors = list(script["request_errors"](LOG, stamp("2026-10-19T00:00:00+00:00")))
        self.assertEqual(script["play_errors"](errors, entries, {"Rosa": USER}, {}), [])


if __name__ == "__main__":
    unittest.main()
