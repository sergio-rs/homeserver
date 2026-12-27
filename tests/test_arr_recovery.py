"""Recovery persists failures, preserves credentials and limits searches to eligible requests."""
import contextlib
import hashlib
import io
import json
import os
import runpy
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
with patch.dict(os.environ, {"MEDIA_LANGUAGE": "es"}):  # the Spanish checks
    recovery = runpy.run_path(str(ROOT / "services/arr-recovery/app.py"))
adapter = runpy.run_path(str(ROOT / "services/torznab-torrentio/app.py"))


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "recovery.json"
        self.state = recovery["State"](self.path)

    def test_permanent_and_temporary_failures_survive_restart(self):
        self.state.record({"a" * 40}, "permanent", now=100)
        self.state.record({"b" * 40}, "temporary", now=100)
        state = recovery["State"](self.path)
        self.assertTrue(state.denied("a" * 40, now=999999))
        self.assertTrue(state.denied("b" * 40, now=699))
        self.assertFalse(state.denied("b" * 40, now=701))
        state.record({"a" * 40}, "temporary", now=200)
        self.assertTrue(state.denied("a" * 40, now=999999))
        state.record({"c" * 40}, "service", now=100)
        self.assertFalse(state.denied("c" * 40, now=101))

    def test_generic_errors_are_not_permanent(self):
        classify = recovery["failure_kind"]
        self.assertEqual(classify(400, b"realdebrid API error: Status: 451"), "permanent")
        self.assertEqual(classify(400, b"realdebrid infringing_file"), "permanent")
        self.assertEqual(classify(500, b"connection refused"), "temporary")
        self.assertEqual(classify(429, b"rate limited"), "temporary")
        self.assertEqual(classify(401, b"invalid token"), "service")
        self.assertEqual(classify(400, b"realdebrid API error: Status: 401"), "service")
        self.assertIsNone(classify(200, b"Ok."))

    def test_real_debrid_refusal_with_torbox_only_rules_out_real_debrid(self):
        classify = recovery["failure_kind"]
        refusal = b"realdebrid API error: Status: 451\ntorrent: X not cached"
        self.assertEqual(classify(400, refusal, fallback=True), "realdebrid_451")
        self.state.record({"a" * 40}, "realdebrid_451", now=100)
        self.assertFalse(self.state.denied("a" * 40, now=101))
        items = [{"title": "Film 2020 1080p", "infohash": "a" * 40, "size": 10, "seeders": 1000,
                  "providers": providers} for providers in ({"realdebrid"}, {"realdebrid", "torbox"})]
        with patch.dict(adapter["CONFIG"], recovery_state=str(self.path)):
            for item, shown in zip(items, (0, 1)):
                root = ET.fromstring(adapter["rss"]([item], 2000))
                self.assertEqual(len(root.findall("./channel/item")), shown)

    def test_adding_torbox_releases_earlier_real_debrid_blocks(self):
        self.state.record({"a" * 40}, "permanent", now=100)
        self.state.record({"b" * 40}, "temporary", now=100)
        state = recovery["State"](self.path, fallback=True)
        self.assertFalse(state.denied("a" * 40, now=101))
        self.assertEqual(state.data["hashes"]["a" * 40]["reason"], "realdebrid_451")
        self.assertTrue(state.denied("b" * 40, now=101))

    def test_magnets_and_uploaded_torrents_share_hash_identity(self):
        info = b"d6:lengthi100e4:name8:file.mkve"
        torrent = b"d8:announce14:https://test/x4:info" + info + b"e"
        expected = hashlib.sha1(info).hexdigest()
        self.assertEqual(recovery["torrent_hash"](torrent), expected)
        body = urllib.parse.urlencode({"urls": "magnet:?xt=urn:btih:" + expected.upper()}).encode()
        self.assertEqual(recovery["request_hashes"](body, "application/x-www-form-urlencoded"), {expected})
        multipart = (b'--test\r\nContent-Disposition: form-data; name="torrents"; filename="x.torrent"'
                     b'\r\nContent-Type: application/x-bittorrent\r\n\r\n' + torrent + b'\r\n--test--\r\n')
        self.assertEqual(recovery["request_hashes"](multipart, "multipart/form-data; boundary=test"), {expected})
        http_body = urllib.parse.urlencode({"urls": "https://indexer.test/file.torrent"}).encode()
        self.assertEqual(recovery["request_hashes"](http_body, "", lambda url: {expected}), {expected})

    def test_adapter_filters_both_sources_even_with_cached_search_results(self):
        self.state.record({"a" * 40}, "permanent")
        self.state.record({"b" * 40}, "temporary")
        items = [{"title": "Show S01E01 1080p", "infohash": h * 40, "size": 10, "seeders": 1000}
                 for h in "abc"]
        with patch.dict(adapter["CONFIG"], recovery_state=str(self.path)):
            root = ET.fromstring(adapter["rss"](items, 5000))
        self.assertEqual(len(root.findall("./channel/item")), 1)
        self.assertEqual(root.findtext("./channel/item/guid"), "c" * 40)

    def test_searches_are_delayed_bounded_and_do_not_touch_playable_files(self):
        issued = []
        movies = [{"id": 1, "monitored": True, "hasFile": False, "isAvailable": True},
                  {"id": 2, "monitored": True, "hasFile": True, "isAvailable": True},
                  {"id": 3, "monitored": False, "hasFile": False, "isAvailable": True},
                  {"id": 4, "monitored": True, "hasFile": False, "isAvailable": False}]
        def call(path, body=None):
            if body:
                issued.append(body)
                return {"id": len(issued)}
            return movies if path == "movie" else ([] if path == "command" else {"records": []})
        tick = recovery["retry_tick"]
        self.assertEqual(tick(self.state, call, "radarr", 100, grace=10), 0)
        self.assertEqual(tick(self.state, call, "radarr", 110, grace=10, max_attempts=2, base_delay=10), 1)
        self.assertEqual(tick(self.state, call, "radarr", 119, max_attempts=2), 0)
        self.assertEqual(tick(self.state, call, "radarr", 120, max_attempts=2, base_delay=10), 1)
        reloaded = recovery["State"](self.path)
        self.assertEqual(tick(reloaded, call, "radarr", 99999, max_attempts=2), 0)
        self.assertEqual(issued, [{"name": "MoviesSearch", "movieIds": [1]}] * 2)
        movies[0]["hasFile"] = True
        tick(reloaded, call, "radarr", 100000)
        self.assertEqual(reloaded.data["jobs"], {})

    def test_sonarr_skips_future_unmonitored_and_active_content(self):
        issued = []
        episodes = [{"id": i, "seriesId": 10, "monitored": True, "hasFile": False,
                     "airDateUtc": "2020-01-01T00:00:00Z"} for i in range(1, 6)]
        episodes[2]["airDateUtc"] = "2099-01-01T00:00:00Z"
        episodes[3]["monitored"] = False
        episodes[4]["hasFile"] = True
        def call(path, body=None):
            if body:
                issued.append(body)
                return {"id": 1}
            if path.startswith("wanted/"):
                return {"records": episodes, "totalRecords": 5}
            if path.startswith("queue"):
                return {"records": [{"episodeId": 1}]}
            return [{"status": "started", "name": "EpisodeSearch", "body": {"episodeIds": [2]}}]
        recovery["retry_tick"](self.state, call, "sonarr", 2000000000, grace=0)
        self.assertEqual(issued, [])
        self.assertEqual(set(self.state.data["jobs"]), {"sonarr:1", "sonarr:2"})

    def test_one_episode_per_search_by_default(self):
        episodes = [{"id": i, "seriesId": 5, "seasonNumber": 1, "monitored": True, "hasFile": False,
                     "airDateUtc": "2020-01-01T00:00:00Z"} for i in (1, 2, 3)]
        issued = []
        def call(path, body=None):
            if body:
                issued.append(body)
                return {"id": len(issued)}
            if path.startswith("wanted/"):
                return {"records": episodes, "totalRecords": 3}
            return {"records": []} if path.startswith("queue") else []
        recovery["retry_tick"](self.state, call, "sonarr", 2000000000, grace=0)
        self.assertEqual(issued, [{"name": "EpisodeSearch", "episodeIds": [1]}])

    def test_a_season_with_no_file_is_searched_as_a_season(self):
        issued = []
        episodes = [{"id": i, "seriesId": 35, "seasonNumber": season, "monitored": True,
                     "hasFile": False, "airDateUtc": "2010-01-01T00:00:00Z"}
                    for i, season in enumerate([3, 3, 3, 6], start=1)]
        series = [{"id": 35, "seasons": [
            {"seasonNumber": 3, "monitored": True, "statistics": {"episodeFileCount": 0}},
            {"seasonNumber": 6, "monitored": True, "statistics": {"episodeFileCount": 6}}]}]
        def call(path, body=None):
            if body:
                issued.append(body)
                return {"id": len(issued)}
            if path.startswith("wanted/"):
                return {"records": episodes, "totalRecords": len(episodes)}
            if path == "series":
                return series
            return {"records": []} if path.startswith("queue") else []
        self.assertEqual(recovery["retry_tick"](self.state, call, "sonarr", 2000000000, grace=0), 2)
        self.assertEqual(issued, [{"name": "SeasonSearch", "seriesId": 35, "seasonNumber": 3},
                                  {"name": "EpisodeSearch", "episodeIds": [4]}])
        self.assertEqual([self.state.data["jobs"][f"sonarr:{i}"]["attempts"] for i in (1, 2, 3, 4)], [1, 1, 1, 1])

    def test_missing_episodes_of_a_season_can_share_one_search(self):
        issued = []
        episodes = [{"id": i, "seriesId": series, "seasonNumber": season, "monitored": True,
                     "hasFile": False, "airDateUtc": "2020-01-01T00:00:00Z"}
                    for i, (series, season) in enumerate([(5, 7)] * 4 + [(5, 8), (6, 1)], start=1)]
        def call(path, body=None):
            if body:
                issued.append(body)
                return {"id": len(issued)}
            if path.startswith("wanted/"):
                return {"records": episodes, "totalRecords": len(episodes)}
            return {"records": []} if path.startswith("queue") else []
        tick = recovery["retry_tick"]
        self.assertEqual(tick(self.state, call, "sonarr", 2000000000, grace=0, batch=25), 2)
        self.assertEqual(issued, [{"name": "EpisodeSearch", "episodeIds": [1, 2, 3, 4]},
                                  {"name": "EpisodeSearch", "episodeIds": [5]}])
        self.assertEqual(self.state.data["jobs"]["sonarr:4"]["attempts"], 1)
        self.assertEqual(self.state.data["jobs"]["sonarr:6"]["attempts"], 0)
        tick(self.state, call, "sonarr", 2000000001)
        self.assertEqual(issued[2:], [{"name": "EpisodeSearch", "episodeIds": [6]}])

    def test_refused_upgrades_leave_after_half_an_hour_and_are_not_grabbed_again(self):
        def record(ident, added, *messages):
            return {"id": ident, "downloadId": str(ident), "title": f"Release {ident}", "status": "completed",
                    "trackedDownloadState": "importPending", "added": added,
                    "statusMessages": [{"title": "Release", "messages": [m]} for m in messages]}
        not_upgrade = "Not a Custom Format upgrade for existing episode file(s)."
        imported = "Episode file already imported at 10/16/2026"
        queue = [record(1, "2026-10-16T22:00:00Z", not_upgrade),
                 record(2, "2026-10-16T22:50:00Z", not_upgrade),  # ten minutes ago
                 record(3, "2026-10-16T22:00:00Z", not_upgrade, imported),  # the rest of it came in: waits 3 h
                 record(4, "2026-10-16T19:00:00Z", not_upgrade, imported),
                 record(5, "2026-10-16T22:00:00Z", not_upgrade, "Unable to determine if file is a sample"),
                 record(6, "2026-10-16T22:00:00Z", "Episode 1x03 was not found in the grabbed release")]
        calls = []
        def call(path, body=None, method=None):
            calls.append((method, path))
            return {"records": queue} if path.startswith("queue?") else None
        now = datetime.fromisoformat("2026-10-16T23:00:00+00:00").timestamp()
        self.assertEqual(recovery["stuck_tick"](call, now, readable=lambda path: True), 2)
        self.assertEqual([c for c in calls if c[0] == "DELETE"], [
            ("DELETE", "queue/1?removeFromClient=false&blocklist=true&skipRedownload=true"),
            ("DELETE", "queue/4?removeFromClient=false&blocklist=false&skipRedownload=true")])

    def refused_episode(self, title="Show S04E02 [HDTV 720p][AC3 5.1 Castellano] [SPANISH]", audio="eng", **changes):
        """refused_spanish_tick on one queued episode; returns a tick(now) and the commands sent."""
        record = {"id": 1, "downloadId": "abc", "seriesId": 10, "episodeId": 50, "title": "720p 4x02", "status": "completed",
                  "trackedDownloadState": "importBlocked", "outputPath": "/srv/debrid/__all__/720p 4x02",
                  "statusMessages": [{"title": "One or more episodes expected",
                                      "messages": ["Not a Custom Format upgrade for existing episode file(s)."]}]}
        record.update(changes)
        queue = record.pop("queue", [record])
        issued = []
        def call(path, body=None):
            if body:
                issued.append(body)
                return {"id": 1}
            if path.startswith("history?"):
                return {"records": [{"sourceTitle": title, "quality": {"quality": {"id": 4}}}]}
            if path == "qualityprofile":
                return [{"id": 7, "name": "ES - 1080p + 4K"}, {"id": 8, "name": "Anime - original audio"}]
            if path == "series/10":
                return {"id": 10, "title": "Show", "qualityProfileId": 7}
            if path == "episode/50":
                return {"id": 50, "monitored": True, "episodeFileId": 9}
            if path == "episodefile/9":
                return {"id": 9, "languages": [{"name": "English"}],
                        "mediaInfo": {"audioLanguages": audio, "audioStreamCount": 1}}
            return {"records": queue} if path.startswith("queue") else None
        walk = lambda folder: [(folder, [], ["720p 4x02.mkv"])]
        size = lambda path: 500 * 1024 ** 2
        return (lambda now: recovery["refused_spanish_tick"](self.state, call, now, walk=walk, size=size)), issued

    def test_a_refused_castilian_episode_is_imported_over_english(self):
        tick, issued = self.refused_episode()
        self.assertEqual(tick(1000), 1)
        self.assertEqual(len(issued), 1)
        command = issued[0]
        self.assertEqual(command["name"], "ManualImport")
        self.assertEqual(command["files"][0]["episodeIds"], [50])
        self.assertEqual(command["files"][0]["path"], "/srv/debrid/__all__/720p 4x02/720p 4x02.mkv")
        self.assertEqual(command["files"][0]["languages"], [{"id": 3, "name": "Spanish"}])

    def test_a_castilian_episode_with_a_name_sonarr_cannot_parse_is_imported(self):
        tick, issued = self.refused_episode(statusMessages=[{"title": "StrangerThings720p2x05 [www.newpct1.com]",
                                                             "messages": ["Unable to parse file"]}])
        self.assertEqual(tick(1000), 1)
        self.assertEqual(issued[0]["files"][0]["episodeIds"], [50])

    def test_a_refused_episode_gets_two_tries_ten_minutes_apart(self):
        tick, issued = self.refused_episode()
        for now in (1000, 1100, 1600, 2200):
            tick(now)
        self.assertEqual(len(issued), 2)

    def test_refused_releases_that_do_not_qualify_stay_for_stuck_tick(self):
        for changes in ({"title": "Show S04E02 1080p WEB"}, {"title": "Show S04E02 [Castellano y Latino]"},
                        {"audio": "spa"}, {"statusMessages": [{"title": "", "messages": ["Episode file already imported"]}]},
                        {"status": "downloading"}):
            with self.subTest(changes):
                self.setUp()
                tick, issued = self.refused_episode(**changes)
                self.assertEqual(tick(1000), 0)
                self.assertEqual(issued, [])

    def test_a_refused_pack_is_not_imported_as_one_episode(self):
        other = {"id": 2, "downloadId": "abc", "seriesId": 10, "episodeId": 51, "status": "completed"}
        first = {"id": 1, "downloadId": "abc", "seriesId": 10, "episodeId": 50, "status": "completed",
                 "trackedDownloadState": "importBlocked", "outputPath": "/x", "statusMessages": [
                     {"title": "", "messages": ["Not a Custom Format upgrade"]}]}
        tick_pack, issued_pack = self.refused_episode(queue=[first, other])
        self.assertEqual(tick_pack(1000), 0)
        self.assertEqual(issued_pack, [])

    def test_a_refused_film_that_has_a_file_leaves_though_radarr_queue_has_no_has_file(self):
        def record(ident, file_id):
            return {"id": ident, "downloadId": str(ident), "title": f"Film {ident}", "status": "completed",
                    "trackedDownloadState": "importPending", "added": "2026-10-16T22:00:00Z", "movieId": ident,
                    "movie": {"monitored": True, "movieFileId": file_id},  # as Radarr's queue records have it
                    "statusMessages": [{"title": "Film", "messages": ["Not a Custom Format upgrade"]}]}
        queue = [record(1, 136), record(2, 0)]
        calls = []
        def call(path, body=None, method=None):
            calls.append((method, path))
            return {"records": queue} if path.startswith("queue?") else None
        now = datetime.fromisoformat("2026-10-16T23:00:00+00:00").timestamp()
        self.assertEqual(recovery["stuck_tick"](call, now, kind="radarr"), 1)
        self.assertEqual(calls[-1], ("DELETE", "queue/1?removeFromClient=false&blocklist=true&skipRedownload=true"))

    def test_a_pack_still_bringing_missing_episodes_stays_though_its_first_entry_is_not_an_upgrade(self):
        def record(ident, episode, message):
            return {"id": ident, "downloadId": "OP", "title": "One Piece 001-600", "status": "completed",
                    "trackedDownloadState": "importPending", "added": "2026-10-01T00:00:00Z", "episodeId": episode,
                    "statusMessages": [{"title": "One Piece - 001", "messages": [message]}]}
        queue = [record(1, 101, "Not an upgrade for existing episode file(s)"), record(2, 102, "")]
        episodes = {101: {"id": 101, "monitored": True, "hasFile": True},
                    102: {"id": 102, "monitored": True, "hasFile": False}}  # S08, just requested
        calls = []
        def call(path, body=None, method=None):
            calls.append((method, path))
            if path.startswith("queue?"):
                return {"records": queue}
            if path.startswith("episode?"):
                return list(episodes.values())
            return None
        now = datetime.fromisoformat("2026-10-16T23:00:00+00:00").timestamp()
        self.assertEqual(recovery["stuck_tick"](call, now), 0)
        episodes[102]["monitored"] = False  # nobody follows the rest: nothing left for it to bring
        self.assertEqual(recovery["stuck_tick"](call, now), 1)
        self.assertEqual(calls[-1], ("DELETE", "queue/1?removeFromClient=false&blocklist=false&skipRedownload=true"))

    def test_a_pack_matched_only_by_the_indexers_id_is_blocklisted_whatever_it_would_bring(self):
        blocked = ("Found matching series via grab history, but release was matched to series by ID. "
                   "Automatic import is not possible. See the FAQ for details.")
        def record(ident, episode):
            return {"id": ident, "downloadId": "OPM", "status": "completed", "trackedDownloadState": "importBlocked",
                    "title": "[AnimeRG] One Punch Man (2019) (Season 2 Complete) (00-12)", "episodeId": episode,
                    "added": "2026-11-23T21:20:09Z", "statusMessages": [{"title": "pack", "messages": [blocked]}]}
        queue = [record(1, 101), record(2, 102)]
        for special in ({"monitored": False, "hasFile": False}, {"monitored": True, "hasFile": False}):
            with self.subTest(special=special):
                episodes = [{"id": 101, "monitored": True, "hasFile": True}, {"id": 102, **special}]
                calls = []
                def call(path, body=None, method=None):
                    calls.append((method, path))
                    return {"records": queue} if path.startswith("queue?") else episodes if path.startswith("episode?") else None
                grabbed = datetime.fromisoformat("2026-11-23T21:20:09+00:00").timestamp()
                self.assertEqual(recovery["stuck_tick"](call, grabbed + 3600), 0)  # a person has 3 hours
                self.assertEqual(recovery["stuck_tick"](call, grabbed + 4 * 3600), 1)
                self.assertEqual(calls[-1], ("DELETE", "queue/1?removeFromClient=false&blocklist=true&skipRedownload=true"))

    def test_unreadable_packs_are_blocklisted_once_and_kept_in_the_client(self):
        def record(ident, download, message):
            return {"id": ident, "downloadId": download, "title": f"Pack {download}", "status": "completed",
                    "trackedDownloadState": "importPending", "added": "2026-10-01T00:00:00Z",
                    "statusMessages": [{"title": "Pack", "messages": [message]}]}
        none = "No files found are eligible for import in /srv/library/downloads/sonarr/Pack"
        sample = "Unable to determine if file is a sample"
        not_upgrade = "Not a Custom Format upgrade for existing episode file(s)."
        queue = [record(1, "A", none), record(2, "A", none), record(3, "B", sample),
                 record(4, "C", not_upgrade), dict(record(5, "D", sample), statusMessages=[
                     {"title": "e1", "messages": [not_upgrade]}, {"title": "e2", "messages": [sample]}])]
        calls = []
        def call(path, body=None, method=None):
            calls.append((method, path))
            return {"records": queue} if path.startswith("queue?") else None
        now = datetime.fromisoformat("2026-10-16T23:00:00+00:00").timestamp()
        self.assertEqual(recovery["stuck_tick"](call, now), 4)
        self.assertEqual(calls[1:], [
            ("DELETE", "queue/1?removeFromClient=false&blocklist=true&skipRedownload=true"),
            ("DELETE", "queue/3?removeFromClient=false&blocklist=true&skipRedownload=true"),
            ("DELETE", "queue/4?removeFromClient=false&blocklist=true&skipRedownload=true"),
            ("DELETE", "queue/5?removeFromClient=false&blocklist=true&skipRedownload=true")])

    def test_split_pack_entries_without_a_grab_date_leave_after_a_day_in_the_queue(self):
        def record(ident, download, message):
            return {"id": ident, "downloadId": download, "title": f"Pack {download}", "status": "completed",
                    "trackedDownloadState": "importPending",  # no "added": Decypharr's split of a pack
                    "statusMessages": [{"title": "Pack", "messages": [message]}]}
        queue = [record(1, "S01", "No files found are eligible for import in /srv/library/downloads/sonarr/Pack"),
                 record(2, "S03", "Episode file already imported at 10/20/2026"),
                 record(3, "S04", "Not a Custom Format upgrade for existing episode file(s).")]
        calls = []
        def call(path, body=None, method=None):
            calls.append((method, path))
            return {"records": queue} if path.startswith("queue?") else None
        now = datetime.fromisoformat("2026-10-16T23:00:00+00:00").timestamp()
        self.assertEqual(recovery["stuck_tick"](call, now, state=self.state), 0)  # first seen now
        self.assertEqual(recovery["stuck_tick"](call, now + 3600), 0)  # no state: never stuck
        reloaded = recovery["State"](self.path)
        self.assertEqual(recovery["stuck_tick"](call, now + 86400, state=reloaded), 3)
        self.assertEqual([c for c in calls if c[0] == "DELETE"], [
            ("DELETE", "queue/1?removeFromClient=false&blocklist=false&skipRedownload=true"),
            ("DELETE", "queue/2?removeFromClient=false&blocklist=false&skipRedownload=true"),
            ("DELETE", "queue/3?removeFromClient=false&blocklist=false&skipRedownload=true")])
        queue.clear()
        recovery["stuck_tick"](call, now + 90000, state=reloaded)
        self.assertEqual(reloaded.data["undatedQueue"], {})

    def test_radarr_pass_keeps_the_first_seen_time_of_sonarr_split_entries(self):
        queue = [{"id": 1, "downloadId": "S04", "title": "Pack S04", "status": "completed",
                  "trackedDownloadState": "importPending",  # no "added"
                  "statusMessages": [{"title": "Pack", "messages": ["Not a Custom Format upgrade"]}]}]
        calls = []
        def sonarr(path, body=None, method=None):
            calls.append((method, path))
            return {"records": queue} if path.startswith("queue?") else None
        def radarr(path, body=None, method=None):
            return {"records": []} if path.startswith("queue?") else None
        now = datetime.fromisoformat("2026-10-16T23:00:00+00:00").timestamp()
        tick = recovery["stuck_tick"]
        for hours in (0, 1, 2):  # the worker runs both apps every pass
            self.assertEqual(tick(sonarr, now + hours * 3600, state=self.state, kind="sonarr"), 0)
            tick(radarr, now + hours * 3600, state=self.state, kind="radarr")
        self.assertEqual(tick(sonarr, now + 3 * 3600, state=self.state, kind="sonarr"), 1)
        self.assertEqual(calls[-1], ("DELETE", "queue/1?removeFromClient=false&blocklist=false&skipRedownload=true"))

    def test_stuck_downloads_leave_after_three_hours(self):
        def record(ident, added, message):
            return {"id": ident, "downloadId": str(ident), "title": f"R{ident}", "status": "completed",
                    "trackedDownloadState": "importPending", "added": added,
                    "statusMessages": [{"title": "R", "messages": [message]}]}
        queue = [record(1, "2026-10-16T19:00:00Z", "Unable to determine if file is a sample"),
                 record(2, "2026-10-16T21:00:00Z", "Unable to determine if file is a sample"),  # 2 h: waits
                 record(3, "2026-10-16T19:00:00Z", "Not a Custom Format upgrade for existing episode file(s).")]
        calls = []
        def call(path, body=None, method=None):
            calls.append((method, path))
            return {"records": queue} if path.startswith("queue?") else None
        now = datetime.fromisoformat("2026-10-16T23:00:00+00:00").timestamp()
        self.assertEqual(recovery["stuck_tick"](call, now), 2)
        self.assertEqual([c for c in calls if c[0] == "DELETE"],
                         [("DELETE", "queue/1?removeFromClient=false&blocklist=true&skipRedownload=true"),
                          ("DELETE", "queue/3?removeFromClient=false&blocklist=true&skipRedownload=true")])

    def test_pack_whose_episodes_were_imported_since_the_grab_leaves_the_queue(self):
        refused = "Episode 7x06 was not found in the grabbed release: Show.S07E01.mkv"
        queue = [{"id": e, "downloadId": "PACK", "episodeId": 700 + e, "title": "Show.S07", "status": "completed",
                  "trackedDownloadState": "importBlocked", "added": "2026-10-16T00:00:00Z",
                  "episode": {"id": 700 + e, "monitored": True, "hasFile": e == 1},  # as at the grab
                  "statusMessages": [{"title": "x", "messages": [refused]}]} for e in (1, 2, 3)]
        now_on_disk = {701: True, 702: True, 703: True}
        calls = []
        def call(path, body=None, method=None):
            calls.append((method, path))
            if path.startswith("queue?"):
                return {"records": queue}
            if path.startswith("episode?"):
                ids = [int(p.split("=")[1]) for p in path.split("?")[1].split("&")]
                return [{"id": i, "monitored": True, "hasFile": now_on_disk[i]} for i in ids]
        now = datetime.fromisoformat("2026-10-16T23:00:00+00:00").timestamp()
        self.assertEqual(recovery["stuck_tick"](call, now), 1)
        self.assertIn((None, "episode?episodeIds=701&episodeIds=702&episodeIds=703"), calls)
        self.assertEqual([c for c in calls if c[0] == "DELETE"],
                         [("DELETE", "queue/1?removeFromClient=false&blocklist=false&skipRedownload=true")])
        now_on_disk[703] = False  # still missing one: the pack stays for a person
        calls.clear()
        self.assertEqual(recovery["stuck_tick"](call, now), 0)

    def test_split_seasons_nobody_follows_leave_the_queue_at_once(self):
        def record(ident, download, monitored):
            return {"id": ident, "downloadId": download, "title": f"Pack {download}", "status": "completed",
                    "trackedDownloadState": "importPending", "episode": {"monitored": monitored, "hasFile": False},
                    "statusMessages": []}
        queue = [record(1, "S05", False), record(2, "S05", False), record(3, "S04", True), record(4, "S06", False)]
        queue.append(dict(record(5, "PACK", False), added="2026-10-16T22:59:00Z"))  # dated: waits as before
        calls = []
        def call(path, body=None, method=None):
            calls.append((method, path))
            return {"records": queue} if path.startswith("queue?") else None
        now = datetime.fromisoformat("2026-10-16T23:00:00+00:00").timestamp()
        self.assertEqual(recovery["stuck_tick"](call, now, state=self.state), 2)
        self.assertEqual([c for c in calls if c[0] == "DELETE"], [
            ("DELETE", "queue/1?removeFromClient=false&blocklist=false&skipRedownload=true"),
            ("DELETE", "queue/4?removeFromClient=false&blocklist=false&skipRedownload=true")])

    def test_a_stuck_pack_whose_episodes_are_all_in_the_library_leaves_the_queue(self):
        def record(ident, download, episode, has_file):
            return {"id": ident, "downloadId": download, "title": f"Pack {download}", "status": "completed",
                    "trackedDownloadState": "importBlocked", "added": "2026-10-01T00:00:00Z",
                    "episode": {"id": episode, "hasFile": has_file},
                    "statusMessages": [{"title": "x", "messages": ["Episode 2x01 was not found in the grabbed release"]}]}
        queue = [record(1, "A", 1, True), record(2, "A", 2, True), record(3, "B", 3, True), record(4, "B", 4, False)]
        calls = []
        def call(path, body=None, method=None):
            calls.append((method, path))
            return {"records": queue} if path.startswith("queue?") else None
        now = datetime.fromisoformat("2026-10-16T23:00:00+00:00").timestamp()
        self.assertEqual(recovery["stuck_tick"](call, now), 1)
        self.assertIn("includeEpisode=true", calls[0][1])
        self.assertEqual(calls[1:], [("DELETE", "queue/1?removeFromClient=false&blocklist=false&skipRedownload=true")])

    def test_a_show_waits_while_a_grab_is_still_reaching_the_queue(self):
        history = {1: [{"downloadId": "BATCH", "seriesId": 9}, {"downloadId": "DONE", "seriesId": 8},
                       {"downloadId": "Q", "seriesId": 7}, {"downloadId": "REMOVED", "seriesId": 6}],
                   3: [{"downloadId": "DONE"}], 4: [], "downloadIgnored": [{"downloadId": "REMOVED"}]}
        def call(path, body=None, method=None):
            if path.startswith("history/since"):
                event = path.rsplit("eventType=", 1)[1]
                return history[int(event) if event.isdigit() else event]
            if path.startswith("queue"):
                return {"records": [{"downloadId": "Q", "episodeId": 70, "seriesId": 7}]}
            return []
        busy, busy_series = recovery["busy_content"](call, "sonarr", 2000000000)
        self.assertEqual(busy, {70})
        self.assertEqual(busy_series, {9})

    def test_a_show_waits_while_a_misnamed_pack_sits_in_the_queue(self):
        history = {1: [{"downloadId": "PACK", "seriesId": 5, "episodeId": 77}], 3: [], 4: [], "downloadIgnored": []}
        def call(path, body=None, method=None):
            if path.startswith("history/since"):
                event = path.rsplit("eventType=", 1)[1]
                return history[int(event) if event.isdigit() else event]
            if path.startswith("queue"):
                return {"records": [{"downloadId": "PACK", "episodeId": 89, "seriesId": 5}]}
            return []
        self.assertEqual(recovery["busy_content"](call, "sonarr", 2000000000)[1], {5})
        history[1][0]["episodeId"] = 89  # grabbed for the episode the queue lists: a normal download
        self.assertEqual(recovery["busy_content"](call, "sonarr", 2000000000)[1], set())

    def test_no_new_searches_while_one_waits_its_turn(self):
        missing = {"records": [{"id": 1, "seriesId": 9, "seasonNumber": 1, "airDateUtc": "2020-01-01T00:00:00Z",
                                "monitored": True, "hasFile": False, "series": {"title": "Show"}, "episodeNumber": 1}]}
        commands = [{"name": "EpisodeSearch", "status": "queued", "body": {"episodeIds": [50]}}]
        issued = []
        def call(path, body=None, method=None):
            if path == "command":
                if body is None:
                    return commands
                issued.append(body)
                return {"id": 7}
            if path.startswith("wanted/missing"):
                return missing
            return {"records": []} if path.startswith("queue") else []
        tick = recovery["retry_tick"]
        self.assertEqual(tick(self.state, call, "sonarr", 2000000000, grace=0), 0)
        commands[0]["status"] = "started"
        commands.append(dict(commands[0]))  # two running: the third slot stays for the queue check
        self.assertEqual(tick(self.state, call, "sonarr", 2000000001, grace=0), 0)
        commands.pop()  # one running: room for another
        self.assertEqual(tick(self.state, call, "sonarr", 2000000002, grace=0), 1)
        self.assertEqual(issued, [{"name": "EpisodeSearch", "episodeIds": [1]}])

    def test_stuck_downloads_hold_back_searches_until_cleared(self):
        issued = []
        episodes = [{"id": 1, "seriesId": 10, "seasonNumber": 3, "monitored": True, "hasFile": False,
                     "airDateUtc": "2020-01-01T00:00:00Z"}]
        queue = [{"episodeId": 1, "seriesId": 10, "status": "completed",
                  "trackedDownloadState": "importBlocked", "added": "2026-10-16T22:00:00Z"}]
        def call(path, body=None):
            if body:
                issued.append(body)
                return {"id": 1}
            if path.startswith("wanted/"):
                return {"records": episodes, "totalRecords": 1}
            return {"records": queue} if path.startswith("queue") else []
        now = datetime.fromisoformat("2026-10-16T23:00:00+00:00").timestamp()
        recovery["retry_tick"](self.state, call, "sonarr", now, grace=0)
        recovery["retry_tick"](self.state, call, "sonarr", now + 7 * 86400)
        self.assertEqual(issued, [])  # another pack of the same episode would get stuck beside it
        queue.clear()
        recovery["retry_tick"](self.state, call, "sonarr", now + 7 * 86400 + 1)
        self.assertEqual(issued, [{"name": "EpisodeSearch", "episodeIds": [1]}])

    def test_episodes_queued_past_the_first_page_are_not_searched(self):
        issued = []
        episodes = [{"id": i, "seriesId": 10, "seasonNumber": 1, "monitored": True, "hasFile": False,
                     "airDateUtc": "2020-01-01T00:00:00Z"} for i in (1, 2)]
        pages = {1: [{"episodeId": 1, "seriesId": 10}], 2: [{"episodeId": 2, "seriesId": 10}]}
        def call(path, body=None):
            if body:
                issued.append(body)
                return {"id": 1}
            if path.startswith("wanted/"):
                return {"records": episodes, "totalRecords": 2}
            if path.startswith("queue?"):
                page = int(urllib.parse.parse_qs(path.split("?", 1)[1])["page"][0])
                return {"records": pages.get(page, []), "totalRecords": 1001}
            return []
        recovery["retry_tick"](self.state, call, "sonarr", 2000000000, grace=0)
        self.assertEqual(issued, [])

    def test_files_without_spanish_audio_are_searched_again_weekly(self):
        issued = []
        series = [{"id": 10, "title": "Show", "monitored": True, "qualityProfileId": 7,
                   "seasons": [{"seasonNumber": 1, "monitored": True}, {"seasonNumber": 2, "monitored": True},
                               {"seasonNumber": 3, "monitored": False}]},
                  {"id": 11, "title": "Anime", "monitored": True, "qualityProfileId": 8,
                   "seasons": [{"seasonNumber": 1, "monitored": True}]}]
        files = {10: [{"seasonNumber": 1, "languages": [{"name": "English"}]},
                      {"seasonNumber": 2, "languages": [{"name": "English"}, {"name": "Spanish"}]},
                      {"seasonNumber": 3, "languages": [{"name": "English"}]}],
                 11: [{"seasonNumber": 1, "languages": [{"name": "Japanese"}]}]}
        queue = []
        def call(path, body=None):
            if body:
                issued.append(body)
                return {"id": len(issued)}
            if path == "qualityprofile":
                return [{"id": 7, "name": "ES - 1080p + 4K"}, {"id": 8, "name": "Anime - original audio"}]
            if path == "series":
                return series
            if path.startswith("episodefile?seriesId="):
                return files[int(path.rsplit("=", 1)[1])]
            return {"records": queue} if path.startswith("queue") else []
        tick = recovery["upgrade_tick"]
        self.assertEqual(tick(self.state, call, "sonarr", 0, grace=10), 0)
        queue.append({"episodeId": 5, "seriesId": 10})
        self.assertEqual(tick(self.state, call, "sonarr", 10, grace=10), 0)  # still downloading
        queue.clear()
        self.assertEqual(tick(self.state, call, "sonarr", 10, grace=10, interval=100), 1)
        self.assertEqual(issued, [{"name": "SeasonSearch", "seriesId": 10, "seasonNumber": 1}])
        reloaded = recovery["State"](self.path)
        self.assertEqual(tick(reloaded, call, "sonarr", 109, interval=100), 0)
        self.assertEqual(tick(reloaded, call, "sonarr", 110, interval=100), 1)
        files[10][0]["languages"].append({"name": "Spanish"})
        tick(reloaded, call, "sonarr", 1000)
        self.assertEqual(reloaded.data["upgrades"], {})
        self.assertEqual(len(issued), 2)

    def episode_search_tick(self, episodes):
        """upgrade_tick on one English season, every 7 days; returns a tick(now) and the commands sent."""
        issued = []
        def call(path, body=None):
            if body:
                issued.append(body)
                return {"id": 1}
            if path.startswith("episode?"):
                return episodes
            return {"records": []} if path.startswith("queue") else []
        files = [{"id": "10:1", "seriesId": 10, "season": 1, "profile": "ES - 1080p + 4K", "label": "Show season 1",
                  "file": {"id": i, "languages": [{"name": "English"}]}} for i in (5, 6)]
        return (lambda now: recovery["upgrade_tick"](self.state, call, "sonarr", now, grace=0, interval=7,
                                                     files=files)), issued

    def test_every_other_search_goes_by_episode_for_the_files_still_short(self):
        episodes = [{"id": 50, "episodeFileId": 5, "monitored": True}, {"id": 51, "episodeFileId": 6, "monitored": False},
                    {"id": 52, "episodeFileId": 7, "monitored": True}, {"id": 53, "episodeFileId": 0, "monitored": True}]
        tick, issued = self.episode_search_tick(episodes)
        for now in (100, 107, 114):
            tick(now)
        season = {"name": "SeasonSearch", "seriesId": 10, "seasonNumber": 1}
        self.assertEqual(issued, [season, {"name": "EpisodeSearch", "episodeIds": [50]}, season])

    def test_an_episode_search_stops_at_its_limit(self):
        limit = recovery["EPISODES_PER_SEARCH"]
        tick, issued = self.episode_search_tick([{"id": i, "episodeFileId": 5, "monitored": True}
                                                 for i in range(limit + 5)])
        tick(100)
        tick(107)
        self.assertEqual(issued[1]["episodeIds"], list(range(limit)))

    def test_a_season_with_no_episode_to_name_is_searched_as_a_season(self):
        tick, issued = self.episode_search_tick([])
        tick(100)
        tick(107)
        self.assertEqual([command["name"] for command in issued], ["SeasonSearch", "SeasonSearch"])

    def test_movies_without_spanish_audio_are_searched_again(self):
        issued = []
        movies = [{"id": 1, "monitored": True, "qualityProfileId": 7, "movieFile": {"languages": [{"name": "English"}]}},
                  {"id": 2, "monitored": True, "qualityProfileId": 7, "movieFile": {"languages": [{"name": "Spanish"}]}},
                  {"id": 3, "monitored": True, "qualityProfileId": 7},
                  {"id": 4, "monitored": False, "qualityProfileId": 7, "movieFile": {"languages": []}}]
        def call(path, body=None):
            if body:
                issued.append(body)
                return {"id": 1}
            if path == "qualityprofile":
                return [{"id": 7, "name": "ES - 1080p + 4K"}]
            return movies if path == "movie" else ({"records": []} if path.startswith("queue") else [])
        recovery["upgrade_tick"](self.state, call, "radarr", 100, grace=0, budget=5)
        self.assertEqual(issued, [{"name": "MoviesSearch", "movieIds": [1]}])

    def dub_season(self, lookup, **kwargs):
        """upgrade_tick on one anime season short of a dub; returns a tick(now) and the commands sent."""
        issued = []
        def call(path, body=None):
            if body:
                issued.append(body)
                return {"id": 1}
            return {"records": []} if path.startswith("queue") else []
        files = [{"id": "10:17", "seriesId": 10, "season": 17, "profile": "Anime - original audio", "dub": True,
                  "label": "Bleach season 17", "tvdbId": 74796, "imdbId": "tt0434665",
                  "file": {"id": 5, "mediaInfo": {"audioLanguages": "jpn"}}}]
        return (lambda now: recovery["upgrade_tick"](self.state, call, "sonarr", now, grace=0, interval=7,
                                                     slow_after=4, slow_interval=30, files=files,
                                                     lookup=lookup, **kwargs)), issued

    def test_a_dub_season_is_searched_in_full_monthly_whatever_the_lookup_says(self):
        tick, issued = self.dub_season(lambda call, item: False)
        for now in (100, 107, 114, 121):
            tick(now)
        self.assertEqual(len(issued), 1)
        tick(130)
        self.assertEqual(len(issued), 2)

    def test_after_four_searches_a_tagged_release_waits_for_the_monthly_search(self):
        # The same tagged pack comes up every week; Sonarr has turned it down four times.
        tick, issued = self.dub_season(lambda call, item: True)
        for now in (100, 107, 114, 121):
            tick(now)
        self.assertEqual(len(issued), 4)
        tick(128)
        self.assertEqual(len(issued), 4)

    def test_other_titles_go_monthly_after_four_searches(self):
        issued = []
        movies = [{"id": 1, "monitored": True, "qualityProfileId": 7, "movieFile": {"languages": [{"name": "English"}]}}]
        def call(path, body=None):
            if body:
                issued.append(body)
                return {"id": 1}
            if path == "qualityprofile":
                return [{"id": 7, "name": "ES - 1080p + 4K"}]
            return movies if path == "movie" else ({"records": []} if path.startswith("queue") else [])
        for now in (100, 107, 114, 121, 128):
            recovery["upgrade_tick"](self.state, call, "radarr", now, grace=0, interval=7, slow_after=4, slow_interval=30)
        self.assertEqual(len(issued), 4)
        self.assertEqual(self.state.data["upgrades"]["radarr:1"]["due"], 151)

    def test_a_season_with_another_shortfall_is_never_looked_up(self):
        files = [{"id": "11:1", "seriesId": 11, "season": 1, "profile": "Anime - original audio", "dub": True,
                  "label": "Anime season 1", "file": {"id": 7, "mediaInfo": {"audioLanguages": "spa"}}}]
        items = recovery["short_of_profile"](None, "sonarr", files)
        self.assertEqual(["lookup" in item for item in items], [False])

    def test_lookup_reads_the_adapter_tags_and_searches_when_it_cant_tell(self):
        item = {"label": "Bleach season 17", "lookup": {"seriesId": 10, "season": 17, "files": {5}, "tvdbId": 74796,
                                                        "imdbId": "tt0434665"}}
        call = lambda path: [{"episodeFileId": 4, "episodeNumber": 1}, {"episodeFileId": 5, "episodeNumber": 2}]
        def feed(*titles):
            body = "<rss><channel>" + "".join(f"<item><title>{t}</title></item>" for t in titles) + "</channel></rss>"
            return io.BytesIO(body.encode())
        urlopen = recovery["urllib"].request
        offer = recovery["spanish_on_offer"]
        with patch.object(urlopen, "urlopen", return_value=feed("Bleach S17 [Multi-Dub]")) as opened:
            self.assertFalse(offer(call, item))
        self.assertIn("season=17&ep=2", opened.call_args[0][0])
        with patch.object(urlopen, "urlopen", return_value=feed("Bleach S17", "Bleach S17 ZigZag [LATINO] [SubsES]")):
            self.assertTrue(offer(call, item))
        with patch.object(urlopen, "urlopen", side_effect=OSError("down")):
            self.assertTrue(offer(call, item))
        with patch.object(urlopen, "urlopen", return_value=io.BytesIO(b"not xml")):
            self.assertTrue(offer(call, item))
        self.assertTrue(offer(lambda path: [], item))  # no such episode: the full search decides

    def test_dashboard_lists_titles_without_spanish_longest_searched_first(self):
        report = recovery["spanish_report"]
        self.assertEqual(report(self.state, 0)["items"], [{"title": "Everything has the right audio", "status": "✓"}])
        self.state.data["upgrades"] = {"radarr:1": {"label": "Film (2020)", "due": 50, "searches": 0},
                                       "sonarr:5:1": {"label": "Show season 1", "due": 0, "searches": 4}}
        self.assertEqual(report(self.state, 0), {"count": 2, "items": [
            {"title": "Show season 1", "status": "4 searches, nothing better yet"},
            {"title": "Film (2020)", "status": "first search today"}]})

    def test_real_audio_tracks_decide_when_tagged(self):
        shortfall = recovery["shortfall"]
        spanish, anime = "ES - 1080p + 4K", "Anime - original audio"
        named = [{"name": "Spanish"}]
        self.assertEqual(shortfall({"languages": named, "mediaInfo": {"audioLanguages": "eng"}}, spanish),
                         "no Spanish audio")  # named Castilian, holds only English
        self.assertIsNone(shortfall({"languages": named, "mediaInfo": {"audioLanguages": ""}}, spanish))
        self.assertIsNone(shortfall({"languages": [], "mediaInfo": {"audioLanguages": "eng/spa"}}, spanish))
        self.assertEqual(shortfall({"languages": [{"name": "English"}]}, spanish), "no Spanish audio")
        # English tagged plus an untagged track (Rick y Morty 720p): the name says Castilian.
        dual = {"audioLanguages": "eng", "audioStreamCount": 2}
        self.assertIsNone(shortfall({"languages": named, "mediaInfo": dual}, spanish))
        self.assertEqual(shortfall({"languages": [{"name": "English"}], "mediaInfo": dual}, spanish), "no Spanish audio")
        self.assertEqual(shortfall({"languages": named, "mediaInfo": {"audioLanguages": "eng/eng", "audioStreamCount": 2}},
                                   spanish), "no Spanish audio")  # every track tagged, none Spanish
        self.assertIsNone(shortfall({"mediaInfo": {"audioLanguages": "eng", "audioStreamCount": 2}}, anime))
        brazilian = {"customFormats": [{"name": "Brazilian dub"}], "mediaInfo": {"audioLanguages": "jpn/por"}}
        self.assertEqual(shortfall(brazilian, anime), "wrong dub")
        self.assertEqual(shortfall({"mediaInfo": {"audioLanguages": "en/es"}}, anime), "no Japanese audio")
        self.assertIsNone(shortfall({"mediaInfo": {"audioLanguages": "ja/en"}}, anime))
        self.assertIsNone(shortfall({"mediaInfo": {"audioLanguages": "und"}}, anime))

    def test_anime_dub_viewers(self):
        shortfall = recovery["shortfall"]
        anime = "Anime - original audio"
        latino = [{"name": "Latino only"}]
        # A Latino dub next to the Japanese audio is fine for anime; Latino alone is not.
        self.assertIsNone(shortfall({"customFormats": latino, "mediaInfo": {"audioLanguages": "jpn/spa"}}, anime))
        self.assertIsNone(shortfall({"customFormats": latino, "mediaInfo": {"audioLanguages": ""}}, anime))
        self.assertEqual(shortfall({"customFormats": latino + [{"name": "Latino without original audio"}],
                                    "mediaInfo": {"audioLanguages": ""}}, anime), "wrong dub")
        self.assertEqual(shortfall({"customFormats": latino, "mediaInfo": {"audioLanguages": "spa"}}, anime),
                         "wrong dub")
        self.assertEqual(shortfall({"customFormats": latino, "mediaInfo": {"audioLanguages": "jpn/spa"}},
                                   "ES - 1080p + 4K"), "wrong dub")  # never Latino for the Spanish profile
        # Titles tagged dub-es want a Spanish dub too; others don't.
        japanese = {"mediaInfo": {"audioLanguages": "jpn/eng"}}
        self.assertIsNone(shortfall(japanese, anime))
        self.assertEqual(shortfall(japanese, anime, dub=True), "no Spanish dub")
        self.assertIsNone(shortfall({"mediaInfo": {"audioLanguages": "jpn/spa"}}, anime, dub=True))
        self.assertIsNone(shortfall({"languages": [{"name": "Spanish"}],
                                     "mediaInfo": {"audioLanguages": "jpn", "audioStreamCount": 2}}, anime, dub=True))

    def test_dub_tag_marks_library_entries(self):
        def call(path, body=None):
            return {"qualityprofile": [{"id": 8, "name": "Anime - original audio"}],
                    "tag": [{"id": 4, "label": "dub-es"}, {"id": 5, "label": "other"}],
                    "series": [{"id": 1, "title": "Bleach", "monitored": True, "qualityProfileId": 8, "tags": [4],
                                "seasons": [{"seasonNumber": 1, "monitored": True}]},
                               {"id": 2, "title": "Monster", "monitored": True, "qualityProfileId": 8, "tags": [5],
                                "seasons": [{"seasonNumber": 1, "monitored": True}]}],
                    }.get(path) or [{"id": 10, "seasonNumber": 1, "mediaInfo": {"audioLanguages": "jpn"}}]
        files = recovery["library"](call, "sonarr")
        self.assertEqual({f["label"]: f["dub"] for f in files}, {"Bleach season 1": True, "Monster season 1": False})
        items = recovery["short_of_profile"](call, "sonarr", files)
        self.assertEqual([i["label"] for i in items], ["Bleach season 1 (no Spanish dub)"])

    def test_wrong_dubs_are_searched_again_in_every_profile(self):
        issued = []
        series = [{"id": 11, "title": "Anime", "monitored": True, "qualityProfileId": 8,
                   "seasons": [{"seasonNumber": 1, "monitored": True}]}]
        files = [{"seasonNumber": 1, "customFormats": [{"name": "Brazilian dub"}]}]
        movies = [{"id": 1, "title": "Film", "year": 2014, "monitored": True, "qualityProfileId": 7,
                   "movieFile": {"id": 31, "languages": [{"name": "Spanish"}]}}]
        def call(path, body=None):
            if body:
                issued.append(body)
                return {"id": len(issued)}
            if path == "qualityprofile":
                return [{"id": 7, "name": "ES - 1080p + 4K"}, {"id": 8, "name": "Anime - original audio"}]
            if path == "series":
                return series
            if path.startswith("episodefile?"):
                return files
            if path == "movie":
                return movies
            if path == "moviefile?movieFileIds=31":
                return [{"id": 31, "languages": [{"name": "Spanish"}], "customFormats": [{"name": "Latino only"}]}]
            return {"records": []} if path.startswith("queue") else []
        tick = recovery["upgrade_tick"]
        tick(self.state, call, "sonarr", 100, grace=0)
        tick(self.state, call, "radarr", 100, grace=0)
        self.assertEqual(issued, [{"name": "SeasonSearch", "seriesId": 11, "seasonNumber": 1},
                                  {"name": "MoviesSearch", "movieIds": [1]}])
        self.assertEqual(self.state.data["upgrades"]["sonarr:11:1"]["label"], "Anime season 1 (wrong dub)")
        self.assertEqual(self.state.data["upgrades"]["radarr:1"]["label"], "Film (2014) (wrong dub)")

    def test_weekly_digest_lists_only_new_things_that_need_a_person(self):
        day = 86400
        def entry(label, audio, cfs=(), media=True):
            return {"label": label, "profile": "ES - 1080p + 4K", "file": {
                "languages": [{"name": "Spanish"}], "customFormats": [{"name": c} for c in cfs],
                "dateAdded": "1970-01-01T00:00:00Z", "mediaInfo": {"audioLanguages": audio} if media else None}}
        files = [entry("Film (2020)", "spa", ["Castellano"]), entry("Show season 1", "", media=False)]
        self.state.data["upgrades"] = {"sonarr:5:1": {"label": "Seinfeld season 1", "searches": 4,
                                                      "lastSearchAt": 0, "due": 0}}
        self.state.data["latino"] = {"unsaid": [536, 187], "jobs": {
            "a.mkv": {"label": "Das Boot (1981)", "searches": 4, "due": 0},
            "b.mkv": {"label": "Rick season 8", "searches": 1, "due": 0}}}
        sent = []
        tick = recovery["digest_tick"]
        self.assertFalse(tick(self.state, files, 0, sent.append))  # the first one waits a day
        self.assertFalse(tick(self.state, files, day - 1, sent.append))
        self.assertTrue(tick(self.state, files, day, sent.append))
        self.assertEqual(sent[0]["title"], "Library check: 4 to look at")
        for line in ("Seinfeld season 1", "Das Boot (1981)", "Show season 1",
                     "536 files whose Spanish doesn't say which, 187 with no language tag"):
            self.assertIn(f"- {line}", sent[0]["message"])
        self.assertNotIn("Film (2020)", sent[0]["message"])
        self.assertNotIn("Rick season 8", sent[0]["message"])  # still being searched
        self.assertFalse(tick(self.state, files, 8 * day, sent.append))  # nothing new: no message
        self.assertEqual(len(sent), 1)
        def fail(payload):
            raise OSError("ntfy down")
        self.state.data["latino"]["unsaid"] = [530, 187]
        self.assertFalse(tick(self.state, files, 15 * day, fail))
        self.assertTrue(tick(self.state, files, 15 * day + 300, sent.append))  # retried next scan
        self.assertEqual(sent[1]["title"], "Library check: 1 to look at")
        reloaded = recovery["State"](self.path)
        self.assertEqual(reloaded.data["digest"]["unsaid"], [530, 187])

    def test_digest_lists_anime_without_spanish_subtitles_with_the_weekly_change(self):
        day = 86400
        def wanted(es=True):
            return {"seriesType": "anime", "missing_subtitles": [{"code2": "es" if es else "en"}]}
        data = [dict(wanted(), seriesTitle="One Piece")] * 97 + [dict(wanted(), seriesTitle="Bleach")] * 3 \
            + [dict(wanted(es=False), seriesTitle="Naruto"), {"seriesType": "standard", "seriesTitle": "South Park",
                                                             "missing_subtitles": [{"code2": "es"}]}]
        counts = recovery["missing_subtitles"](lambda path: {"data": data})
        self.assertEqual(counts, {"One Piece": 97, "Bleach": 3})
        reads, sent = [], []
        def subtitles():
            reads.append(1)
            return dict(counts)
        tick = recovery["digest_tick"]
        tick(self.state, [], 0, sent.append, subtitles=subtitles)
        self.assertEqual(reads, [])  # read only when the message is due
        self.assertTrue(tick(self.state, [], day, sent.append, subtitles=subtitles))
        self.assertEqual(sent[0]["title"], "Library check")
        self.assertIn("Anime without Spanish subtitles yet", sent[0]["message"])
        self.assertIn("- One Piece: 97 episodes\n- Bleach: 3 episodes", sent[0]["message"])
        counts.update({"One Piece": 77, "Bleach": 4})
        self.assertTrue(tick(self.state, [], 8 * day, sent.append, subtitles=subtitles))
        self.assertIn("- One Piece: 77 episodes (20 fewer than last week)", sent[1]["message"])
        self.assertIn("- Bleach: 4 episodes (1 more than last week)", sent[1]["message"])
        def down():
            raise OSError("bazarr down")
        self.assertFalse(tick(self.state, [], 15 * day, sent.append, subtitles=down))  # nothing else to say
        self.assertEqual(self.state.data["digest"]["subtitles"], {"One Piece": 77, "Bleach": 4})  # kept for next week

    def test_wrong_files_by_length_and_special_names(self):
        """A pack's OVA files that hold 24-minute regular episodes, and a special's file a regular one."""
        series = [{"id": 1, "title": "Mushi-Shi"}, {"id": 2, "title": "Empty"}]
        files = {1: [{"id": 10, "path": "/l/a.mkv", "mediaInfo": {"runTime": "23:39"}},
                     {"id": 11, "path": "/l/b.mkv", "mediaInfo": {"runTime": "23:40"}},
                     {"id": 12, "path": "/l/c.mkv", "mediaInfo": {"runTime": "46:10"}},
                     {"id": 13, "path": "/l/d.mkv", "mediaInfo": {"runTime": "1:08:02"}}], 2: []}
        episodes = [{"seasonNumber": 0, "episodeNumber": 1, "episodeFileId": 10, "runtime": 47},  # too short
                    {"seasonNumber": 1, "episodeNumber": 2, "episodeFileId": 11, "runtime": 25},  # name says S00
                    {"seasonNumber": 1, "episodeNumber": 3, "episodeFileId": 12, "runtime": 23},  # two in one: fine
                    {"seasonNumber": 1, "episodeNumber": 4, "episodeFileId": 12, "runtime": 23},
                    {"seasonNumber": 1, "episodeNumber": 5, "episodeFileId": 13, "runtime": 0},   # no TVDB length
                    {"seasonNumber": 1, "episodeNumber": 6, "runtime": 25}]                       # no file
        def call(path):
            if path == "series":
                return series
            sid = int(path.split("=")[1])
            return files[sid] if path.startswith("episodefile") else (episodes if sid == 1 else [])
        names = {"/l/a.mkv": "/d/x/[RigAV1] Mushi-Shi - S02E01 (BD).mkv", "/l/b.mkv": "/d/x/Mushi-Shi - S00E02.mkv",
                 "/l/c.mkv": "/d/x/Movie - 23-24.mkv", "/l/d.mkv": "/d/x/e.mkv"}
        found = recovery["wrong_files"](call, readlink=names.__getitem__)
        self.assertEqual(found, {"1:10": ("Mushi-Shi", 0, 1), "1:11": ("Mushi-Shi", 1, 2)})
        self.assertEqual(recovery["wrong_file_lines"](found, set()), ["Mushi-Shi S00E01, S01E02"])
        self.assertEqual(recovery["wrong_file_lines"](found, {"1:10"}), ["Mushi-Shi S01E02"])

    def test_a_wrong_tvdb_length_alone_flags_nothing_and_a_pack_numbered_otherwise_is_said(self):
        """TVDB can give a 21-minute episode 60 minutes; and a pack with 22 files for TVDB's
        21 episodes puts every file after the premiere one off."""
        series = [{"id": 1, "title": "B99"}, {"id": 2, "title": "House"}]
        files = {1: [{"id": i, "path": f"/l/b{i}.mkv", "mediaInfo": {"runTime": t}}
                     for i, t in ((1, "21:00"), (2, "20:40"), (3, "21:30"), (4, "45:00"))],
                 2: [{"id": 10 + i, "path": f"/l/h{i}.mkv", "mediaInfo": {"runTime": "44:00"}} for i in range(1, 4)]}
        episodes = {1: [{"seasonNumber": 4, "episodeNumber": n, "episodeFileId": n, "runtime": 60 if n == 1 else 22}
                        for n in range(1, 5)],
                    2: [{"seasonNumber": 6, "episodeNumber": n, "episodeFileId": 10 + n, "runtime": 90 if n == 1 else 44}
                        for n in range(1, 4)]
                       + [{"seasonNumber": 6, "episodeNumber": 4, "runtime": 44}]}
        def call(path):
            if path == "series":
                return series
            sid = int(path.split("=")[1])
            return files[sid] if path.startswith("episodefile") else episodes[sid]
        links = {f"/l/b{i}.mkv": f"/d/B99 S04/B99.S04E0{i}.mkv" for i in range(1, 5)}
        links |= {f"/l/h{i}.mkv": f"/d/House T6/House 6x0{i}.mkv" for i in range(1, 4)}
        listing = {"/d/B99 S04": [f"B99.S04E0{i}.mkv" for i in range(1, 5)],
                   "/d/House T6": [f"House 6x0{i}.mkv" for i in range(1, 6)] + ["Leeme.txt"]}
        found = recovery["wrong_files"](call, readlink=links.__getitem__, listdir=listing.__getitem__)
        # B99 S04E01: 21 min against TVDB's 60, but its season's usual 21: fine. S04E04, 45 against
        # both 22 and 21: flagged. House: 5 in the pack, 4 on TVDB, and S06E01 half its TVDB length.
        self.assertEqual(found, {"1:4": ("B99", 4, 4),
                                 "2:6:House T6": ("House", 6, "the pack has 5 episodes, TVDB 4")})
        self.assertEqual(recovery["wrong_file_lines"](found, set()),
                         ["B99 S04E04", "House S06: the pack has 5 episodes, TVDB 4; its files may be one or more "
                                        "episodes off"])

    def test_run_minutes(self):
        minutes = recovery["run_minutes"]
        self.assertEqual((minutes("23:30"), minutes("1:08:00"), minutes(""), minutes("x")), (23.5, 68, None, None))

    def test_unused_torrents_are_those_no_library_link_points_into(self):
        tree = [("/lib", ["series", "pack-link"], []), ("/lib/series", [], ["e1.mkv", "e2.mkv", "local.mkv"])]
        links = {"/lib/series/e1.mkv": "/mnt/__all__/Used/e1.mkv", "/lib/series/e2.mkv": "/mnt/__all__/Used/e2.mkv",
                 "/lib/pack-link": "/mnt/__all__/Linked folder", "/lib/series/local.mkv": "/media/local.mkv"}
        def readlink(path):
            if path not in links:
                raise OSError("not a link")
            return links[path]
        unused = recovery["unused_torrents"]("/lib", "/mnt", walk=lambda top: tree, readlink=readlink,
                                             listdir=lambda path: ["Used", "Linked folder", "Old pack", "Another"])
        self.assertEqual(unused, ["Another", "Old pack"])

    def test_a_torrent_the_library_plays_under_another_name_is_not_unused(self):
        """Real cases: Decypharr lists one name and still opens the one in the library's link."""
        film, mob = "City.Lights.1931.1080p.BluRay.REMUX", "[ToonsHub] Mob Psycho 100 - S03E0"
        torrents = {film: ["City.Lights.mkv"], "Old film": ["Old.mkv"], "Old single file.mkv": None,
                    **{f"{mob}{n} (Mob Psycho 100 III)": [f"{mob}{n}.mkv"] for n in range(3, 9)}}
        other_names = {f"[Bitsearch.to].{film}": film, "Gone": None,
                       **{f"{mob}{n}": f"{mob}{n} (Mob Psycho 100 III)" for n in range(3, 9)}}
        links = {f"/lib/{i}.mkv": f"/mnt/__all__/{name}/x.mkv" for i, name in enumerate(other_names)}
        def listdir(path):
            name = path.removeprefix("/mnt/__all__/")
            if not name:
                return list(torrents)
            files = torrents.get(other_names.get(name, name))
            if files is None:
                raise FileNotFoundError(path)
            return files
        unused = recovery["unused_torrents"](
            "/lib", "/mnt", walk=lambda top: [("/lib", [], [Path(p).name for p in links])],
            readlink=links.__getitem__, listdir=listdir)
        self.assertEqual(unused, ["Old film", "Old single file.mkv"])
        def failing(path):
            if "Bitsearch" in path:
                raise OSError(5, "Input/output error")
            return listdir(path)
        with self.assertRaises(OSError):  # what it plays can't be told: nothing is named this week
            recovery["unused_torrents"](
                "/lib", "/mnt", walk=lambda top: [("/lib", [], [Path(p).name for p in links])],
                readlink=links.__getitem__, listdir=failing)

    def test_digest_says_wrong_files_and_unused_torrents_once(self):
        day = 86400
        found = {"1:10": ("Mushi-Shi", 0, 1)}
        spare = ["Old pack"]
        sent, tick = [], recovery["digest_tick"]
        kwargs = {"misfiled": lambda: dict(found), "unused": lambda: list(spare)}
        tick(self.state, [], 0, sent.append, **kwargs)
        self.assertTrue(tick(self.state, [], day, sent.append, **kwargs))
        self.assertEqual(sent[0]["title"], "Library check: 2 to look at")
        self.assertIn("may be another episode or a special", sent[0]["message"])
        self.assertIn("- Mushi-Shi S00E01", sent[0]["message"])
        self.assertIn("- Old pack", sent[0]["message"])
        self.assertFalse(tick(self.state, [], 8 * day, sent.append, **kwargs))  # the same again: no message
        found["1:20"] = ("Avatar", 2, 1)
        spare.append("New pack")
        self.assertTrue(tick(self.state, [], 15 * day, sent.append, **kwargs))
        self.assertIn("- Avatar S02E01", sent[1]["message"])
        self.assertNotIn("Mushi-Shi", sent[1]["message"])
        self.assertNotIn("Old pack", sent[1]["message"])
        def down():
            raise OSError("mount down")
        self.assertFalse(tick(self.state, [], 22 * day, sent.append, misfiled=lambda: dict(found), unused=down))
        self.assertEqual(self.state.data["digest"]["unused"], ["New pack", "Old pack"])  # kept for next week

    def test_read_check_names_unreadable_episodes_and_films(self):
        files = [{"label": "Monster season 1", "seriesId": 1, "file": {"path": "/l/Monster - S01E20 - 020 - Journey.mkv"}},
                 {"label": "Monster season 1", "seriesId": 1, "file": {"path": "/l/Monster - S01E21 - 021.mkv"}},
                 {"label": "Vertigo (1958)", "file": {"path": "/l/Vertigo (1958).mkv"}},
                 {"label": "No path", "file": {}}]
        broken = recovery["read_check"](files, readable=lambda path: "S01E21" in path)
        self.assertEqual(broken, ["Monster S01E20", "Vertigo (1958)"])

    def test_file_readable_spots_io_errors_and_zeros(self):
        readable = recovery["file_readable"]
        good, zeros = Path(self.tmp.name) / "good.mkv", Path(self.tmp.name) / "zeros.mkv"
        good.write_bytes(b"x" * 1000)
        zeros.write_bytes(b"\0" * 1000)
        self.assertTrue(readable(str(good)))
        self.assertFalse(readable(str(zeros)))
        self.assertFalse(readable(str(Path(self.tmp.name) / "missing.mkv")))

    def test_weekly_read_check_runs_once_and_reaches_the_digest(self):
        day = 86400
        files = [{"label": "Monster season 1", "seriesId": 1, "file": {"path": f"/l/Monster - S01E{n}.mkv"}}
                 for n in (20, 21)]
        tick = recovery["read_check_tick"]
        self.assertTrue(tick(self.state, files, 0, readable=lambda path: "S01E21" in path))
        for _ in range(100):  # the check runs in its own thread
            if self.state.data["readCheck"].get("broken") is not None:
                break
            time.sleep(0.01)
        self.assertEqual(self.state.data["readCheck"]["broken"], ["Monster S01E20"])
        self.assertFalse(tick(self.state, files, day, readable=lambda path: False))  # weekly
        sent = []
        digest = recovery["digest_tick"]
        digest(self.state, [], 0, sent.append)
        self.assertTrue(digest(self.state, [], day, sent.append))
        self.assertIn("- Monster S01E20", sent[0]["message"])
        self.assertIn("restart Decypharr", sent[0]["message"])
        self.assertFalse(digest(self.state, [], 8 * day, sent.append))  # not again until a new check finds it

    def test_failing_scans_alert_once_after_half_an_hour_and_when_they_work(self):
        health = recovery["scan_health"]
        sent = []
        error = urllib.error.HTTPError("http://sonarr:8989/api/v3/queue?page=1", 500, "x", {}, None)
        health(self.state, "sonarr", 0, sent.append, error)
        health(self.state, "sonarr", 600, sent.append)  # an *arr restarting: back before the alert
        health(self.state, "sonarr", 900, sent.append, error)
        health(self.state, "sonarr", 900 + 1799, sent.append, error)
        self.assertEqual(sent, [])
        def down(payload):
            raise OSError("ntfy down")
        health(self.state, "sonarr", 900 + 1800, down, error)
        health(self.state, "sonarr", 900 + 2100, sent.append, error)  # retried next scan
        health(self.state, "sonarr", 900 + 2400, sent.append, error)
        self.assertEqual([m["title"] for m in sent], ["Sonarr isn't answering"])
        self.assertIn("HTTPError 500 /api/v3/queue", sent[0]["message"])
        self.assertIn("For 35 minutes", sent[0]["message"])  # failing since 900, sent at 3000
        reloaded = recovery["State"](self.path)
        health(reloaded, "sonarr", 5000, sent.append)
        self.assertEqual([m["title"] for m in sent], ["Sonarr isn't answering", "Sonarr answers again"])
        self.assertEqual(sent[1]["sequence_id"], sent[0]["sequence_id"])  # replaces the alert
        self.assertIn("After 1 h 8 min", sent[1]["message"])
        health(reloaded, "sonarr", 5300, sent.append)
        self.assertEqual(len(sent), 2)

    def test_two_grabs_of_the_same_episodes_alert_once(self):
        tick = recovery["duplicate_tick"]
        def record(download, episode, added="2026-10-19T00:00:00Z"):
            return {"downloadId": download, "episodeId": episode, "added": added, "title": f"Pack {download}"}
        queue = [record("A", 1), record("A", 2), record("B", 3),  # two seasons: fine
                 record("S01", 1, added=None)]  # Decypharr's split of a pack: no grab date
        sent = []
        tick(self.state, "sonarr", queue, sent.append)
        self.assertEqual(sent, [])
        queue.append(record("C", 2))
        tick(self.state, "sonarr", queue, sent.append)
        tick(self.state, "sonarr", queue, sent.append)
        self.assertEqual(len(sent), 1)
        self.assertIn("- Pack A\n- Pack C", sent[0]["message"])
        queue.pop()  # removed; a new duplicate alerts again
        tick(self.state, "sonarr", queue, sent.append)
        queue.append(record("C", 2))
        tick(self.state, "sonarr", queue, sent.append)
        self.assertEqual(len(sent), 2)
        movies = [{"downloadId": "M1", "movieId": 7, "added": "x", "title": "Film 1080p"},
                  {"downloadId": "M2", "movieId": 7, "added": "x", "title": "Film 2160p"}]
        tick(self.state, "radarr", movies, sent.append)
        self.assertEqual(sent[2]["title"], "Radarr is downloading the same thing twice")

    def test_an_upgrade_grab_is_not_a_duplicate_and_one_show_is_one_message(self):
        tick = recovery["duplicate_tick"]
        def record(download, episode, added, score, series=5, resolution=1080):
            return {"downloadId": download, "episodeId": episode, "seriesId": series, "added": added,
                    "customFormatScore": score, "title": f"Release {download}",
                    "quality": {"quality": {"resolution": resolution}}}
        # Singles first, then a better-scoring season pack: Sonarr upgrading (Cyberpunk Edgerunners).
        queue = [record(f"E{n}", n, "2026-10-20T07:51:00Z", 0) for n in (1, 2, 3)]
        queue += [record("PACK", n, "2026-10-20T08:06:00Z", 100) for n in (1, 2, 3)]
        # Then a 4K pack scoring lower: a resolution upgrade, still Sonarr doing its job.
        queue += [record("4K", n, "2026-10-20T09:24:00Z", 10, resolution=2160) for n in (1, 2, 3)]
        sent = []
        tick(self.state, "sonarr", queue, sent.append)
        self.assertEqual(sent, [])
        # A later pack that scores no better is the old loop: one message for the show.
        queue += [record("AGAIN", n, "2026-10-20T10:00:00Z", 100) for n in (1, 2, 3)]
        tick(self.state, "sonarr", queue, sent.append)
        tick(self.state, "sonarr", queue, sent.append)
        self.assertEqual(len(sent), 1)
        self.assertIn("- Release AGAIN", sent[0]["message"])
        self.assertIn("- Release PACK", sent[0]["message"])
        # Another grab for the same show while it's still duplicated: no second message.
        queue += [record("THIRD", n, "2026-10-20T11:00:00Z", 100) for n in (1, 2, 3)]
        tick(self.state, "sonarr", queue, sent.append)
        self.assertEqual(len(sent), 1)

    def test_shows_duplicated_in_one_scan_are_one_message(self):
        def record(download, series, added):
            return {"downloadId": download, "episodeId": series * 10, "seriesId": series, "added": added,
                    "title": f"Release {download}"}
        queue = [record("A1", 1, "2026-10-20T07:00:00Z"), record("A2", 1, "2026-10-20T08:00:00Z"),
                 record("B1", 2, "2026-10-20T07:00:00Z"), record("B2", 2, "2026-10-20T08:00:00Z")]
        sent = []
        recovery["duplicate_tick"](self.state, "sonarr", queue, sent.append)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["message"].count("\n- "), 4)

    def test_new_media_lists_new_titles_and_upgrades_apart(self):
        def imported(series, title, season, episode):
            return {"episodeId": series * 100 + episode, "series": {"title": title},
                    "episode": {"seasonNumber": season, "episodeNumber": episode}}
        imports = [imported(1, "The Bear", 4, n) for n in range(1, 11)]
        imports += [imported(2, "Monster", 1, 20), imported(3, "Lost", 1, 1), imported(3, "Lost", 2, 1)]
        imports += [imported(4, "Breaking Bad", 5, n) for n in (11, 12)]
        deletions = [{"episodeId": 411, "data": {"reason": "Upgrade"}}, {"episodeId": 412, "data": {"reason": "Upgrade"}},
                     {"episodeId": 120, "data": {"reason": "Manual"}}]
        new, better = recovery["new_media"]("sonarr", imports, deletions)
        self.assertEqual(new, ["Lost S01–S02 (2 episodes)", "Monster S01E20", "The Bear S04 (10 episodes)"])
        self.assertEqual(better, ["Breaking Bad"])
        films = [{"movieId": 7, "movie": {"title": "The Prestige", "year": 2006}}, {"movieId": 8, "movie": {"title": "Dune"}}]
        self.assertEqual(recovery["new_media"]("radarr", films, [{"movieId": 8, "data": {"reason": "Upgrade"}}]),
                         (["The Prestige (2006)"], ["Dune"]))

    def test_new_media_is_one_message_a_day_at_the_hour(self):
        tick = recovery["new_media_tick"]
        start = datetime(2026, 10, 21, 10, 0, tzinfo=timezone.utc).timestamp()
        asked = []
        def call(path):
            asked.append(path)
            if "eventType=3" in path:
                return [{"episodeId": 1, "series": {"title": "Monster"}, "episode": {"seasonNumber": 1, "episodeNumber": 20}}]
            return []
        sent = []
        madrid = patch.dict(os.environ, {"TZ": "Europe/Madrid", "LIBRARY_MESSAGE_HOUR": ""})  # two hours ahead of UTC that day
        madrid.start()
        self.addCleanup(madrid.stop)
        self.assertFalse(tick(self.state, {"sonarr": call}, start, sent.append))  # marks where to start
        self.assertFalse(tick(self.state, {"sonarr": call}, start + 8 * 3600 - 60, sent.append))  # 19:59 there
        self.assertTrue(tick(self.state, {"sonarr": call}, start + 8 * 3600, sent.append))  # 20:00 there
        self.assertEqual(sent, [{"title": "New in the library: 1", "message": "- Monster S01E20",
                                 "priority": 2, "tags": ["tv"]}])
        self.assertIn("history/since?date=2026-10-21T10:00:00Z&eventType=3", asked[0])
        self.assertFalse(tick(self.state, {"sonarr": call}, start + 20 * 3600, sent.append))  # next day 06:00
        self.assertTrue(tick(self.state, {"sonarr": call}, start + 33 * 3600, sent.append))
        self.assertEqual(len(sent), 2)

    def test_the_daily_message_is_at_eight_in_the_evening_where_the_server_is(self):
        due = recovery["daily_due"]
        utc = lambda *date: datetime(*date, tzinfo=timezone.utc).timestamp()
        noon = utc(2026, 11, 26, 12)
        for zone, hour, when in (("Europe/Madrid", "", utc(2026, 11, 26, 19)), ("Asia/Tokyo", "", utc(2026, 11, 27, 11)),
                                 ("America/Los_Angeles", "", utc(2026, 11, 27, 4)), ("", "", utc(2026, 11, 26, 20)),
                                 ("No/Such_Zone", "", utc(2026, 11, 26, 20)), ("Europe/Madrid", "21", utc(2026, 11, 26, 20)),
                                 ("Europe/Madrid", "9", utc(2026, 11, 27, 8)), ("Europe/Madrid", "soon", utc(2026, 11, 26, 19))):
            with self.subTest(zone=zone, hour=hour), patch.dict(os.environ, {"TZ": zone, "LIBRARY_MESSAGE_HOUR": hour}):
                self.assertEqual(due(noon), when)
        with patch.dict(os.environ, {"TZ": "Europe/Madrid", "LIBRARY_MESSAGE_HOUR": ""}):
            # Summer: still 20:00 there, an hour earlier in UTC. And the day the clocks change.
            self.assertEqual(due(utc(2027, 7, 1, 12)), utc(2027, 7, 1, 18))
            self.assertEqual(due(utc(2027, 3, 27, 19)), utc(2027, 3, 28, 18))

    def test_brazilian_dual_files_count_as_wrong_dubs(self):
        dual, shortfall = recovery["brazilian_dual"], recovery["shortfall"]
        self.assertTrue(dual({"mediaInfo": {"audioLanguages": "eng/por"}}))
        self.assertTrue(dual({"mediaInfo": {"audioLanguages": "jpn/por"}}))
        self.assertFalse(dual({"mediaInfo": {"audioLanguages": "eng/por/spa"}}))
        self.assertFalse(dual({"mediaInfo": {"audioLanguages": "eng/fre/ger/ita/por"}}))  # European multi-audio
        self.assertFalse(dual({"mediaInfo": {"audioLanguages": ""}}))
        self.assertEqual(shortfall({"languages": [{"name": "Spanish"}], "mediaInfo": {"audioLanguages": "jpn/por"}},
                                   "Anime - original audio"), "wrong dub")
        self.assertFalse(dual({"mediaInfo": {"audioLanguages": "eng/por"}}, "Portuguese"))  # City of God

    def test_the_release_behind_a_brazilian_dual_file_is_blocklisted_once(self):
        calls = []
        history = {"records": [
            {"id": 3, "eventType": "downloadFolderImported", "downloadId": "D", "data": {"fileId": "50"}},
            {"id": 2, "eventType": "grabbed", "downloadId": "D", "sourceTitle": "Show.S08E01.1080p.WEBRip.DUAL"},
            {"id": 1, "eventType": "grabbed", "downloadId": "OLD", "sourceTitle": "older"}]}
        def call(path, body=None, method=None):
            calls.append((path, body))
            if path == "episode?episodeFileId=50":
                return [{"id": 9}]
            if path.startswith("history?episodeId=9"):
                return history
            return {"id": 1}
        files = [{"label": "Show season 8", "file": {"id": 50, "mediaInfo": {"audioLanguages": "eng/por"}}},
                 {"label": "Show season 8", "file": {"id": 51, "mediaInfo": {"audioLanguages": "eng"}}}]
        tick = recovery["dub_tick"]
        self.assertEqual(tick(self.state, call, "sonarr", files), 1)
        self.assertIn(("history/failed/2", {}), calls)
        calls.clear()
        self.assertEqual(recovery["dub_tick"](recovery["State"](self.path), call, "sonarr", files), 0)
        self.assertEqual(calls, [])
        history["records"][:0] = [{"id": 5, "eventType": "downloadFolderImported", "downloadId": "D", "data": {"fileId": "52"}},
                                  {"id": 4, "eventType": "downloadFailed", "downloadId": "D"}]
        pack = [{"label": "Show season 8", "file": {"id": 52, "mediaInfo": {"audioLanguages": "eng/por"}}}]
        def same_pack(path, body=None, method=None):  # another episode of the pack marked failed above
            calls.append((path, body))
            if path == "episode?episodeFileId=52":
                return [{"id": 9}]
            return history if path.startswith("history?episodeId=9") else {"id": 1}
        self.assertEqual(tick(self.state, same_pack, "sonarr", pack), 1)
        self.assertNotIn(("history/failed/2", {}), calls)
        movie_calls = []
        def radarr(path, body=None, method=None):
            movie_calls.append((path, body))
            return [{"id": 8, "eventType": "downloadFolderImported", "downloadId": "M", "data": {"fileId": 70}},
                    {"id": 7, "eventType": "grabbed", "downloadId": "M"}] if path.startswith("history/movie") else {}
        tick(self.state, radarr, "radarr", [{"id": 4, "label": "Film (2014)",
                                              "file": {"id": 70, "mediaInfo": {"audioLanguages": "eng/por"}}}])
        self.assertEqual(movie_calls, [("history/movie?movieId=4", None), ("history/failed/7", {})])

    def test_a_film_upgraded_while_its_files_are_read_is_read_again(self):
        listings = [[{"id": 1, "title": "Film", "year": 2014, "monitored": True, "qualityProfileId": 7,
                      "movieFile": {"id": 31}}],
                    [{"id": 1, "title": "Film", "year": 2014, "monitored": True, "qualityProfileId": 7,
                      "movieFile": {"id": 32}}]]  # upgraded in between: file 31 is gone
        asked = []
        def call(path, body=None):
            if path == "qualityprofile":
                return [{"id": 7, "name": "ES - 1080p + 4K"}]
            if path == "movie":
                return listings.pop(0) if len(listings) > 1 else listings[0]
            if path == "tag":
                return []
            asked.append(path)
            if path == "moviefile?movieFileIds=31":
                raise urllib.error.HTTPError("http://radarr:7878/api/v3/moviefile", 500, "x", {}, None)
            return [{"id": 32, "customFormats": [{"name": "Castellano"}]}]
        files = recovery["library"](call, "radarr")
        self.assertEqual(asked, ["moviefile?movieFileIds=31", "moviefile?movieFileIds=32"])
        self.assertEqual(files[0]["file"]["customFormats"], [{"name": "Castellano"}])
        def broken(path, body=None):
            if path == "qualityprofile":
                return [{"id": 7, "name": "ES - 1080p + 4K"}]
            if path == "movie":
                return listings[0]
            if path == "tag":
                return []
            raise urllib.error.HTTPError("http://radarr:7878/api/v3/moviefile", 500, "x", {}, None)
        with self.assertRaises(urllib.error.HTTPError):
            recovery["library"](broken, "radarr")  # still failing: the scan fails as before

    def test_titles_still_without_spanish_are_reported_once(self):
        movies = [{"id": 1, "title": "Film", "year": 2020, "monitored": True, "qualityProfileId": 7,
                   "movieFile": {"languages": [{"name": "English"}]}}]
        def call(path, body=None):
            if body:
                return {"id": 1}
            if path == "qualityprofile":
                return [{"id": 7, "name": "ES - 1080p + 4K"}]
            return movies if path == "movie" else ({"records": []} if path.startswith("queue") else [])
        sent = []
        def notify(payload):
            sent.append(payload)
            return True
        tick = recovery["upgrade_tick"]
        with patch.dict("os.environ", RECOVERY_ALERT_WEBHOOK_URL="http://hook"):
            for now in (0, 10, 20):
                tick(self.state, call, "radarr", now, grace=0, interval=10, report_after=2, notify=notify)
        self.assertEqual([p["items"] for p in sent], [["Film (2020)"]])

    def test_without_a_webhook_the_missing_alert_goes_to_the_phone(self):
        sent = []
        payload = {"event": "recovery.exhausted", "app": "sonarr", "message": "x",
                   "items": [{"key": "sonarr:1", "label": "Show S01E01", "attempts": 5},
                             {"key": "sonarr:2", "label": "Show S01E02", "attempts": 5}]}
        with patch.dict(recovery["os"].environ, RECOVERY_ALERT_WEBHOOK_URL=""):
            self.assertTrue(recovery["deliver_alert"](payload, notify=sent.append))
            self.assertFalse(recovery["deliver_alert"]({"event": "spanish.unavailable", "items": ["Film"]},
                                                       notify=sent.append))
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["title"], "2 episodes still missing after every search")
        self.assertEqual((sent[0]["group"], sent[0]["priority"], sent[0]["link"]),
                         ("todo", 4, ["sonarr", "/wanted/missing"]))
        self.assertIn("- Show S01E02", sent[0]["message"])

    def test_alert_waits_for_search_and_queue_then_survives_restart(self):
        episodes = [{"id": 1, "seriesId": 10, "monitored": True, "hasFile": False,
                     "airDateUtc": "2020-01-01T00:00:00Z", "seasonNumber": 23,
                     "episodeNumber": 25, "absoluteEpisodeNumber": 1180,
                     "series": {"title": "One Piece", "monitored": True}}]
        commands = []
        queue = []
        alerts = []
        def call(path, body=None):
            if body:
                return {"id": 3}
            if path.startswith("wanted/"):
                return {"records": episodes, "totalRecords": len(episodes)}
            if path.startswith("queue"):
                return {"records": queue}
            return commands
        def notify(payload):
            alerts.append(payload)
            return True
        tick = recovery['retry_tick']
        tick(self.state, call, 'sonarr', 2000000000, max_attempts=1, grace=0, notify=notify)
        self.assertEqual(alerts, [])  # Never notify as the final search is issued.
        tick(self.state, call, 'sonarr', 2000000100, max_attempts=1, notify=notify)
        self.assertEqual(alerts, [])  # Allow time for an import after search completion.
        commands.append({'status': 'started', 'body': {'episodeIds': [1]}})
        tick(self.state, call, 'sonarr', 2000000900, max_attempts=1, notify=notify)
        self.assertEqual(alerts, [])
        commands.clear()
        queue.append({'episodeId': 1})
        tick(self.state, call, 'sonarr', 2000001800, max_attempts=1, notify=notify)
        self.assertEqual(alerts, [])
        queue.clear()
        tick(self.state, call, 'sonarr', 2000002700, max_attempts=1, notify=notify)
        self.assertEqual(len(alerts), 1)
        self.assertIn('One Piece S23E25 (absolute 1180)', alerts[0]['message'])
        state = recovery['State'](self.path)
        tick(state, call, 'sonarr', 2000003600, max_attempts=1, notify=notify)
        self.assertEqual(len(alerts), 1)
        episodes[0]['hasFile'] = True
        tick(state, call, 'sonarr', 2000004500, max_attempts=1, notify=notify)
        self.assertEqual(state.data['jobs'], {})

    def test_failed_or_disabled_delivery_stays_pending_and_import_cancels_it(self):
        movies = [{'id': 1, 'title': 'Film', 'year': 2026, 'monitored': True,
                   'hasFile': False, 'isAvailable': True}]
        def call(path, body=None):
            if body:
                return {'id': 1}
            return movies if path == 'movie' else ([] if path == 'command' else {'records': []})
        tick = recovery['retry_tick']
        tick(self.state, call, 'radarr', 100, grace=0, max_attempts=1)
        tick(self.state, call, 'radarr', 1000, max_attempts=1, notify=lambda payload: False)
        self.assertNotIn('alertedAt', self.state.data['jobs']['radarr:1'])
        def fail(payload):
            raise OSError('Receiver offline')
        tick(self.state, call, 'radarr', 1900, max_attempts=1, notify=fail)
        state = recovery['State'](self.path)
        self.assertNotIn('alertedAt', state.data['jobs']['radarr:1'])
        movies[0]['hasFile'] = True
        tick(state, call, 'radarr', 2800, max_attempts=1,
             notify=lambda payload: self.fail('Already imported content must not alert'))
        self.assertEqual(state.data['jobs'], {})

    def test_exhausted_content_is_searched_again_weekly_and_alerts_once(self):
        movies = [{'id': 1, 'title': 'Film', 'year': 2026, 'monitored': True,
                   'hasFile': False, 'isAvailable': True}]
        issued, alerts = [], []
        def call(path, body=None):
            if body:
                issued.append(body)
                return {'id': len(issued)}
            return movies if path == 'movie' else ([] if path == 'command' else {'records': []})
        def notify(payload):
            alerts.append(payload)
            return True
        tick = recovery['retry_tick']
        week = 7 * 86400
        tick(self.state, call, 'radarr', 100, grace=0, max_attempts=1, notify=notify)
        tick(self.state, call, 'radarr', 200, grace=0, max_attempts=1, notify=notify)
        self.assertEqual((len(issued), len(alerts)), (1, 1))
        state = recovery['State'](self.path)
        tick(state, call, 'radarr', 100 + week - 1, grace=0, max_attempts=1, notify=notify)
        self.assertEqual(len(issued), 1, 'not searched again before a week')
        tick(state, call, 'radarr', 100 + week, grace=0, max_attempts=1, notify=notify)
        self.assertEqual(issued, [{'name': 'MoviesSearch', 'movieIds': [1]}] * 2)
        tick(state, call, 'radarr', 100 + week + 1000, grace=0, max_attempts=1, notify=notify)
        tick(state, call, 'radarr', 100 + 2 * week - 1, grace=0, max_attempts=1, notify=notify)
        self.assertEqual((len(issued), len(alerts)), (2, 1), 'weekly at most, alerted once')
        movies[0]['hasFile'] = True
        tick(state, call, 'radarr', 100 + 2 * week, grace=0, max_attempts=1, notify=notify)
        self.assertEqual((len(issued), len(alerts), state.data['jobs']), (2, 1, {}))

    def test_unreadable_movie_download_is_imported_once_with_the_grab_details(self):
        stuck = {"status": "completed", "trackedDownloadState": "importPending", "movieId": 2,
                 "downloadId": "ABC", "statusMessages": [{"title": "x.mkv", "messages": ["Unable to parse file"]}]}
        by_id = dict(stuck, downloadId="BYID", trackedDownloadState="importBlocked", statusMessages=[{"messages": [
            "Found matching movie via grab history, but release was matched to movie by ID. Manual Import required."]}])
        queue = [stuck, dict(stuck, downloadId="OTHER", statusMessages=[{"messages": ["Not an upgrade"]}]),
                 dict(stuck, downloadId="MULTI"), by_id]
        grab = {"eventType": "grabbed", "downloadId": "ABC", "quality": {"quality": {"name": "Bluray-2160p"}},
                "languages": [{"id": 3, "name": "Spanish"}]}
        videos = {"ABC": [{"path": "/d/x.mkv", "size": 30 * 1024 ** 3}, {"path": "/d/sample.mkv", "size": 10 * 1024 ** 2},
                          {"path": "/d/x.nfo", "size": 1024 ** 3}],
                  "BYID": [{"path": "/d/y.mkv", "size": 20 * 1024 ** 3}],
                  "MULTI": [{"path": "/d/a.mkv", "size": 1024 ** 3}, {"path": "/d/b.mkv", "size": 1024 ** 3}]}
        sent = []
        def call(path, body=None):
            if body:
                sent.append(body)
                return {"id": 1}
            if path.startswith("queue"):
                return {"records": queue}
            if path.startswith("history/movie"):
                return [dict(grab, downloadId=d) for d in ("ABC", "MULTI", "BYID")]
            return videos[path.split("downloadId=")[1].split("&")[0]]
        tick = recovery["import_tick"]
        self.assertEqual(tick(self.state, call, 100), 2)
        self.assertEqual(sent[0], {"name": "ManualImport", "importMode": "move", "files": [{
            "path": "/d/x.mkv", "movieId": 2, "downloadId": "ABC", "quality": grab["quality"],
            "languages": grab["languages"], "releaseGroup": None, "indexerFlags": 0}]})
        self.assertEqual([b["files"][0]["path"] for b in sent], ["/d/x.mkv", "/d/y.mkv"])
        tick(self.state, call, 200)
        self.assertEqual(tick(recovery["State"](self.path), call, 300), 0)  # Two tries, then a person.
        self.assertEqual(len(sent), 4)
        queue.clear()
        tick(self.state, call, 400)
        self.assertEqual(self.state.data["imports"], {})

    def test_pack_grabbed_under_one_episode_name_imports_its_missing_episodes(self):
        refused = "Episode 7x02 was not found in the grabbed release: Show.S07E01.1080p.mkv"
        queue = [{"id": i, "downloadId": "PACK", "title": "Show.S07.1080p", "status": "completed",
                  "trackedDownloadState": "importBlocked", "statusMessages": [{"title": "x", "messages": [refused]}]}
                 for i in (1, 2)] + [
                 {"id": 3, "downloadId": "OTHER", "status": "completed", "trackedDownloadState": "importPending",
                  "statusMessages": [{"messages": ["Not a Custom Format upgrade"]}]}]
        def item(name, episodes, size=1024 ** 3):
            return {"path": f"/d/Show.S07/{name}", "size": size, "series": {"id": 35},
                    "quality": {"quality": {"name": "Bluray-1080p"}}, "languages": [{"id": 1, "name": "English"}],
                    "releaseGroup": "EPSiLON", "episodes": [{"id": 700 + e, "seasonNumber": 7, "episodeNumber": e,
                                                             "hasFile": has} for e, has in episodes]}
        proposals = [item("Show.S07E01.mkv", [(1, False)]),
                     item("Show.S07E02E03.mkv", [(2, False), (3, False)]),
                     item("Show.S07E04.mkv", [(4, True)]),          # already in the library
                     item("Show.S07E05.mkv", [(6, False)]),         # name says another episode
                     item("Show.S07E07.sample.mkv", [(7, False)], size=20 * 1024 ** 2),
                     item("Show.S07E08.nfo", [(8, False)])]
        sent, asked = [], []
        def call(path, body=None):
            if body:
                sent.append(body)
                return {"id": 1}
            if path.startswith("queue"):
                return {"records": queue}
            asked.append(path)
            return proposals
        tick = recovery["pack_import_tick"]
        self.assertEqual(tick(self.state, call, 100), 2)
        self.assertEqual(asked, ["manualimport?downloadId=PACK&filterExistingFiles=false"])
        self.assertEqual(sent[0]["importMode"], "auto")
        self.assertEqual([(f["path"].rsplit("/", 1)[1], f["episodeIds"], f["downloadId"]) for f in sent[0]["files"]],
                         [("Show.S07E01.mkv", [701], "PACK"), ("Show.S07E02E03.mkv", [702, 703], "PACK")])
        self.assertEqual(tick(recovery["State"](self.path), call, 200), 0)  # One try per download.
        self.assertEqual(len(sent), 1)
        queue.clear()
        tick(self.state, call, 300)
        self.assertEqual(self.state.data["packImports"], {})

    def test_a_pack_whose_files_time_out_is_tried_once_and_the_scan_goes_on(self):
        refused = "Episode 1x02 was not found in the grabbed release: Boruto - 001"
        queue = [{"id": i, "downloadId": d, "title": d, "status": "completed", "trackedDownloadState": "importPending",
                  "statusMessages": [{"messages": [refused]}]} for i, d in ((1, "SLOW"), (2, "FAST"))]
        asked = []
        def call(path, body=None):
            if path.startswith("queue"):
                return {"records": queue}
            asked.append(path)
            if "SLOW" in path:
                raise TimeoutError("timed out")
            return []
        tick = recovery["pack_import_tick"]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tick(self.state, call, 100), 0)
            self.assertEqual(tick(self.state, call, 200), 0)
        self.assertEqual(sorted(asked), ["manualimport?downloadId=FAST&filterExistingFiles=false",
                                         "manualimport?downloadId=SLOW&filterExistingFiles=false"])
        self.assertEqual(set(self.state.data["packImports"]), {"SLOW", "FAST"})

    def test_a_movie_whose_files_time_out_counts_as_an_attempt(self):
        record = {"id": 5, "status": "completed", "trackedDownloadState": "importPending", "movieId": 9,
                  "downloadId": "M9", "statusMessages": [{"messages": ["Unable to parse file"]}]}
        history = [{"eventType": "grabbed", "downloadId": "M9", "quality": {}, "languages": []}]
        def call(path, body=None, method=None):
            if path.startswith("queue"):
                return {"records": [record]}
            if path.startswith("history/movie"):
                return history
            raise TimeoutError("timed out")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(recovery["import_tick"](self.state, call, 100), 0)
        self.assertEqual(self.state.data["imports"], {"M9": 1})

    def test_episode_names_are_read_from_the_file_name(self):
        named = recovery["named_episodes"]
        self.assertEqual(named("/d/S01.Pack/Its.Always.Sunny.S05E12.The.Gang.mkv"), {(5, 12)})
        self.assertEqual(named("/d/Show - S01E09-E10 - Two Parter.mkv"), {(1, 9), (1, 10)})
        self.assertEqual(named("/d/Show S26E03 2160p.mkv"), {(26, 3)})
        self.assertEqual(named("/d/Season 01/Show - 042.mkv"), set())

    def test_download_marked_failed_is_never_imported(self):
        record = {"status": "completed", "trackedDownloadState": "importPending", "movieId": 27,
                  "downloadId": "C890", "statusMessages": [{"messages": [
                      "Found matching movie via grab history, but release was matched to movie by ID. Manual Import required."]}]}
        history = [{"eventType": "downloadFailed", "downloadId": "C890"},
                   {"eventType": "grabbed", "downloadId": "C890", "quality": {}, "languages": []}]
        sent = []
        def call(path, body=None):
            if body:
                sent.append(body)
            if path.startswith("queue"):
                return {"records": [record]}
            if path.startswith("history/movie"):
                return history
            return [{"path": "/d/t2.mkv", "size": 20 * 1024 ** 3}]
        self.assertEqual(recovery["import_tick"](self.state, call, 100), 0)
        self.assertEqual(sent, [])

    def test_download_imported_before_and_grabbed_again_is_blocklisted_not_reimported(self):
        record = {"id": 41, "status": "completed", "trackedDownloadState": "importPending", "movieId": 7,
                  "downloadId": "CE71", "statusMessages": [{"messages": ["Unable to parse file"]}]}
        history = [{"eventType": "grabbed", "downloadId": "CE71", "quality": {}, "languages": []},
                   {"eventType": "downloadFolderImported", "downloadId": "CE71"},
                   {"eventType": "grabbed", "downloadId": "CE71", "quality": {}, "languages": []}]
        sent = []
        def call(path, body=None, method=None):
            sent.append((method, path, body))
            if path.startswith("queue?"):
                return {"records": [record]}
            if path.startswith("history/movie"):
                return history
            return [{"path": "/d/club.mkv", "size": 20 * 1024 ** 3}]
        self.assertEqual(recovery["import_tick"](self.state, call, 100), 0)
        self.assertEqual([s for s in sent if s[0] or s[2]],
                         [("DELETE", "queue/41?removeFromClient=false&blocklist=true&skipRedownload=true", None)])

    def test_scan_errors_name_the_failed_request_without_its_query(self):
        error = urllib.error.HTTPError("http://sonarr:8989/api/v3/queue/12?blocklist=true&token=x",
                                       404, "Not Found", {}, None)
        self.assertEqual(recovery["scan_error"](error), "HTTPError 404 /api/v3/queue/12")
        self.assertEqual(recovery["scan_error"](TimeoutError("http://user:pass@host")), "TimeoutError")

    def test_webhook_posts_payload_and_requires_success(self):
        delivered = []
        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                delivered.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                self.send_response(200 if len(delivered) == 1 else 503)
                self.end_headers()
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Receiver)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.dict(recovery['os'].environ,
                            RECOVERY_ALERT_WEBHOOK_URL=f'http://127.0.0.1:{server.server_port}'):
                payload = {'event': 'recovery.exhausted', 'message': 'Episode missing'}
                self.assertTrue(recovery['deliver_alert'](payload))
                with self.assertRaises(urllib.error.HTTPError):
                    recovery['deliver_alert'](payload)
                self.assertEqual(delivered, [payload, payload])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_proxy_preserves_auth_and_never_resubmits_blocked_hash(self):
        seen = []
        class Upstream(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                seen.append((self.headers.get("Authorization"), body))
                data = b"realdebrid API error: Status: 451" if b"a" * 40 in body else b"Ok."
                self.send_response(400 if data != b"Ok." else 200)
                self.end_headers()
                self.wfile.write(data)
            def log_message(self, *args):
                pass
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        proxy = ThreadingHTTPServer(("127.0.0.1", 0), recovery["handler"](
            self.state, f"http://127.0.0.1:{upstream.server_port}"))
        servers = [upstream, proxy]
        threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in servers]
        for thread in threads:
            thread.start()
        try:
            for hashchar, expected in [("a", 400), ("a", 400), ("b", 200)]:
                data = urllib.parse.urlencode({"urls": "magnet:?xt=urn:btih:" + hashchar * 40}).encode()
                req = urllib.request.Request(f"http://127.0.0.1:{proxy.server_port}/api/v2/torrents/add",
                    data=data, headers={"Authorization": "Basic test-credential"})
                try:
                    with urllib.request.urlopen(req) as response:
                        status = response.status
                except urllib.error.HTTPError as error:
                    status = error.code
                    error.read()
                    error.close()
                self.assertEqual(status, expected)
            self.assertEqual(len(seen), 2)
            self.assertTrue(all(auth == "Basic test-credential" for auth, _ in seen))
            self.assertTrue(recovery["State"](self.path).denied("a" * 40))
        finally:
            for server in servers:
                server.shutdown()
                server.server_close()
            for thread in threads:
                thread.join()

    def test_a_content_length_that_is_no_count_is_refused_without_waiting_for_the_client(self):
        proxy = ThreadingHTTPServer(("127.0.0.1", 0), recovery["handler"](self.state, "http://127.0.0.1:9"))
        thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        thread.start()
        try:
            for path in ("/api/v2/torrents/add", "/agent/queue", "/seerr"):
                for length in ("-1", "ten"):
                    with self.subTest(path=path, length=length), socket.create_connection(("127.0.0.1", proxy.server_port), 5) as client:
                        client.sendall(f"POST {path} HTTP/1.1\r\nHost: x\r\nContent-Length: {length}\r\n\r\n".encode())
                        self.assertEqual(client.recv(64).split(b"\r\n")[0], b"HTTP/1.0 400 Bad Request")  # the client never hangs up
        finally:
            proxy.shutdown()
            proxy.server_close()
            thread.join()

    def test_a_torrent_link_is_fetched_only_from_the_hosts_it_trusts(self):
        info = b"d6:lengthi100e4:name8:file.mkve"
        fetched, forwarded = [], []
        class Outside(BaseHTTPRequestHandler):
            def do_GET(self):
                fetched.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"d4:info" + info + b"e")
            def do_POST(self):
                forwarded.append(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"Ok.")
            def log_message(self, *args):
                pass
        outside = ThreadingHTTPServer(("127.0.0.1", 0), Outside)
        proxy = ThreadingHTTPServer(("127.0.0.1", 0), recovery["handler"](
            self.state, f"http://127.0.0.1:{outside.server_port}"))
        servers = [outside, proxy]
        threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in servers]
        for thread in threads:
            thread.start()

        def add(url):
            req = urllib.request.Request(f"http://127.0.0.1:{proxy.server_port}/api/v2/torrents/add",
                                         data=urllib.parse.urlencode({"urls": url}).encode())
            try:
                with urllib.request.urlopen(req) as response:
                    return response.status, response.read().decode()
            except urllib.error.HTTPError as error:
                with error:
                    return error.code, error.read().decode()
        link = f"http://127.0.0.1:{outside.server_port}/file.torrent?apikey=secret"
        try:
            with contextlib.redirect_stdout(io.StringIO()) as log:
                for url in (link, link.replace("//", "//prowlarr@")):
                    status, text = add(url)
                    self.assertEqual(status, 400)
                    self.assertIn("doesn't fetch from 127.0.0.1", text)
            self.assertEqual((fetched, forwarded), ([], []))
            self.assertIn("refused a torrent link on host 127.0.0.1", log.getvalue())
            self.assertNotIn("secret", log.getvalue())
            with patch.dict(recovery["os"].environ, TORRENT_URL_HOSTS="indexer.test, 127.0.0.1"):
                self.assertEqual(add(link), (200, "Ok."))
            self.assertEqual((fetched, len(forwarded)), (["/file.torrent?apikey=secret"], 1))
        finally:
            for server in servers:
                server.shutdown()
                server.server_close()
            for thread in threads:
                thread.join()

    def test_prowlarr_and_the_adapter_are_the_hosts_fetched_by_default(self):
        resolve, asked = recovery["resolve_torrent_url"], []
        with patch.object(urllib.request, "urlopen", side_effect=lambda url, **kw: asked.append(url) or io.BytesIO(
                b"d4:infod6:lengthi100e4:name8:file.mkvee")):
            for url in ("http://prowlarr:9696/1/download?apikey=k", "http://torznab-torrentio:8080/x"):
                self.assertEqual(len(resolve(url)), 1)
            for url in ("http://example.com/x.torrent", "http://prowlarr.example.com/x", "http://169.254.169.254/",
                        "http://example.com\\@prowlarr/x"):
                with self.subTest(url), self.assertRaises(recovery["RefusedURL"]):
                    resolve(url)
        self.assertEqual(asked, ["http://prowlarr:9696/1/download?apikey=k", "http://torznab-torrentio:8080/x"])


