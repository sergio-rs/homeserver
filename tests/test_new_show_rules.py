"""The rules that settle what used to need a person after adding a show: packs split into season
folders, anime packs numbered by absolute episode, Seerr requests for every season (searched as
soon as Seerr's webhook arrives), unreadable downloads found by a read test, and the daily "Fixed by
itself" message."""
import contextlib
import io
import json
import os
import runpy
import tempfile
import threading
import unittest
import unittest.mock
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
with unittest.mock.patch.dict(os.environ, {"MEDIA_LANGUAGE": "es"}):  # the Castilian rules
    recovery = runpy.run_path(str(ROOT / "services/arr-recovery/app.py"))
NOW = 1_800_000_000


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def episode(id_, season, number, absolute, title, has_file=False):
    return {"id": id_, "seasonNumber": season, "episodeNumber": number, "absoluteEpisodeNumber": absolute,
            "title": title, "hasFile": has_file, "monitored": True}


# Dragon Ball GT on TVDB: 16 + 24 + 24 episodes. Only the ones the tests use.
GT = {"id": 67, "title": "Dragon Ball GT", "seriesType": "anime"}
GT_EPISODES = [episode(1, 1, 3, 3, "Terror on Imecka"), episode(2, 2, 2, 18, "Unexpected Power"),
               episode(3, 2, 18, 34, "Back in the Game"), episode(4, 3, 9, 49, "The Two-Star Dragon"),
               episode(5, 1, 1, 1, "A Grand Wish", has_file=True)]
DRAGON_BALL = {"id": 12, "title": "Dragon Ball"}


def parse_gt(name):
    """Sonarr's parse of a GT pack's file names, as it answers on a live server."""
    by_name = {(e["seasonNumber"], e["episodeNumber"]): e for e in GT_EPISODES}
    stated = recovery["named_episodes"](name)
    series = DRAGON_BALL if name.startswith("Dragon Ball - ") else GT
    episodes = [by_name[k] for k in stated if k in by_name] if series is GT else []
    return {"series": series, "episodes": episodes,
            "parsedEpisodeInfo": {"quality": {"quality": {"name": "HDTV-720p"}}, "languages": [{"id": 0}]}}


class FileEpisodeTests(unittest.TestCase):
    def setUp(self):
        self.by_absolute = {e["absoluteEpisodeNumber"]: e for e in GT_EPISODES}

    def read(self, name, parsed=None):
        chosen = recovery["file_episodes"](name, parsed or parse_gt(name), GT, self.by_absolute)
        return [(e["seasonNumber"], e["episodeNumber"]) for e in chosen] if chosen else None

    def test_episode_number_that_is_absolute_is_settled_by_the_title(self):
        # Sonarr reads S02E18 ("Back in the Game"); the title says absolute 18, TVDB's S02E02.
        self.assertEqual(self.read("Dragon Ball GT - S02E18 - Ya' Data's Flawed!! -- Unexpected Power.mkv"), [(2, 2)])

    def test_both_readings_the_same_need_no_title(self):
        self.assertEqual(self.read("Dragon Ball GT - S01E03 - The Ultimate Moneygrubbers!! -- Terror on Imecka.mkv"),
                         [(1, 3)])
        self.assertEqual(self.read("Dragon Ball GT - S01E03 1080p.mkv"), [(1, 3)])

    def test_absolute_number_past_the_season_is_taken_on_its_title(self):
        # S04E49: TVDB has no fourth season; absolute 49 is S03E09, and the title agrees.
        self.assertEqual(self.read("Dragon Ball GT - S04E49 - The Strongest Enemy! -- The Two-Star Dragon.mkv"),
                         [(3, 9)])
        self.assertIsNone(self.read("Dragon Ball GT - S04E49 - The Strongest Enemy!.mkv"))

    def test_two_readings_without_a_title_are_left_alone(self):
        self.assertIsNone(self.read("Dragon Ball GT - S02E18 1080p.mkv"))

    def test_another_shows_file_in_the_same_pack_is_skipped(self):
        self.assertIsNone(self.read("Dragon Ball - S01E03 - The Nimbus Cloud of Roshi.mkv"))

    def test_number_only_names_count_when_sonarr_read_the_same_absolute_number(self):
        boruto = {"id": 68, "seriesType": "anime"}
        ep95 = episode(95, 1, 95, 95, "Tactics for Getting Out")
        parsed = {"series": boruto, "episodes": [ep95], "parsedEpisodeInfo": {"absoluteEpisodeNumbers": [95]}}
        name = "[Erai-raws] Boruto - Naruto Next Generations - 95 [1080p][Multiple Subtitle][5E44E959].mkv"
        self.assertEqual(recovery["file_episodes"](name, parsed, boruto, {}), [ep95])
        wrong = {**parsed, "parsedEpisodeInfo": {"absoluteEpisodeNumbers": [96]}}
        self.assertIsNone(recovery["file_episodes"](name, wrong, boruto, {}))

    def test_other_series_go_by_the_name_only(self):
        korra = {"id": 65, "seriesType": "standard"}
        ep = episode(7, 3, 7, 33, "Original Airbenders")
        parsed = {"series": korra, "episodes": [ep]}
        self.assertEqual(recovery["file_episodes"]("The Legend of Korra S03E07 MULTi 1080p.mkv", parsed, korra, {}), [ep])
        self.assertIsNone(recovery["file_episodes"]("The Legend of Korra S03E08 MULTi 1080p.mkv", parsed, korra, {}))


class FolderImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = recovery["State"](self.root / "recovery.json")

    def pack(self, folders):
        for folder, names in folders.items():
            (self.root / folder).mkdir()
            for name in names:
                (self.root / folder / name).write_bytes(b"x")

    def record(self, title, message, seriesId=67, added=NOW - 3600):
        return {"id": 1, "downloadId": "D1", "title": title, "status": "completed", "trackedDownloadState": "importPending",
                "seriesId": seriesId, "outputPath": str(self.root / title), "added": iso(added),
                "statusMessages": [{"messages": [message]}]}

    def run_tick(self, records, series, episodes, parse, now=NOW):
        sent = []
        def call(path, body=None, method=None):
            if body is not None:
                sent.append(body)
                return {"id": 9}
            if path.startswith("queue"):
                return {"records": records}
            if path.startswith("series/"):
                return series
            if path.startswith("episode?"):
                return episodes
            if path.startswith("history?"):
                return {"records": [{"quality": {"quality": {"name": "Bluray-1080p"}}, "languages": [{"id": 8}]}]}
            if path.startswith("parse?"):
                from urllib.parse import parse_qs
                return parse(parse_qs(path[6:])["title"][0])
            raise AssertionError(path)
        with contextlib.redirect_stdout(io.StringIO()):
            count = recovery["folder_import_tick"](self.state, call, now, size=lambda path: 1024 ** 3)
        return count, sent

    def test_split_season_folders_of_a_mixed_dragon_ball_pack(self):
        name = "Dragon Ball, Z and GT Complete Series, Movies and Specials 1080p Rip 10bits x265-Rapta"
        self.pack({name.replace("Specials", f"Specials S0{n}"): files for n, files in (
            (1, ["Dragon Ball - S01E03 - The Nimbus Cloud of Roshi.mkv",
                 "Dragon Ball GT - S01E03 - The Ultimate Moneygrubbers!! -- Terror on Imecka.mkv",
                 "Dragon Ball GT - S01E01 - A Grand Wish.mkv"]),            # already in the library
            (2, ["Dragon Ball GT - S02E18 - Ya' Data's Flawed!! -- Unexpected Power.mkv",
                 "Dragon Ball GT - S02E18 - sample.mkv"]),
            (4, ["Dragon Ball GT - S04E49 - The Strongest Enemy! -- The Two-Star Dragon.mkv"]))})
        (self.root / "Unrelated Show S01 1080p").mkdir()
        record = self.record(name, "No files found are eligible for import in " + name)
        count, sent = self.run_tick([record], GT, GT_EPISODES, parse_gt)
        self.assertEqual(count, 3)
        files = sent[0]["files"]
        self.assertEqual(sent[0]["importMode"], "auto")
        self.assertEqual(sorted((Path(f["path"]).name[:25], f["episodeIds"]) for f in files),
                         [("Dragon Ball GT - S01E03 -", [1]), ("Dragon Ball GT - S02E18 -", [2]),
                          ("Dragon Ball GT - S04E49 -", [4])])
        self.assertEqual({f["quality"]["quality"]["name"] for f in files}, {"Bluray-1080p"})  # the grab's
        self.assertEqual({f["downloadId"] for f in files}, {"D1"})
        self.assertEqual(self.state.data["fixed"]["events"], [{"what": "imported", "label": "Dragon Ball GT", "count": 3}])

    def test_a_complete_pack_split_per_season(self):
        name = "The Legend of Korra COMPLETE S01-S04 MULTi 1080p BluRay REMUX AVC-GLaDOS"
        self.pack({name.replace("S01-S04", "S01"): ["The Legend of Korra S01E01 MULTi 1080p BluRay REMUX AVC-GLaDOS.mkv"],
                   name.replace("S01-S04", "S03"): ["The Legend of Korra S03E07 MULTi 1080p BluRay REMUX AVC-GLaDOS.mkv"]})
        korra = {"id": 65, "title": "The Legend of Korra", "seriesType": "standard"}
        episodes = [episode(11, 1, 1, 1, "Welcome to Republic City"), episode(37, 3, 7, 33, "Original Airbenders")]
        by_name = {(e["seasonNumber"], e["episodeNumber"]): e for e in episodes}
        parse = lambda n: {"series": korra, "episodes": [by_name[k] for k in recovery["named_episodes"](n)]}
        count, sent = self.run_tick([self.record(name, "No files found are eligible", seriesId=65)],
                                    korra, episodes, parse)
        self.assertEqual(count, 2)
        self.assertEqual(sorted(f["episodeIds"] for f in sent[0]["files"]), [[11], [37]])

    def test_waits_after_the_grab_and_for_pack_import_ticks_turn(self):
        name = "Dragon Ball GT S01 1080p"
        self.pack({name: ["Dragon Ball GT - S01E03 - Terror on Imecka.mkv"]})
        fresh = self.record(name, "No files found are eligible", added=NOW - 300)
        self.assertEqual(self.run_tick([fresh], GT, GT_EPISODES, parse_gt), (0, []))
        refused = self.record(name, "Episode 1x02 was not found in the grabbed release: Dragon Ball GT - 001")
        self.state.data["packImports"] = {"D1": NOW - 60}
        self.assertEqual(self.run_tick([refused], GT, GT_EPISODES, parse_gt), (0, []))
        self.assertEqual(self.run_tick([refused], GT, GT_EPISODES, parse_gt, now=NOW + 900)[0], 1)

    def test_two_tries_an_hour_apart_then_left_alone(self):
        name = "Show S01 1080p"
        self.pack({name: []})
        record = self.record(name, "No files found are eligible")
        for now in (NOW, NOW + 600, NOW + 3600, NOW + 7200, NOW + 99999):
            self.run_tick([record], GT, GT_EPISODES, parse_gt, now=now)
        self.assertEqual(self.state.data["folderImports"]["D1"], {"tries": 2, "at": NOW + 3600})
        self.run_tick([], GT, GT_EPISODES, parse_gt)
        self.assertEqual(self.state.data["folderImports"], {})  # Gone from the queue: forgotten.

    def test_a_file_left_behind_by_a_pack_sonarr_imported_is_taken_by_its_own_name(self):
        name = "Breaking Bad - Temporada 1 Completa"
        self.pack({name: ["Breaking_Bad_1x07_A_No-Rough-Stuff-Type_Deal.mkv"]})
        show = {"id": 12, "seriesType": "standard"}
        episodes = [{"id": 800 + n, "seasonNumber": 1, "episodeNumber": n, "monitored": True, "hasFile": n != 7,
                     "title": ""} for n in range(1, 8)]
        parse = lambda n: {"series": show, "episodes": [e for e in episodes if ({(1, e["episodeNumber"])} == recovery["named_episodes"](n))]}
        message = "Episode file already imported at 10/31/2026 16:02:36"
        blocked = self.record(name, message)
        blocked["statusMessages"].append({"messages": ["Unable to determine if file is a sample"]})
        self.assertEqual(self.run_tick([blocked], show, episodes, parse), (0, []))  # Not readable yet.
        count, sent = self.run_tick([self.record(name, message)], show, episodes, parse)
        self.assertEqual(count, 1)
        self.assertEqual([f["episodeIds"] for f in sent[0]["files"]], [[807]])

    def test_episode_names_with_a_cross(self):
        named = recovery["named_episodes"]
        self.assertEqual(named("/d/Dexter_4x02_Esta_Por_Verse_720p.mkv"), {(4, 2)})
        self.assertEqual(named("Show 12x05 1080p.mkv"), {(12, 5)})
        self.assertEqual(named("Show 1920x1080 AC3 5.1x264.mkv"), set())

    def test_episode_names_of_spanish_sites(self):
        named = recovery["named_episodes"]
        self.assertEqual(named("The Crown - Temporada 3 [HDTV][Cap.304][Castellano][www.pctnew.org].avi"), {(3, 4)})
        self.assertEqual(named("Los Simpsons - Temporada 10 [HDTV 720p][Cap.1005][AC3 5.1 Castellano].mkv"), {(10, 5)})
        self.assertEqual(named("Show [Cap. 712].mkv"), {(7, 12)})
        self.assertEqual(named("Capitulo 304.mkv"), set())

    def crown(self, title, message, english_tagged=True, single=False):
        """A Castilian pack over a season with E1 Castilian already, E2 English, E3 missing."""
        name = "The Crown - Temporada 3 [HDTV][Cap.301_310][Castellano][www.pctnew.org]"
        if not (self.root / name).exists():
            self.pack({name: [f"The Crown - Temporada 3 [HDTV][Cap.30{n}][Castellano][www.pctnew.org].avi" for n in (1, 2, 3)]})
        # pack_import_tick has had its try; each case starts with no folder import tried.
        self.state.data.update(packImports={"D1": NOW - 1000}, folderImports={})
        show = {"id": 40, "title": "The Crown", "seriesType": "standard", "qualityProfileId": 7,
                "originalLanguage": {"name": "English"}}
        episodes = [dict(episode(300 + n, 3, n, None, ""), hasFile=n < 3, episodeFileId=n if n < 3 else 0) for n in (1, 2, 3)]
        files = [{"id": 1, "mediaInfo": {"audioLanguages": "spa", "audioStreamCount": 1}, "languages": [{"name": "Spanish"}]},
                 {"id": 2, "mediaInfo": {"audioLanguages": "eng" if english_tagged else "", "audioStreamCount": 1},
                  "languages": [{"name": "English"}]}]
        by_name = {(e["seasonNumber"], e["episodeNumber"]): e for e in episodes}
        parse = lambda n: {"series": show, "episodes": [by_name[k] for k in recovery["named_episodes"](n)]}
        record = self.record(name, message, seriesId=40)
        records = [dict(record, id=n) for n in ((1,) if single else (1, 2, 3))]  # Sonarr lists a pack once per episode.
        sent, asked = [], []
        def call(path, body=None, method=None):
            asked.append(path)
            if body is not None:
                sent.append(body)
                return {"id": 9}
            answers = {"queue": {"records": records}, "series/": show, "episode?": episodes, "episodefile?": files,
                       "qualityprofile": [{"id": 7, "name": recovery["SPANISH_PROFILE"]}],
                       "history?": {"records": [{"sourceTitle": title, "quality": {"quality": {"name": "HDTV-720p"}},
                                                 "languages": [{"id": 3, "name": "Spanish"}]}]}}
            if path.startswith("parse?"):
                from urllib.parse import parse_qs
                return parse(parse_qs(path[6:])["title"][0])
            return next(v for k, v in answers.items() if path.startswith(k))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            count = recovery["folder_import_tick"](self.state, call, NOW, size=lambda path: 1024 ** 3)
        return count, sorted(f["episodeIds"][0] for s in sent for f in s["files"]), asked, out.getvalue()

    def test_a_castilian_pack_goes_over_english_files_and_never_over_spanish_ones(self):
        count, imported, _, said = self.crown("The Crown - Temporada 3 [HDTV][Cap.301_310][Castellano]",
                                              "Episode 3x02 was not found in the grabbed release: The Crown S03E01 [Castellano].avi")
        self.assertEqual((count, imported), (2, [302, 303]))
        self.assertIn("1 Castilian over files without Spanish", said)

    def test_a_latino_pack_only_fills_missing_episodes(self):
        count, imported, _, _ = self.crown("The Crown S03 [Castellano + Latino]",
                                           "Episode 3x02 was not found in the grabbed release")
        self.assertEqual((count, imported), (1, [303]))

    def test_a_refused_upgrade_that_isnt_castilian_is_left_to_stuck_tick(self):
        count, imported, asked, _ = self.crown("The Crown S03 1080p WEB-DL", "Not a Custom Format upgrade for existing episode file(s)")
        self.assertEqual((count, imported), (0, []))
        self.assertFalse([p for p in asked if p.startswith("parse?")])  # No file was read.
        count, imported, _, _ = self.crown("The Crown - Temporada 3 [Cap.301_310][Castellano]",
                                           "Not a Custom Format upgrade for existing episode file(s)")
        self.assertEqual(imported, [302, 303])

    def test_one_refused_castilian_episode_is_left_to_refused_spanish_tick(self):
        count, imported, asked, _ = self.crown("The Crown S03E02 [Castellano]", "Not a Custom Format upgrade",
                                               single=True)
        self.assertEqual((count, imported), (0, []))
        self.assertFalse([p for p in asked if not p.startswith("queue")])

    def test_a_missing_folder_with_no_season_folders_is_not_imported(self):
        record = self.record("Gone 1080p", "No files found are eligible")
        self.assertEqual(self.run_tick([record], GT, GT_EPISODES, parse_gt), (0, []))


    def test_episodes_of_seasons_not_followed_stay_out(self):
        name = "Dragon Ball GT Complete 1080p"
        self.pack({name: ["Dragon Ball GT - S01E03 - Terror on Imecka.mkv",
                          "Dragon Ball GT - S04E49 - The Two-Star Dragon.mkv"]})
        episodes = [dict(e, monitored=e["seasonNumber"] != 3) for e in GT_EPISODES]
        count, sent = self.run_tick([self.record(name, "No files found are eligible for import in " + name)],
                                    GT, episodes, parse_gt)
        self.assertEqual(count, 1)
        self.assertEqual([f["episodeIds"] for f in sent[0]["files"]], [[1]])


