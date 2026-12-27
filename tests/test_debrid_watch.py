"""The debrid watch tells the phone about TorBox and Real-Debrid outages, maintenance ahead and
subscriptions ending, and pauses arr-recovery's unreadable cleanup while a provider is down."""
import os
import runpy
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
recovery = runpy.run_path(str(ROOT / "services/arr-recovery/app.py"))
debrid = runpy.run_path(str(ROOT / "services/arr-recovery/debrid.py"))
T = lambda iso: datetime.fromisoformat(iso).timestamp()  # noqa: E731
NOW = T("2026-10-25T08:00:00+00:00")


def page(state="operational", reports=()):
    return {"data": {"attributes": {"aggregate_state": state}},
            "included": [{"type": "status_report", "id": str(i), "attributes": dict(r)}
                         for i, r in enumerate(reports, 1)]
            + [{"type": "status_page_resource", "id": "9", "attributes": {"public_name": "API"}}]}


SHARES = {"total": 6700, "counts": {"TorBox": 3632, "Real-Debrid": 3079}}


class DebridWatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.state = recovery["State"](self.tmp / "recovery.json")
        self.sent = []
        tz = patch.dict(os.environ, {"TZ": "Europe/Madrid"})
        tz.start()
        self.addCleanup(tz.stop)

    def test_status_changes_alert_with_the_library_share_and_quietly_when_back(self):
        tick = debrid["status_tick"]
        tick(self.state, "TorBox", page(), NOW, self.sent.append, SHARES)
        self.assertEqual(self.sent, [])
        tick(self.state, "TorBox", page("downtime"), NOW + 300, self.sent.append, SHARES)
        tick(self.state, "TorBox", page("downtime"), NOW + 600, self.sent.append, SHARES)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual((self.sent[0]["title"], self.sent[0]["priority"]), ("TorBox is down", 5))
        self.assertIn("54% of the library (3,632 of 6,700 files)", self.sent[0]["message"])
        tick(self.state, "TorBox", page(), NOW + 900, self.sent.append, SHARES)
        self.assertEqual((self.sent[1]["title"], self.sent[1]["priority"]), ("TorBox is back, after 10 min", 2))
        self.assertEqual(self.sent[1]["sequence_id"], self.sent[0]["sequence_id"])  # replaces "down"
        self.assertEqual(self.sent[0]["click"], "https://status.torbox.app")
        tick(self.state, "TorBox", page("degraded"), NOW + 1200, self.sent.append, SHARES)
        self.assertEqual((self.sent[2]["title"], self.sent[2]["priority"]), ("TorBox is having trouble", 3))

    def test_a_provider_already_down_at_the_first_look_is_news(self):
        debrid["status_tick"](self.state, "Real-Debrid", page("maintenance", [
            {"report_type": "maintenance", "title": "Database upgrade", "aggregate_state": "maintenance",
             "starts_at": "2026-10-25T07:00:00.000Z", "ends_at": "2026-10-25T11:00:00.000Z"}]),
            NOW, self.sent.append, SHARES)
        self.assertEqual((self.sent[0]["title"], self.sent[0]["priority"]), ("Real-Debrid is in maintenance", 3))
        self.assertIn("Database upgrade, until 12 pm.", self.sent[0]["message"])  # 11:00 UTC in Madrid

    def test_planned_maintenance_is_announced_once_before_it_starts(self):
        reports = [{"report_type": "maintenance", "title": "Network work", "aggregate_state": "maintenance",
                    "starts_at": "2026-10-27T02:00:00Z", "ends_at": "2026-10-27T04:00:00Z"},
                   {"report_type": "maintenance", "title": "Old", "starts_at": "2026-10-20T02:00:00Z"},
                   {"report_type": "manual", "title": "Incident", "starts_at": "2026-10-28T02:00:00Z"}]
        for t in (NOW, NOW + 300):
            debrid["status_tick"](self.state, "TorBox", page("operational", reports), t, self.sent.append, SHARES)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["title"], "TorBox maintenance Tue 27 Oct 3 am to 5 am")
        self.assertEqual((self.sent[0]["priority"], self.sent[0]["group"]), (3, "log"))
        self.assertIn("54% of the library", self.sent[0]["message"])

    def test_failed_alerts_are_tried_again(self):
        def fail(message):
            raise OSError("ntfy down")
        debrid["status_tick"](self.state, "TorBox", page("downtime"), NOW, fail, SHARES)
        debrid["status_tick"](self.state, "TorBox", page("downtime"), NOW + 300, self.sent.append, SHARES)
        self.assertEqual([m["title"] for m in self.sent], ["TorBox is down"])

    def test_reads_failing_twice_alert_unless_the_status_page_said_so(self):
        reads = debrid["reads_tick"]
        reads(self.state, "TorBox", False, self.sent.append, SHARES)
        self.assertEqual(self.sent, [])  # once can be a slow file
        reads(self.state, "TorBox", False, self.sent.append, SHARES)
        reads(self.state, "TorBox", False, self.sent.append, SHARES)
        self.assertEqual([(m["title"], m["priority"]) for m in self.sent], [("TorBox files don't play", 5)])
        debrid["mark_down"](self.state, NOW)
        self.assertEqual(debrid["down"](self.state), ["TorBox"])
        reads(self.state, "TorBox", True, self.sent.append, SHARES)
        self.assertEqual((self.sent[1]["title"], self.sent[1]["priority"]), ("TorBox files play again", 2))
        debrid["mark_down"](self.state, NOW + 300)
        self.assertEqual(debrid["down"](self.state), [])
        self.assertTrue(debrid["down_since"](self.state, NOW))
        self.assertFalse(debrid["down_since"](self.state, NOW + 1))

        self.sent.clear()
        debrid["status_tick"](self.state, "Real-Debrid", page("downtime"), NOW, self.sent.append, SHARES)
        for _ in range(3):
            reads(self.state, "Real-Debrid", False, self.sent.append, SHARES)
        self.assertEqual([m["title"] for m in self.sent], ["Real-Debrid is down"])  # no second alert
        reads(self.state, "Real-Debrid", True, self.sent.append, SHARES)
        self.assertEqual(len(self.sent), 1)

    def test_a_status_page_back_up_says_when_files_still_dont_read(self):
        debrid["status_tick"](self.state, "TorBox", page("downtime"), NOW, self.sent.append, SHARES)
        for _ in range(2):
            debrid["reads_tick"](self.state, "TorBox", False, self.sent.append, SHARES)
        debrid["status_tick"](self.state, "TorBox", page(), NOW + 300, self.sent.append, SHARES)
        self.assertIn("still don't read", self.sent[-1]["message"])
        debrid["mark_down"](self.state, NOW + 300)
        self.assertEqual(debrid["down"](self.state), ["TorBox"])

    def test_read_test_samples_three_files_and_any_read_will_do(self):
        tried = []
        def readable(path):
            tried.append(path)
            return path == "c"
        test = debrid["read_test"]
        self.assertIsNone(test([], readable))
        self.assertTrue(test(["a", "b", "c", "d"], readable, choose=lambda paths, n: paths[:n]))
        self.assertEqual(tried, ["a", "b", "c"])
        self.assertFalse(test(["a", "b"], readable))
        self.assertFalse(debrid["timed"](lambda path: time.sleep(1) or True, "x", timeout=0.05))

    def test_subscriptions_warn_a_week_and_a_day_before_and_when_they_end(self):
        tick = debrid["expiry_tick"]
        ends = T("2026-10-31T19:06:06+00:00")
        tick(self.state, "Real-Debrid", ends, ends - 10 * 86400, self.sent.append)
        self.assertEqual(self.sent, [])
        tick(self.state, "Real-Debrid", ends, ends - 6.5 * 86400, self.sent.append)
        tick(self.state, "Real-Debrid", ends, ends - 5 * 86400, self.sent.append)
        tick(self.state, "Real-Debrid", ends, ends - 3600, self.sent.append)
        tick(self.state, "Real-Debrid", ends, ends + 60, self.sent.append)
        tick(self.state, "Real-Debrid", ends, ends + 86400, self.sent.append)
        self.assertEqual([(m["title"], m["priority"]) for m in self.sent], [
            ("Real-Debrid subscription ends in 6 days", 3), ("Real-Debrid subscription ends tomorrow", 4),
            ("Real-Debrid subscription ended", 5)])
        self.assertIn("Sat 31 Oct 8:06 pm", self.sent[0]["message"])
        self.assertEqual({m["sequence_id"] for m in self.sent}, {"expiry-Real-Debrid"})  # each replaces the last
        self.assertEqual(self.sent[0]["click"], "https://real-debrid.com/premium")
        tick(self.state, "Real-Debrid", ends + 30 * 86400, ends + 86400, self.sent.append)  # renewed
        tick(self.state, "Real-Debrid", ends + 30 * 86400, ends + 24 * 86400, self.sent.append)
        self.assertEqual(self.sent[-1]["title"], "Real-Debrid subscription ends in 6 days")

    def test_expiry_is_read_from_each_account_api(self):
        expiry = debrid["expiry"]
        self.assertEqual(expiry("TorBox", {"data": {"premium_expires_at": "2026-11-05T08:48:55Z"}}),
                         T("2026-11-05T08:48:55+00:00"))
        self.assertEqual(expiry("Real-Debrid", {"expiration": "2026-10-31T19:06:06.000Z"}),
                         T("2026-10-31T19:06:06+00:00"))
        self.assertIsNone(expiry("TorBox", {"data": {}}))

    def test_library_shares_follow_the_symlinks_into_the_provider_folders(self):
        mount, library = self.tmp / "debrid", self.tmp / "library"
        for folder in ("__all__/Show.S01", "__all__/Film", "__all__/Gone", "TorBox/Show.S01", "Real-Debrid/Film",
                       "library/series/Show", "library/movies/Film", "library/galego"):
            (self.tmp / ("" if folder.startswith("library") else "debrid") / folder).mkdir(parents=True)
        for link, target in (("series/Show/S01E01.mkv", "__all__/Show.S01/e1.mkv"),
                             ("series/Show/S01E02.mkv", "__all__/Show.S01/e2.mkv"),
                             ("movies/Film/Film.mkv", "__all__/Film/film.mkv"),
                             ("movies/Film/Old.mkv", "__all__/Gone/old.mkv")):
            os.symlink(mount / target, library / link)
        (library / "galego/Ep1.mkv").write_bytes(b"x")
        (library / "galego/Ep1.srt").write_bytes(b"x")
        held, total = debrid["library_shares"](str(library), str(mount))
        self.assertEqual(sorted(Path(p).name for p in held["TorBox"]), ["S01E01.mkv", "S01E02.mkv"])
        self.assertEqual([Path(p).name for p in held["Real-Debrid"]], ["Film.mkv"])
        self.assertEqual(total, 5)

    def test_watch_tick_reads_only_with_the_mount_up_and_checks_accounts_daily(self):
        fetched = []
        def fetch(url, key=None):
            fetched.append(url)
            if "user" in url:
                return {"data": {"premium_expires_at": "2026-10-30T00:00:00Z"}}
            return page()
        env = {"TORBOX_API_KEY": "k", "LIBRARY_DIR": "/nowhere", "DEBRID_MOUNT": str(self.tmp)}
        shares = lambda library, mount: ({"TorBox": ["a"], "Real-Debrid": []}, 10)  # noqa: E731
        tick = debrid["watch_tick"]
        tick(self.state, NOW, self.sent.append, env, fetch, lambda p: False, shares, cache={})
        self.assertEqual(self.state.data["debrid"]["providers"]["TorBox"].get("misses", 0), 0)  # no __all__
        self.assertEqual([m["title"] for m in self.sent], ["TorBox subscription ends in 4 days"])
        (self.tmp / "__all__").mkdir()
        cache = {}
        tick(self.state, NOW + 300, self.sent.append, env, fetch, lambda p: False, shares, cache=cache)
        self.assertEqual(self.state.data["debrid"]["providers"]["TorBox"]["misses"], 1)
        self.assertEqual(sum("user" in u for u in fetched), 1)  # daily
        self.assertNotIn("Real-Debrid", self.state.data["debrid"]["providers"])  # no key, not watched


class PauseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = recovery["State"](Path(tmp.name) / "recovery.json")

    def test_unreadable_downloads_stay_while_a_provider_is_down(self):
        queue = [{"id": 1, "downloadId": "A", "title": "Pack", "status": "completed",
                  "trackedDownloadState": "importPending", "added": "2026-10-01T00:00:00Z",
                  "statusMessages": [{"title": "Pack", "messages": ["No files found are eligible for import"]}]},
                 {"id": 2, "downloadId": "B", "title": "Other", "status": "completed",
                  "trackedDownloadState": "importPending", "added": "2026-10-01T00:00:00Z",
                  "statusMessages": [{"title": "Other", "messages": ["Episode file already imported"]}]}]
        calls = []
        def call(path, body=None, method=None):
            calls.append((method, path))
            return {"records": queue} if path.startswith("queue?") else None
        self.assertEqual(recovery["stuck_tick"](call, NOW, paused=True), 1)
        self.assertEqual([c for c in calls if c[0] == "DELETE"],
                         [("DELETE", "queue/2?removeFromClient=false&blocklist=false&skipRedownload=true")])

    def wait(self, key):
        for _ in range(200):
            if key(self.state.data["readCheck"]):
                return
            time.sleep(0.01)

    def test_the_weekly_read_check_waits_for_the_provider_and_drops_an_overlapped_run(self):
        files = [{"label": "Film", "file": {"path": "/l/Film.mkv"}}]
        tick = recovery["read_check_tick"]
        self.assertFalse(tick(self.state, files, NOW, readable=lambda p: False, paused=True))
        self.assertTrue(tick(self.state, files, NOW, readable=lambda p: False, outage=lambda start: True))
        self.wait(lambda check: check["due"] < NOW + 86400)
        self.assertNotIn("broken", self.state.data["readCheck"])
        self.assertLess(self.state.data["readCheck"]["due"], time.time() + 6 * 3600 + 5)
        while recovery["READ_CHECK"].locked():
            time.sleep(0.01)
        files.append({"label": "Good film", "file": {"path": "/l/Good.mkv"}})
        self.check(files, time.time() + 7 * 3600, readable=lambda p: "Good" in p)
        self.assertEqual(self.state.data["readCheck"]["broken"], ["Film"])

    def check(self, files, now, **kwargs):
        """One whole run of the read check; what it left in the state."""
        self.assertTrue(recovery["read_check_tick"](self.state, files, now, **kwargs))
        while recovery["READ_CHECK"].locked():
            time.sleep(0.01)
        return self.state.data["readCheck"]

    FILMS = [{"label": f"Film {n}", "file": {"path": f"/l/{n}.mkv"}} for n in range(5)]

    def test_a_read_check_is_repeated_when_the_mount_changed_under_it(self):
        mounts = iter([(228, 1), (228, 2), (228, 2), (228, 2)])  # Decypharr restarted during the first
        def one_broken(path):
            return path != "/l/3.mkv"
        check = self.check(self.FILMS, NOW, readable=one_broken, mount=lambda: next(mounts))
        self.assertNotIn("broken", check)
        self.assertAlmostEqual(check["due"], time.time() + 6 * 3600, delta=60)
        check = self.check(self.FILMS, check["due"], readable=one_broken, mount=lambda: next(mounts))
        self.assertEqual((check["broken"], check["reported"]), (["Film 3"], False))

    def test_most_files_failing_is_told_only_when_it_lasts(self):
        now = NOW
        for _ in range(2):
            check = self.check(self.FILMS, now, readable=lambda p: False, mount=lambda: 1)
            self.assertNotIn("broken", check)
            now = check["due"]
        check = self.check(self.FILMS, now, readable=lambda p: False, mount=lambda: 1)
        self.assertEqual(len(check["broken"]), 5)
        self.assertEqual(check["due"], now + 7 * 86400)
        check = self.check(self.FILMS, check["due"], readable=lambda p: False, mount=lambda: 1)
        self.assertEqual(check["starts"], 1, "the count starts again for the next week")

    def test_a_mount_that_changes_every_time_doesnt_hide_the_failures(self):
        mounts, now = iter(range(10)), NOW
        for _ in range(3):
            check = self.check(self.FILMS, now, readable=lambda p: False, mount=lambda: next(mounts))
            now = check["due"]
        self.assertEqual(len(check["broken"]), 5)

    def test_a_read_check_cut_short_by_a_restart_runs_again(self):
        """A new mount reaches this service by restarting it, which ends the thread with nothing said."""
        with patch("threading.Thread.start"):
            self.assertTrue(recovery["read_check_tick"](self.state, self.FILMS, NOW))
        recovery["READ_CHECK"].release()
        check = self.check(self.FILMS, NOW + 6 * 3600, readable=lambda p: "3" not in p, mount=lambda: 1)
        self.assertEqual(check["broken"], ["Film 3"])

    def test_a_read_check_that_never_finishes_isnt_repeated_for_ever(self):
        """A file that brings Decypharr down when read ends every run."""
        now, starts = NOW, 0
        while now < NOW + 6 * 86400:
            with patch("threading.Thread.start"):
                if recovery["read_check_tick"](self.state, self.FILMS, now):
                    starts += 1
                    recovery["READ_CHECK"].release()
            now += 3600
        self.assertEqual(starts, 3)

    def test_an_outage_doesnt_use_up_the_tries(self):
        now = NOW
        for _ in range(4):
            check = self.check(self.FILMS, now, readable=lambda p: False, mount=lambda: 1, outage=lambda start: True)
            now = check["due"]
        self.assertNotIn("broken", self.check(self.FILMS, now, readable=lambda p: False, mount=lambda: 1))

    def test_most_files_are_counted_as_files_not_titles(self):
        def files(*seasons):
            return [{"label": "Show season 1", "seriesId": 1, "file": {"path": f"/l/{n}.mkv"}} for n in seasons]
        check = self.check(files(1, 2, 3), NOW, readable=lambda p: False, mount=lambda: 1)
        self.assertNotIn("broken", check, "three files under one title")

    def test_the_mount_is_known_by_its_device_and_start(self):
        with tempfile.TemporaryDirectory() as folder:
            before = recovery["mount_id"](folder)
            self.assertEqual(recovery["mount_id"](folder), before)
            os.utime(folder, (1, 1))
            self.assertNotEqual(recovery["mount_id"](folder), before)
            self.assertIsNone(recovery["mount_id"](folder + "/dead"))


if __name__ == "__main__":
    unittest.main()