class MemoryReportTests(unittest.TestCase):
    def test_resident_memory_is_read_from_proc(self):
        with tempfile.NamedTemporaryFile("w", suffix="status") as status:
            status.write("Name:\tpython3\nVmRSS:\t  524288 kB\nThreads:\t3\n")
            status.flush()
            self.assertEqual(recovery["rss_mb"](status.name), 512)
        self.assertEqual(recovery["rss_mb"]("/nonexistent/status"), 0)

    def test_the_report_names_what_each_thread_of_the_app_is_running(self):
        import sys
        watch = threading.Thread(target=recovery["memory_watch"], kwargs={"limit": 10 ** 9, "interval": 60},
                                 daemon=True, name="memory")
        watch.start()
        time.sleep(0.1)
        frames = sys._current_frames()
        lines = recovery["memory_report"](812, {watch.ident: frames[watch.ident],
                                                threading.get_ident(): frames[threading.get_ident()]},
                                          {watch.ident: "memory", threading.get_ident(): "main"})
        self.assertEqual(lines[0], "memory: 812 MB, 2 threads")
        self.assertIn("  memory: memory_watch", lines)
        self.assertIn("  main: (waiting)", lines)  # only the test's own frames: none of the app's


class FillerTests(unittest.TestCase):
    PAGE = ('<div class="filler"><span class="Label">Filler Episodes:</span><span class="Episodes">'
            '<a onclick="jumpToNum(2);">2-3</a>, <a onclick="jumpToNum(7);">7</a></span></div>'
            '<div class="mixed_canon/filler"><a>4</a></div>')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = recovery["State"](Path(self.tmp.name) / "recovery.json")
        self.sent = []
        self.episodes = [self.episode(n) for n in range(1, 5)] + [self.episode(7, file=None)]
        self.series = [{"id": 1, "title": "Naruto"}, {"id": 2, "title": "Dragon Ball GT"}]

    @staticmethod
    def episode(number, file=True, monitored=True, season=1):
        return {"id": number, "seasonNumber": season, "absoluteEpisodeNumber": number, "monitored": monitored,
                "episodeFileId": (100 + number if file is True else file)}

    def call(self, path, body=None, method=None):
        if path == "series":
            return self.series
        if path == "episode?seriesId=1":
            return self.episodes
        self.sent.append((path, body, method))

    def tick(self, now=1000, **kwargs):
        return recovery["filler_tick"](self.state, self.call, now, page=lambda slug: self.PAGE, **kwargs)

    def test_the_sweep_is_off_unless_the_person_asks_for_it(self):
        self.assertFalse(recovery["SKIP_FILLER"])

    def test_the_persons_choice_reaches_the_service(self):
        compose = (ROOT / "stacks/automation/compose.yaml").read_text()
        service = compose[compose.index("\n  arr-recovery:\n"):].split("\n\n  ")[0]
        self.assertIn("ANIME_FILLER: ${ANIME_FILLER:-}", service)

    def test_unfollows_filler_and_deletes_what_came_back(self):
        self.assertEqual(self.tick(), 2)
        self.assertEqual(self.sent, [
            ("episode/monitor", {"episodeIds": [2, 3, 7], "monitored": False}, "PUT"),
            ("episodefile/bulk", {"episodeFileIds": [102, 103]}, "DELETE")])
        self.assertEqual(self.state.data["fixed"]["events"],
                         [{"what": "filler", "label": "Naruto", "count": 2}])

    def test_runs_once_a_day(self):
        self.tick()
        self.sent.clear()
        self.assertEqual(self.tick(now=2000), 0)
        self.assertEqual(self.sent, [])
        self.tick(now=1000 + 86400)
        self.assertTrue(self.sent)

    def test_show_not_listed_is_never_touched(self):
        self.series = [self.series[1]]
        self.tick()
        self.assertEqual(self.sent, [])

    def test_file_shared_with_a_canon_episode_stays(self):
        self.episodes = [self.episode(1, file=101), self.episode(2, file=101), self.episode(3)]
        self.tick()
        self.assertEqual(self.sent[-1], ("episodefile/bulk", {"episodeFileIds": [103]}, "DELETE"))

    def test_specials_are_left_alone(self):
        self.episodes = [self.episode(2, season=0)]
        self.tick()
        self.assertEqual(self.sent, [])

    def test_page_without_filler_or_with_too_many_changes_nothing(self):
        self.assertEqual(recovery["filler_tick"](self.state, self.call, 1000, page=lambda slug: "<html>"), 0)
        self.assertEqual(self.sent, [])
        self.state.data["filler"]["due"] = 0
        self.assertEqual(self.tick(most=1), 0)
        self.assertEqual(self.sent, [])

    def test_a_failed_read_tries_again_in_an_hour(self):
        def down(slug):
            raise urllib.error.URLError("no route")
        recovery["filler_tick"](self.state, self.call, 1000, page=down)
        self.assertEqual(self.state.data["filler"]["due"], 1000 + 3600)

    def test_the_daily_message_names_them(self):
        lines = recovery["fixed_message"]([{"what": "filler", "label": "Naruto", "count": 2}])
        self.assertEqual(lines, ["Removed 2 filler episodes that came back: Naruto (2)"])