class DroppedPackTests(unittest.TestCase):
    """TorBox named "Dexter S04E01-E12" after one file: Sonarr imported it and dropped eleven."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = recovery["State"](self.root / "recovery.json")
        self.series = {"id": 9, "title": "Dexter", "seriesType": "standard"}
        self.episodes = [{"id": 400 + n, "seasonNumber": 4, "episodeNumber": n, "monitored": True,
                          "hasFile": n == 2} for n in (1, 2, 3)]
        self.grabbed = [{"episodeId": 400 + n, "quality": {"quality": {"name": "Bluray-720p"}}, "languages": [{"id": 3}]}
                        for n in (1, 2, 3)]
        self.mount = {"Dexter - Temporada 4 Completa": ["Dexter_4x01_Viviendo.mkv", "Dexter_4x02_Esta.mkv",
                                                        "Dexter_4x03_Cegado.mkv"],
                      "House - Temporada 4": ["Dexter_4x02_Esta.mkv"]}
        self.imported = [{"downloadId": "D1", "seriesId": 9, "sourceTitle": "Dexter_4x02_Esta", "date": iso(NOW - 3600),
                          "data": {"droppedPath": "/srv/library/downloads/sonarr/Dexter_4x02_Esta/Dexter_4x02_Esta.mkv"}}]

    def run_tick(self, queue=(), now=NOW):
        sent, links, made = [], [], []
        by_number = {e["episodeNumber"]: e for e in self.episodes}
        def call(path, body=None, method=None):
            if body is not None:
                sent.append(body)
                return {"id": 9}
            if path.startswith("history/since"):
                return self.imported
            if path.startswith("queue"):
                return {"records": list(queue)}
            if path.startswith("series/"):
                return self.series
            if path.startswith("episode?"):
                return self.episodes
            if path.startswith("history?"):
                return {"records": self.grabbed}
            if path.startswith("parse?"):
                from urllib.parse import parse_qs
                pairs = recovery["named_episodes"](parse_qs(path[6:])["title"][0])
                return {"series": self.series, "episodes": [by_number[n] for _, n in pairs]}
            raise AssertionError(path)
        mount = recovery["MOUNT"]
        def walk(folder):
            yield folder, [], self.mount[folder.rsplit("/", 1)[-1]]
        def exists(path):
            folder, name = path[len(mount) + 1:].split("/")
            return name in self.mount.get(folder, [])
        with contextlib.redirect_stdout(io.StringIO()):
            count = recovery["dropped_pack_tick"](
                self.state, call, now, listdir=lambda path: list(self.mount), walk=walk, exists=exists,
                size=lambda path: 1024 ** 3, makedirs=lambda path, exist_ok: made.append(path),
                link=lambda target, path: links.append((target, path)))
        return count, sent, links

    def test_the_rest_of_the_pack_is_linked_from_the_mount_and_imported(self):
        count, sent, links = self.run_tick()
        self.assertEqual(count, 2)
        pack = recovery["MOUNT"] + "/Dexter - Temporada 4 Completa"
        manual = recovery["MANUAL"] + "/D1"
        self.assertEqual(links, [(f"{pack}/Dexter_4x01_Viviendo.mkv", f"{manual}/Dexter_4x01_Viviendo.mkv"),
                                 (f"{pack}/Dexter_4x03_Cegado.mkv", f"{manual}/Dexter_4x03_Cegado.mkv")])
        self.assertEqual([(f["path"], f["episodeIds"]) for f in sent[0]["files"]],
                         [(f"{manual}/Dexter_4x01_Viviendo.mkv", [401]), (f"{manual}/Dexter_4x03_Cegado.mkv", [403])])
        self.assertEqual(self.run_tick(now=NOW + 60)[0], 0)  # One try.

    def test_left_alone_while_queued_fresh_complete_or_single(self):
        self.assertEqual(self.run_tick(queue=[{"downloadId": "D1"}])[0], 0)
        self.assertEqual(self.run_tick(now=NOW - 3300)[0], 0)  # imported five minutes ago
        self.assertNotIn("D1", self.state.data["droppedPacks"])
        self.episodes[0]["hasFile"] = self.episodes[2]["hasFile"] = True
        self.assertEqual(self.run_tick()[0], 0)
        self.state.data["droppedPacks"].clear()
        self.episodes[0]["hasFile"] = False
        self.grabbed = self.grabbed[:1]
        self.assertEqual(self.run_tick()[0], 0)

    def test_episodes_nobody_follows_stay_out(self):
        self.episodes[2]["monitored"] = False
        count, sent, _ = self.run_tick()
        self.assertEqual([f["episodeIds"] for f in sent[0]["files"]], [[401]])

    def test_a_file_name_found_in_two_folders_settles_nothing(self):
        self.mount["Dexter Extras"] = ["Dexter_4x02_Esta.mkv"]
        self.assertEqual(self.run_tick(), (0, [], []))


class SeerrRequestTests(unittest.TestCase):
    """Seerr leaves the search to arr-recovery; its webhook makes the first search immediate."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = recovery["State"](Path(self.tmp.name) / "recovery.json")

    def hook(self, body, now=NOW):
        with contextlib.redirect_stdout(io.StringIO()):
            return recovery["seerr_hook"](self.state, body, now)

    def search(self, now, missing, series=()):
        issued = []
        def call(path, body=None, method=None):
            if path == "command":
                if body is None:
                    return []
                issued.append(body)
                return {"id": 7}
            if path.startswith("wanted/missing"):
                return {"records": missing, "totalRecords": len(missing)}
            if path == "series":
                return list(series)
            return {"records": []} if path.startswith("queue") else []
        with contextlib.redirect_stdout(io.StringIO()):
            recovery["retry_tick"](self.state, call, "sonarr", now)
        return issued

    def test_only_approved_shows_are_noted(self):
        self.assertTrue(self.hook({"notification_type": "MEDIA_AUTO_APPROVED", "media_type": "tv", "tvdbId": "81797"}))
        self.assertTrue(self.hook({"notification_type": "MEDIA_APPROVED", "media_type": "tv", "tvdbId": "79824"}))
        self.assertFalse(self.hook({"notification_type": "MEDIA_PENDING", "media_type": "tv", "tvdbId": "1"}))
        self.assertFalse(self.hook({"notification_type": "MEDIA_APPROVED", "media_type": "movie", "tvdbId": ""}))
        self.assertFalse(self.hook({"notification_type": "TEST_NOTIFICATION", "media_type": "", "tvdbId": ""}))
        self.assertEqual(sorted(self.state.data["rush"]), ["79824", "81797"])

    def test_a_requested_show_is_searched_at_once_and_others_after_the_grace(self):
        def ep(id_, series, tvdb):
            return {"id": id_, "seriesId": series, "seasonNumber": 1, "episodeNumber": id_, "monitored": True,
                    "hasFile": False, "airDateUtc": "2020-01-01T00:00:00Z",
                    "series": {"title": f"Show {series}", "tvdbId": tvdb}}
        self.hook({"notification_type": "MEDIA_AUTO_APPROVED", "media_type": "tv", "tvdbId": "81797"})
        self.assertTrue(recovery["rush_pending"](self.state, NOW))
        self.assertEqual(self.search(NOW + 10, [ep(1, 5, 81797), ep(2, 6, 1234)]),
                         [{"name": "EpisodeSearch", "episodeIds": [1]}])
        self.assertFalse(recovery["rush_pending"](self.state, NOW + 10))  # in Sonarr: back to 5 minutes
        self.assertEqual(self.search(NOW + 10 + 900, [ep(2, 6, 1234)]), [{"name": "EpisodeSearch", "episodeIds": [2]}])

    def test_a_show_with_nothing_missing_stops_the_quick_scans(self):
        self.hook({"notification_type": "MEDIA_APPROVED", "media_type": "tv", "tvdbId": "81797"})
        show = {"id": 5, "tvdbId": 81797, "seasons": [], "statistics": {"episodeCount": 20}}
        self.search(NOW + 60, [], [show])
        self.assertTrue(recovery["rush_pending"](self.state, NOW + 60))  # Seerr may still be following seasons
        self.search(NOW + 150, [], [show])
        self.assertFalse(recovery["rush_pending"](self.state, NOW + 150))
        self.assertFalse(recovery["rush_pending"](self.state, NOW + recovery["RUSH_FOR"]))

    def test_the_webhook_needs_seerrs_key_and_wakes_the_scan(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), recovery["handler"](self.state, "http://127.0.0.1:9"))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        body = json.dumps({"notification_type": "MEDIA_AUTO_APPROVED", "media_type": "tv", "tvdbId": "81797"}).encode()
        def post(key):
            request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/seerr", data=body,
                                             headers={"Authorization": key, "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    return response.status
            except urllib.error.HTTPError as error:
                error.close()
                return error.code
        recovery["wake"].clear()
        with patch.dict(os.environ, {"SEERR_API_KEY": "secret"}), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(post("wrong"), 401)
            self.assertFalse(recovery["wake"].is_set())
            self.assertEqual(post("secret"), 200)
        self.assertTrue(recovery["wake"].is_set())
        self.assertIn("81797", self.state.data["rush"])


class FullRequestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = recovery["State"](Path(self.tmp.name) / "recovery.json")
        self.series = [{"id": 67, "tvdbId": 79275, "title": "Dragon Ball GT", "seasons": [
                           {"seasonNumber": 0, "monitored": False}, {"seasonNumber": 1, "monitored": True},
                           {"seasonNumber": 2, "monitored": False}, {"seasonNumber": 3, "monitored": False}]},
                       {"id": 7, "tvdbId": 81797, "title": "One Piece", "seasons": [
                           {"seasonNumber": 1, "monitored": True}, {"seasonNumber": 2, "monitored": False}]}]
        self.requests = [{"id": 21, "type": "tv", "status": 2, "is4k": False, "createdAt": iso(NOW - 3600),
                          "seasons": [{"seasonNumber": 1}], "media": {"tvdbId": 79275, "tmdbId": 12697}},
                         {"id": 3, "type": "tv", "status": 5, "is4k": False, "createdAt": iso(NOW - 7200),
                          "seasons": [{"seasonNumber": 1}], "media": {"tvdbId": 81797, "tmdbId": 37854}}]
        self.tmdb = {12697: [0, 1], 37854: [0, 1, 2, 3]}

    def run_tick(self, now=NOW):
        puts = []
        def call(path, body=None, method=None):
            if method == "PUT":
                puts.append((path, [s["seasonNumber"] for s in body["seasons"] if s["monitored"]]))
                return body
            return self.series
        seerr = lambda path: ({"results": self.requests} if path.startswith("request")
                              else {"seasons": [{"seasonNumber": n} for n in self.tmdb[int(path.split("/")[1])]]})
        with contextlib.redirect_stdout(io.StringIO()):
            recovery["full_request_tick"](self.state, call, now, seerr)
        return puts

    def test_a_request_for_every_seerr_season_follows_every_sonarr_season(self):
        self.assertEqual(self.run_tick(), [("series/67", [1, 2, 3])])  # One Piece asked for part only
        self.assertEqual(self.state.data["fixed"]["events"], [{"what": "followed", "label": "Dragon Ball GT", "count": 2}])

    def test_once_per_set_of_requests(self):
        self.run_tick()
        self.series[0]["seasons"][3]["monitored"] = False  # unfollowed by hand afterwards
        self.assertEqual(self.run_tick(), [])

    def test_requests_older_than_a_week_and_declined_ones_are_left_alone(self):
        self.assertEqual(self.run_tick(now=NOW + 8 * 86400), [])
        self.requests[0]["status"] = 3
        self.assertEqual(self.run_tick(), [])


class EarlyReadTestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = recovery["State"](self.root / "recovery.json")
        (self.root / "The Boys S02E07").mkdir()
        (self.root / "The Boys S02E07" / "The Boys S02E07 2160p.mkv").write_bytes(b"x")

    def run_tick(self, added, readable, now=NOW, path="The Boys S02E07"):
        record = {"id": 4, "downloadId": "B7", "title": "The Boys S02E07 2160p", "status": "completed",
                  "trackedDownloadState": "importPending", "added": iso(added), "episodeId": 9,
                  "outputPath": str(self.root / path),
                  "statusMessages": [{"messages": ["Unable to determine if file is a sample"]}]}
        deleted = []
        def call(path, body=None, method=None):
            if method == "DELETE":
                deleted.append(path)
                return None
            if path.startswith("queue"):
                return {"records": [record]}
            return [{"id": 9, "hasFile": False, "monitored": True}]
        with contextlib.redirect_stdout(io.StringIO()):
            recovery["stuck_tick"](call, now, state=self.state, readable=readable)
        return deleted

    def test_unreadable_after_half_an_hour_is_blocklisted_and_kept_in_the_client(self):
        self.assertEqual(self.run_tick(NOW - 2400, lambda path: False),
                         ["queue/4?removeFromClient=false&blocklist=true&skipRedownload=true"])
        self.assertEqual(self.state.data["fixed"]["events"][0]["reason"], "unreadable files")

    def test_readable_files_wait_the_three_hours_and_are_tested_once(self):
        reads = []
        readable = lambda path: reads.append(path) or True
        self.assertEqual(self.run_tick(NOW - 2400, readable), [])
        self.assertEqual(self.run_tick(NOW - 2400, readable, now=NOW + 600), [])
        self.assertEqual(len(reads), 1)

    def test_not_before_half_an_hour(self):
        self.assertEqual(self.run_tick(NOW - 600, lambda path: False), [])

    def test_a_pack_split_into_season_folders_has_nothing_to_test(self):
        self.assertEqual(self.run_tick(NOW - 2400, lambda path: False, path="Missing COMPLETE S01-S04"), [])


class PackCheckTests(unittest.TestCase):
    LOST = ["Lost_Perdidos_6x01_-_LA_X_BDrip_M-720p_X264_MKVDUAL_AC3 Subs_Esp-Eng.mkv",
            "Lost_Perdidos_6x02_-_LA_X_BDrip_M-720p_X264_MKVDUAL_AC3 Subs_Esp-Eng.mkv",
            "Lost_Perdidos_6x17-6x18_-_El_Fin_BDrip_M-720p_X264_MKVDUAL_AC3 Subs_Esp-EngV2.mkv"]
    EXTRAS = ["Deleted Scenes.mkv", "Lost_-_Extras_T_6_-_Disenando_El_Final_BDripM-1080pIngles_AC3 Sub-Esp.mkv"]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = recovery["State"](self.root / "recovery.json")
        self.source = self.root / "mount"
        self.source.mkdir()
        self.asked = []

    def folder(self, names, name="pack"):
        folder = self.root / name
        folder.mkdir()
        for file in names:
            (self.source / file).write_bytes(b"x")
            (folder / file).symlink_to(self.source / file)
        return folder

    def call(self, path):
        self.asked.append(path)
        # "Boruto - 95" is what Sonarr reads and the file name rules don't.
        return {"parsedEpisodeInfo": {"absoluteEpisodeNumbers": [95]} if "Boruto" in path else {}}

    def left(self, folder):
        return sorted(p.name for p in folder.iterdir())

    def test_extras_go_and_the_files_stay_on_the_mount(self):
        folder = self.folder(self.LOST + self.EXTRAS)
        dropped = recovery["drop_extras"](self.call, str(folder))
        self.assertEqual(sorted(os.path.basename(f) for f in dropped), sorted(self.EXTRAS))
        self.assertEqual(self.left(folder), sorted(self.LOST))
        self.assertTrue(all((self.source / name).exists() for name in self.EXTRAS))

    def test_only_names_without_an_episode_are_sent_to_sonarr(self):
        folder = self.folder(self.LOST + self.EXTRAS)
        recovery["drop_extras"](self.call, str(folder))
        self.assertEqual(len(self.asked), len(self.EXTRAS))

    def test_a_number_only_anime_name_counts_as_an_episode(self):
        names = [f"Boruto - {n}.mkv" for n in (95, 96, 97)]
        folder = self.folder(names)
        self.assertEqual(recovery["drop_extras"](self.call, str(folder)), [])
        self.assertEqual(self.left(folder), sorted(names))

    def test_a_pack_with_too_few_named_files_is_left_alone(self):
        folder = self.folder(self.LOST[:2] + ["Pilot.mkv", "The Second One.mkv"])
        self.assertEqual(recovery["drop_extras"](self.call, str(folder)), [])
        self.assertEqual(len(self.left(folder)), 4)

    def test_a_real_file_is_never_removed(self):
        folder = self.folder(self.LOST)
        (folder / "Deleted Scenes.mkv").write_bytes(b"x")
        self.assertEqual(recovery["drop_extras"](self.call, str(folder)), [])
        self.assertTrue((folder / "Deleted Scenes.mkv").exists())

    def torrent(self, folder, added=1, category="sonarr", progress=1, hash_="a" * 40):
        return {"hash": hash_, "added_on": added, "name": "Lost S06", "category": category, "progress": progress,
                "content_path": str(folder)}

    def check(self, torrents, downloads, now=NOW):
        with patch.dict(recovery["pack_check"].__globals__, {"SONARR_DOWNLOADS": str(downloads) + "/"}):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                recovery["pack_check"](self.state, self.call, torrents, now)
        return out.getvalue()

    def test_a_finished_pack_is_checked_and_reported(self):
        folder = self.folder(self.LOST + self.EXTRAS)
        out = self.check([self.torrent(folder)], self.root)
        self.assertEqual(self.left(folder), sorted(self.LOST))
        self.assertIn("recovery extras: 2 left out of 'Lost S06'", out)
        self.assertEqual(recovery["fixed_message"](self.state.data["fixed"]["events"]),
                         ["Kept 2 extras out of imports: Lost S06 (2)"])

    def test_what_is_unfinished_foreign_or_elsewhere_is_left(self):
        folder = self.folder(self.LOST + self.EXTRAS)
        self.check([self.torrent(folder, progress=0.5), self.torrent(folder, category="radarr")], self.root)
        self.check([self.torrent(folder)], self.root / "elsewhere")
        self.assertEqual(len(self.left(folder)), 5)

    def test_a_pack_is_checked_once_until_it_is_grabbed_again(self):
        folder = self.folder(self.LOST + self.EXTRAS)
        self.check([self.torrent(folder)], self.root)
        self.asked.clear()
        self.check([self.torrent(folder)], self.root)
        self.assertEqual(self.asked, [])
        self.check([self.torrent(folder, added=2)], self.root)
        self.assertEqual(len(self.left(folder)), 3)

    def test_a_failed_check_runs_again(self):
        folder = self.folder(self.LOST + self.EXTRAS)
        good, calls = self.call, []
        def call(path):
            calls.append(path)
            if len(calls) == 1:
                raise OSError("Sonarr away")
            return good(path)
        self.call = call
        self.assertIn("not checked", self.check([self.torrent(folder)], self.root))
        self.assertEqual(len(self.left(folder)), 5)
        self.check([self.torrent(folder)], self.root)
        self.assertEqual(self.left(folder), sorted(self.LOST))

    def test_old_checks_are_forgotten(self):
        folder = self.folder(self.LOST)
        self.check([self.torrent(folder)], self.root)
        self.check([], self.root, NOW + 31 * 86400)
        self.assertEqual(self.state.data["packChecks"], {})

    def test_the_links_are_gone_before_sonarr_gets_the_answer(self):
        folder = self.folder(self.LOST + self.EXTRAS)
        body = json.dumps([self.torrent(folder)]).encode()

        class Upstream(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        def finished(data):
            self.check(json.loads(data), self.root)
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        proxy = ThreadingHTTPServer(("127.0.0.1", 0), recovery["handler"](
            self.state, f"http://127.0.0.1:{upstream.server_port}", finished=finished))
        for server in (upstream, proxy):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{proxy.server_port}/api/v2/torrents/info?category=sonarr"
        with urllib.request.urlopen(url) as response:
            self.assertEqual(response.read(), body)
            self.assertEqual(self.left(folder), sorted(self.LOST))


class FixedMessageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = recovery["State"](Path(self.tmp.name) / "recovery.json")

    def test_sent_once_a_day_with_what_happened(self):
        tick, sent = recovery["fixed_tick"], []
        start = datetime(2026, 10, 23, 10, tzinfo=timezone.utc).timestamp()
        self.assertFalse(tick(self.state, start, sent.append))  # starts counting
        fixed = recovery["fixed"]
        fixed(self.state, "imported", "Gen V", 5)
        fixed(self.state, "imported", "The Legend of Korra", 38)
        fixed(self.state, "cleared", "South.Park.S13.2160p", reason="unreadable files")
        fixed(self.state, "cleared", "Bleach.S04E01", reason="unreadable files")
        fixed(self.state, "cleared", "S0uth.P4rk.21x01", reason="not an upgrade")
        fixed(self.state, "followed", "Dragon Ball GT", 2)
        self.assertFalse(tick(self.state, start + 3600, sent.append))  # before 20:00 (UTC, with no TZ)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(tick(self.state, start + 10 * 3600 + 60, sent.append))
        self.assertEqual(sent[0]["title"], "Fixed by itself: 6")
        self.assertEqual(sent[0]["message"].splitlines(), [
            "- Imported 43 from packs Sonarr/Radarr couldn't: The Legend of Korra (38), Gen V (5)",
            "- Followed every season Seerr asked for: Dragon Ball GT (2)",
            "- Cleared 3 stuck downloads (2 unreadable files, 1 not an upgrade): "
            "South Park S13, Bleach S04E01, S0uth P4rk 21x01"])
        self.assertEqual(self.state.data["fixed"]["events"], [])
        self.assertFalse(tick(self.state, start + 33 * 3600 + 60, sent.append))  # nothing happened: no message
        self.assertEqual(len(sent), 1)


    def test_release_names_read_as_titles(self):
        title = recovery["release_title"]
        self.assertEqual([title(x) for x in (
            "Los siete samurais BD1080.www.pctnew.com.mkv", "HijosAnarquia501 [www.newpct.com]",
            "Fullmetal.Alchemist.Brotherhood.S01.MULTi.1080p.BluRay.Remux.AVC.DTS.HDMA.2.0-FRiTCHi571",
            "One Punch Man [S1 S2 OVA&ODA][Dual Audio][1080p][BD][HEVC 10bit", "Mr. Robot S01", "South Park")],
            ["Los siete samurais", "HijosAnarquia501", "Fullmetal Alchemist Brotherhood S01", "One Punch Man",
             "Mr. Robot S01", "South Park"])

    def test_the_new_and_the_fixed_are_one_library_message(self):
        m = recovery["library_message"]([{"title": "New in the library: 1", "message": "- Monster S01E20",
                                           "priority": 2, "tags": ["tv"]},
                                          {"title": "Fixed by itself: 2", "message": "- Cleared 2 stuck downloads",
                                           "priority": 2, "tags": ["wrench"]}])
        self.assertEqual(m, {"title": "New in the library: 1", "priority": 2, "tags": ["tv"],
                             "message": "- Monster S01E20\n\n**Fixed by itself: 2**\n- Cleared 2 stuck downloads"})
        alone = {"title": "Fixed by itself: 2", "message": "- x", "priority": 2, "tags": ["wrench"]}
        self.assertEqual(recovery["library_message"]([alone]), alone)

class SplitFolderTests(unittest.TestCase):
    def test_season_folders_of_the_same_pack(self):
        names = ["The Legend of Korra COMPLETE S01 MULTi 1080p", "The Legend of Korra COMPLETE S02 MULTi 1080p",
                 "The Legend of Korra S02 1080p NOGRP", "Korra COMPLETE S01 MULTi 1080p"]
        found = recovery["split_folders"]("/d/The Legend of Korra COMPLETE S01-S04 MULTi 1080p", lambda parent: names)
        self.assertEqual([os.path.basename(f) for f in found], names[:2])


if __name__ == "__main__":
    unittest.main()