class SubtitleTests(unittest.TestCase):
    NOW = 1_800_000_000

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = recovery["State"](Path(self.tmp.name) / "recovery.json")
        self.status, self.jobs, self.searched = "Good", [], []
        self.series = [{"sonarrSeriesId": 1, "title": "South Park", "episodeMissingCount": 167, "tags": []},
                       {"sonarrSeriesId": 2, "title": "One Piece", "episodeMissingCount": 240, "tags": ["anime"]},
                       {"sonarrSeriesId": 3, "title": "Mad Men", "episodeMissingCount": 1, "tags": []},
                       {"sonarrSeriesId": 4, "title": "Andor", "episodeMissingCount": 0, "tags": []}]

    def bazarr(self, path, form=None, method=None):
        if method == "PATCH":
            self.searched.append(form)
            return None
        if path == "providers":
            return {"data": [{"name": "gestdown", "status": "Good"},
                             {"name": "opensubtitlescom", "status": self.status}]}
        if path == "system/jobs":
            return {"data": self.jobs}
        return {"data": self.series}

    def tick(self, now=None):
        return recovery["subtitle_tick"](self.state, self.bazarr, now or self.NOW)

    def test_one_show_per_scan_smallest_first_and_never_anime(self):
        self.tick(), self.tick()
        self.assertEqual(self.searched, [{"seriesid": 3, "action": "search-missing"},
                                         {"seriesid": 1, "action": "search-missing"}])

    def test_a_finished_round_rests(self):
        self.tick(), self.tick()
        self.assertIsNone(self.tick(self.NOW + 3600))
        self.assertEqual(len(self.searched), 2)
        self.tick(self.NOW + 21 * 3600)
        self.assertEqual(len(self.searched), 3)

    def test_the_limit_ends_the_round_and_the_next_starts_over(self):
        self.tick()
        self.status = "DownloadLimitExceeded"
        self.assertIsNone(self.tick())
        self.status = "Good"
        self.tick()
        self.assertEqual([f["seriesid"] for f in self.searched], [3, 3])

    def test_waits_for_a_running_search_but_not_a_sync(self):
        self.jobs = [{"job_name": "Searching", "status": "running"}]
        self.assertIsNone(self.tick())
        self.jobs = [{"job_name": "Synced movies with Radarr", "status": "running"}]
        self.assertEqual(self.tick()["title"], "Mad Men")

    def test_nothing_to_search_rests(self):
        self.series = []
        self.assertIsNone(self.tick())
        self.assertGreater(self.state.data["subtitles"]["due"], self.NOW)


class SubtitleCacheTests(unittest.TestCase):
    NOW = datetime(2026, 11, 20, 22, 0, tzinfo=timezone.utc).timestamp()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = recovery["State"](Path(self.tmp.name) / "recovery.json")
        self.items, self.sessions, self.fetched = [], [], []

    @staticmethod
    def item(id, subtitles=(("subrip", True),), added="2026-11-20T20:38:00.0000000Z"):
        streams = [{"Type": "Video", "Index": 0}] + [
            {"Type": "Subtitle", "Index": n + 1, "Codec": codec, "IsTextSubtitleStream": text, "IsExternal": False}
            for n, (codec, text) in enumerate(subtitles)]
        return {"Id": id, "DateCreated": added, "MediaSources": [{"Id": id, "MediaStreams": streams}]}

    def jellyfin(self, path, method=None):
        if path == "Sessions":
            return self.sessions
        return {"Items": self.items}

    def fetch(self, item, source, index):
        self.fetched.append((item, index))

    def tick(self, now=None, **kwargs):
        kwargs.setdefault("fetch", self.fetch)
        return recovery["subtitle_cache_tick"](self.state, self.jellyfin, now or self.NOW, spawn=lambda run: run(),
                                               **kwargs)

    def test_new_files_with_text_subtitles_inside_once(self):
        self.items = [self.item("film", (("PGSSUB", False), ("subrip", True))), self.item("none", ()),
                      self.item("images", (("PGSSUB", False),)),
                      self.item("old", added="2026-11-01T10:00:00.0000000Z")]
        self.assertEqual(self.tick(), 1)
        self.assertEqual(self.fetched, [("film", 2)])
        self.assertEqual(self.tick(), 0)
        self.assertTrue(self.state.data["subtitleCache"]["film"]["done"])

    def test_not_while_someone_watches(self):
        self.items = [self.item("film")]
        self.sessions = [{"NowPlayingItem": {"Id": "other"}}, {}]
        self.assertEqual(self.tick(), 0)
        self.assertEqual(self.fetched, [])
        self.sessions = [{}]
        self.assertEqual(self.tick(), 1)

    def test_stops_when_someone_starts_watching(self):
        self.items = [self.item("a"), self.item("b")]

        def fetch(item, source, index):
            self.fetched.append((item, index))
            self.sessions = [{"NowPlayingItem": {"Id": "a"}}]
        self.tick(fetch=fetch)
        self.assertEqual(self.fetched, [("a", 1)])
        self.assertNotIn("b", self.state.data["subtitleCache"])

    def test_a_failed_file_is_tried_a_few_times(self):
        self.items = [self.item("film")]

        def down(item, source, index):
            self.fetched.append(item)
            raise urllib.error.URLError("timed out")
        for _ in range(4):
            self.tick(fetch=down)
        self.assertEqual(self.fetched, ["film"] * 3)

    def test_never_reads_a_file_on_the_debrid_mount(self):
        root = Path(self.tmp.name)
        mount, library = root / "debrid", root / "library"
        (mount / "__all__" / "Film.2026").mkdir(parents=True)
        library.mkdir()
        (mount / "__all__" / "Film.2026" / "film.mkv").touch()
        (library / "debrid.mkv").symlink_to(mount / "__all__" / "Film.2026" / "film.mkv")
        (library / "local.mkv").touch()
        self.items = [self.item("debrid"), self.item("local")]
        for item in self.items:
            item["MediaSources"][0]["Path"] = str(library / f"{item['Id']}.mkv")
        self.assertEqual(self.tick(mount=str(mount)), 1)
        self.assertEqual(self.fetched, [("local", 1)])
        self.assertNotIn("debrid", self.state.data["subtitleCache"])

    def test_held_while_debrid_is_down_and_forgets_old_files(self):
        self.items = [self.item("film")]
        self.assertEqual(self.tick(paused=True), 0)
        self.tick()
        self.tick(self.NOW + 8 * 86400)
        self.assertNotIn("film", self.state.data["subtitleCache"])


class FirstScanTests(unittest.TestCase):
    NOW = datetime(2026, 12, 19, tzinfo=timezone.utc).timestamp()
    FILM = [{"file": {"path": "/srv/library/movies/Film (1968)/Film (1968).mkv"}}]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = recovery["State"](Path(self.tmp.name) / "recovery.json")
        self.folders, self.scans = [], 0

    def jellyfin(self, path, method=None):
        if path == "Library/VirtualFolders":
            return [{"Name": "Movies", "Locations": ["/media/movies", "/srv/library/movies"]},
                    {"Name": "Series", "Locations": ["/media/series", "/srv/library/series"]}]
        if method == "POST":
            self.assertEqual(path, "Library/Refresh")
            self.scans += 1
            return None
        return {"Items": [{"Name": Path(folder).name, "Path": folder} for folder in self.folders]}

    def tick(self, files, now=None):
        with contextlib.redirect_stdout(io.StringIO()):
            return recovery["first_scan_tick"](self.state, self.jellyfin, files, now or self.NOW)

    def test_the_first_film_of_a_new_server_gets_jellyfin_to_scan(self):
        self.assertEqual(self.tick(self.FILM), 1)
        self.assertEqual(self.scans, 1)

    def test_a_library_jellyfin_already_found_things_in_is_left_to_radarr_and_sonarr(self):
        self.folders = ["/srv/library/movies"]
        self.assertEqual(self.tick(self.FILM), 0)
        self.assertEqual(self.tick([]), 0)
        self.assertEqual(self.scans, 0)

    def test_a_folder_jellyfin_takes_nothing_from_is_scanned_again_only_after_hours(self):
        self.tick(self.FILM)
        self.assertEqual(self.tick(self.FILM, self.NOW + 3600), 0)
        self.assertEqual(self.tick(self.FILM, self.NOW + 6 * 3600), 1)
        self.assertEqual(self.scans, 2)


class TitleTests(unittest.TestCase):
    NOW = datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = recovery["State"](Path(self.tmp.name) / "recovery.json")
        self.posted = []
        self.items = {"anime": [], "series": [], "galego": []}

    @staticmethod
    def episode(id, name, added="2026-10-30T10:00:00.0000000Z", series="One Piece"):
        return {"Id": id, "Name": name, "SeriesName": series, "DateCreated": added}

    def jellyfin(self, path, method=None):
        if path == "Library/VirtualFolders":
            return [{"Name": "Anime", "ItemId": "anime", "Locations": ["/media/anime"]},
                    {"Name": "Series", "ItemId": "series", "Locations": ["/media/series"]},
                    {"Name": "Galego", "ItemId": "galego", "Locations": ["/media/galego"]}]
        if method == "POST":
            self.posted.append(path.split("/")[1])
            return None
        return {"Items": self.items[path.split("ParentId=")[1].split("&")[0]]}

    def tick(self, now=None, **kwargs):
        return recovery["title_tick"](self.state, self.jellyfin, now or self.NOW, sleep=lambda s: None, **kwargs)

    def test_asks_again_only_for_recent_episodes_without_a_title(self):
        self.items["anime"] = [self.episode("show", "One Piece"), self.episode("generic", "Episodio 5"),
                               self.episode("double", "Episodio 1 / Episodio 2"),
                               self.episode("good", "Episodio final"),
                               self.episode("old", "One Piece", added="2026-09-01T10:00:00.0000000Z")]
        self.assertEqual(self.tick(), 3)
        self.assertEqual(self.posted, ["show", "generic", "double"])

    def test_galego_keeps_its_own_titles(self):
        self.items["galego"] = [self.episode("g", "Episodio 5")]
        self.assertEqual(self.tick(), 0)

    def test_weekly(self):
        self.items["series"] = [self.episode("a", "Episode 1")]
        self.tick()
        self.assertEqual(self.tick(self.NOW + 3600), 0)
        self.assertEqual(self.tick(self.NOW + 7 * 86400), 1)

    def test_a_few_at_a_time(self):
        self.items["anime"] = [self.episode(str(n), "One Piece") for n in range(30)]
        self.assertEqual(self.tick(budget=25), 25)

    def test_a_failed_read_tries_again(self):
        def down(path, method=None):
            raise urllib.error.URLError("no route")
        with self.assertRaises(OSError):
            recovery["title_tick"](self.state, down, self.NOW)
        self.assertNotIn("due", self.state.data["titles"])


class FolderTests(unittest.TestCase):
    def test_the_mount_and_the_download_folders_are_where_the_server_keeps_them(self):
        self.assertEqual([recovery[name] for name in ("MOUNT", "MANUAL", "SONARR_DOWNLOADS")],
                         ["/srv/debrid/__all__", "/srv/library/downloads/manual", "/srv/library/downloads/sonarr/"])
        with patch.dict(os.environ, {"DEBRID_MOUNT": "/home/you/data/debrid", "LIBRARY_DIR": "/home/you/data/library"}):
            there = runpy.run_path(str(ROOT / "services/arr-recovery/app.py"))
        self.assertEqual([there[name] for name in ("MOUNT", "MANUAL", "SONARR_DOWNLOADS")],
                         ["/home/you/data/debrid/__all__", "/home/you/data/library/downloads/manual",
                          "/home/you/data/library/downloads/sonarr/"])

    def test_the_folders_it_writes_are_mounted_at_the_path_sonarr_knows_them_by(self):
        compose = (ROOT / "stacks/automation/compose.yaml").read_text()
        for name in ("manual", "sonarr"):
            self.assertIn(f"- ${{LIBRARY_DIR}}/downloads/{name}:${{LIBRARY_DIR}}/downloads/{name}\n", compose)


if __name__ == "__main__":
    unittest.main()
