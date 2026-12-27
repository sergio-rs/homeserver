"""The agent gateway only allows safe, budgeted actions; the runner wakes Claude only for new problems."""
import io
import json
import os
import re
import runpy
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/arr-recovery"))
recovery = runpy.run_path(str(ROOT / "services/arr-recovery/app.py"))
agent = runpy.run_path(str(ROOT / "services/arr-recovery/agent.py"))
runner = runpy.run_path(str(ROOT / "services/arr-agent/runner.py"))

NOW = 1_800_000_000
HOUR = 3600


def iso(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


class FakeArr:
    """Records every call; answers from a table keyed by (app, path prefix)."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, app, path, body=None, method=None):
        self.calls.append((app, path, body, method))
        for (a, prefix), value in self.answers.items():
            if a == app and path.startswith(prefix):
                return value(path, body) if callable(value) else value
        return {"id": 99} if body is not None or method else {"records": []}

    def writes(self):
        return [c for c in self.calls if c[2] is not None or c[3]]


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = recovery["State"](Path(self.tmp.name) / "recovery.json")
        env = patch.dict(os.environ, {"RADARR_API_KEY": "r" * 32, "SONARR_API_KEY": "s" * 32})
        env.start()
        self.addCleanup(env.stop)

    def make(self, answers):
        # Out already, unless a test says otherwise; a test's own answers come first.
        released = {("radarr", "movie/"): {"title": "Movie", "isAvailable": True},
                    ("sonarr", "episode/"): {"airDateUtc": iso(NOW - 30 * 86400)},
                    ("sonarr", "episode?"): [{"airDateUtc": iso(NOW - 30 * 86400)}]}
        arr = FakeArr({**answers, **{k: v for k, v in released.items() if k not in answers}})
        return arr, agent["Agent"](self.state, call=arr, clock=lambda: NOW)

    def test_problems_wait_for_grace_and_flag_stuck_blocked_and_exhausted(self):
        queue = {"records": [
            {"id": 1, "title": "fresh", "status": "downloading", "added": iso(NOW - 600), "movieId": 1},
            {"id": 2, "title": "slow", "status": "downloading", "added": iso(NOW - 7 * HOUR), "movieId": 2},
            {"id": 3, "title": "blocked", "status": "completed", "trackedDownloadState": "importBlocked",
             "added": iso(NOW - 2 * HOUR), "movieId": 3, "downloadId": "D3",
             "statusMessages": [{"title": "x.mkv", "messages": ["Unable to parse file"]}]},
            {"id": 4, "title": "fine", "status": "downloading", "added": iso(NOW - 2 * HOUR), "movieId": 4}]}
        health = [{"source": "IndexerLongTermStatusCheck", "type": "warning", "message": "An indexer down"},
                  {"source": "DownloadClientCheck", "type": "warning", "message": "Decypharr unavailable"}]
        self.state.data["jobs"] = {"radarr:7": {"attempts": 6, "label": "Missing (2020)"},
                                   "radarr:8": {"attempts": 2, "label": "Still trying"}}
        arr = FakeArr({("radarr", "queue"): queue, ("radarr", "health"): health,
                       ("sonarr", "queue"): {"records": []}, ("sonarr", "health"): []})
        with patch("time.time", return_value=NOW):
            found = agent["problems"](self.state, now=NOW, call=arr)
        labels = {p["label"]: p for p in found}
        self.assertEqual(set(labels), {"slow", "blocked", "Decypharr unavailable", "Missing (2020)"})
        self.assertEqual(labels["slow"]["reason"], "stuck downloading")
        self.assertEqual(labels["blocked"]["key"], "radarr:queue:D3")
        self.assertIn("Unable to parse file", labels["blocked"]["messages"])
        self.assertEqual(labels["Missing (2020)"]["movieId"], 7)
        self.assertEqual(arr.writes(), [])

    def test_a_stuck_pack_is_one_problem(self):
        def episode(ident, season):
            return {"id": ident, "title": "Show S01-S02", "status": "completed", "downloadId": "PACK",
                    "trackedDownloadState": "importBlocked", "added": iso(NOW - 2 * HOUR),
                    "seriesId": 5, "episodeId": ident, "seasonNumber": season}
        queue = {"records": [episode(1, 1), episode(2, 1), episode(3, 2)]}
        arr = FakeArr({("sonarr", "queue"): queue, ("sonarr", "health"): [],
                       ("radarr", "queue"): {"records": []}, ("radarr", "health"): []})
        found = agent["problems"](self.state, now=NOW, call=arr)
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["key"], found[0]["episodes"], found[0]["seriesId"]), ("sonarr:queue:PACK", 3, 5))
        self.assertIsNone(found[0]["episodeId"])
        self.assertIsNone(found[0]["seasonNumber"])

    def test_grab_only_a_release_listed_recently_with_its_indexer(self):
        releases = [{"guid": "g1", "indexerId": 5, "title": "Movie.2160p", "approved": False,
                     "rejections": ["size"], "quality": {"quality": {"name": "WEB-2160p"}}}]
        arr, gate = self.make({("radarr", "release?"): releases})
        with self.assertRaises(agent["Refused"]):
            gate.grab("radarr", "g1", 5)
        listed = gate.search_releases("radarr", movie_id=3)
        self.assertEqual(listed[0]["rejections"], ["size"])
        with self.assertRaises(agent["Refused"]):
            gate.grab("radarr", "g1", 6)
        with self.assertRaises(agent["Refused"]):
            gate.grab("sonarr", "g1", 5)
        gate.grab("radarr", "g1", 5)
        self.assertEqual(arr.writes(), [("radarr", "release", {"guid": "g1", "indexerId": 5}, None)])
        gate.clock = lambda: NOW + 2 * HOUR
        with self.assertRaises(agent["Refused"]):
            gate.grab("radarr", "g1", 5)

    def test_requeue_needs_a_problem_download_and_blocklists_it(self):
        queue = {"records": [
            {"id": 1, "status": "downloading", "added": iso(NOW - 2 * HOUR), "downloadId": "OK"},
            {"id": 2, "status": "downloading", "added": iso(NOW - 8 * HOUR), "downloadId": "STUCK", "title": "x"}]}
        arr, gate = self.make({("radarr", "queue?"): queue})
        with self.assertRaises(agent["Refused"]):
            gate.requeue("radarr", 1)
        with self.assertRaises(agent["Refused"]):
            gate.requeue("radarr", 3)
        gate.requeue("radarr", 2)
        self.assertEqual(arr.writes(), [("radarr", "queue/2?removeFromClient=true&blocklist=true&skipRedownload=false",
                                         None, "DELETE")])

    def test_import_only_proposed_videos_to_the_grabbed_item(self):
        queue = {"records": [{"id": 1, "status": "completed", "downloadId": "D", "movieId": 3,
                              "added": iso(NOW - 2 * HOUR)}]}
        proposals = [{"path": "/dl/D/movie.mkv", "quality": {"q": 1}, "languages": [{"name": "Spanish"}]},
                     {"path": "/dl/D/sample.txt"}]
        arr, gate = self.make({("radarr", "queue?"): queue, ("radarr", "manualimport"): proposals,
                               ("radarr", "history?"): {"records": [{"quality": {"g": 1}, "languages": []}]}})
        for files in ([{"path": "/etc/passwd", "movieId": 3}], [{"path": "/dl/D/sample.txt", "movieId": 3}],
                      [{"path": "/dl/D/movie.mkv", "movieId": 4}], []):
            with self.assertRaises(agent["Refused"]):
                gate.import_files("radarr", 1, files)
        self.assertEqual(arr.writes(), [])
        gate.import_files("radarr", 1, [{"path": "/dl/D/movie.mkv", "movieId": 3}])
        (_, path, body, _), = arr.writes()
        self.assertEqual(body["name"], "ManualImport")
        self.assertEqual(body["files"][0]["movieId"], 3)
        self.assertEqual(body["files"][0]["quality"], {"q": 1})

    def test_sonarr_import_rejects_episodes_of_another_series(self):
        queue = {"records": [{"id": 1, "status": "completed", "downloadId": "D", "seriesId": 10,
                              "added": iso(NOW - 2 * HOUR)}]}
        arr, gate = self.make({("sonarr", "queue?"): queue,
                               ("sonarr", "manualimport"): [{"path": "/dl/D/e1.mkv", "releaseType": "seasonPack"}],
                               ("sonarr", "episode?seriesId=10"): [{"id": 100}, {"id": 101}]})
        with self.assertRaises(agent["Refused"]):
            gate.import_files("sonarr", 1, [{"path": "/dl/D/e1.mkv", "episodeIds": [555]}])
        gate.import_files("sonarr", 1, [{"path": "/dl/D/e1.mkv", "episodeIds": [100]}])
        body = arr.writes()[0][2]
        self.assertEqual(body["files"][0]["seriesId"], 10)
        self.assertEqual(body["files"][0]["releaseType"], "seasonPack")

    def test_actions_are_budgeted_per_item_and_survive_restart(self):
        arr, gate = self.make({})
        for _ in range(agent["MAX_ACTIONS_PER_ITEM"]):
            gate.search("radarr", movie_id=1)
        with self.assertRaises(agent["Refused"]):
            gate.search("radarr", movie_id=1)
        gate.search("radarr", movie_id=2)
        restarted = agent["Agent"](recovery["State"](self.state.path), call=arr, clock=lambda: NOW)
        with self.assertRaises(agent["Refused"]):
            restarted.search("radarr", movie_id=1)
        tomorrow = agent["Agent"](self.state, call=arr, clock=lambda: NOW + 25 * HOUR)
        tomorrow.search("radarr", movie_id=1)

    def test_route_turns_refusals_into_403_and_unknown_apps_are_refused(self):
        arr, gate = self.make({})
        with patch.dict(os.environ, {"AGENT_MODE": "act"}):
            status, payload = agent["route"](gate, "POST", "/agent/grab", "", {"app": "radarr", "guid": "x", "indexerId": 1})
        self.assertEqual(status, 403)
        self.assertIn("listed", payload["error"])
        status, _ = agent["route"](gate, "GET", "/agent/item", "app=lidarr&movieId=1", {})
        self.assertEqual(status, 403)
        status, _ = agent["route"](gate, "DELETE", "/agent/problems", "", {})
        self.assertEqual(status, 404)
        self.assertEqual(arr.writes(), [])

    def read_only_gate(self):
        queue = {"records": [{"id": 2, "status": "downloading", "added": iso(NOW - 8 * HOUR),
                              "downloadId": "STUCK", "title": "[Grp] Show.S06.1080p.WEB-DL", "seriesId": 5}]}
        releases = [{"guid": "g1", "indexerId": 5, "title": "Always.Sunny.S06.1080p.WEB.x264", "approved": True}]
        return self.make({("sonarr", "queue?"): queue, ("sonarr", "release?"): releases,
                          ("sonarr", "episode/7"): {"seriesId": 5, "seasonNumber": 17, "episodeNumber": 43,
                                                    "airDateUtc": iso(NOW - 86400)},
                          ("sonarr", "series/5"): {"title": "Bleach"}})

    def test_read_only_mode_turns_actions_into_suggestions(self):
        arr, gate = self.read_only_gate()
        for env in ({}, {"AGENT_MODE": "read-only"}, {"AGENT_MODE": "anything else"}):
            with patch.dict(os.environ, env, clear=True):
                gate.search_releases("sonarr", series_id=5, season=6)
                said = [agent["route"](gate, "POST", path, "", body) for path, body in (
                    ("/agent/grab", {"app": "sonarr", "guid": "g1", "indexerId": 5}),
                    ("/agent/search", {"app": "sonarr", "episodeIds": [7]}),
                    ("/agent/requeue", {"app": "sonarr", "queueId": 2}))]
                self.assertEqual([s for s, _ in said], [200] * 3, env)
                self.assertEqual([p["suggested"] for _, p in said],
                                 ["Grab Always Sunny S06", "Search Bleach S17E43", "Re-queue Show S06"])
        self.assertEqual(arr.writes(), [])
        # Asking again doesn't add a second button; checks still apply.
        self.assertEqual(len(gate.suggestions_since(0)), 3)
        with patch.dict(os.environ, {}, clear=True):
            status, payload = agent["route"](gate, "POST", "/agent/grab", "", {"app": "sonarr", "guid": "nope", "indexerId": 5})
        self.assertEqual(status, 403)
        with patch.dict(os.environ, {}, clear=True), patch.object(gate, "item", return_value={"id": 1}):
            self.assertEqual(agent["route"](gate, "GET", "/agent/item", "app=radarr&movieId=1", {}), (200, {"id": 1}))
        with patch.dict(os.environ, {"AGENT_MODE": "act"}), patch.object(gate, "search", return_value={"ok": 1}):
            self.assertEqual(agent["route"](gate, "POST", "/agent/search", "", {"app": "radarr", "movieId": 1}), (200, {"ok": 1}))

    def test_a_tap_carries_out_a_suggestion_once(self):
        arr, gate = self.read_only_gate()
        with patch.dict(os.environ, {}, clear=True):
            gate.search_releases("sonarr", series_id=5, season=6)
            agent["route"](gate, "POST", "/agent/grab", "", {"app": "sonarr", "guid": "g1", "indexerId": 5})
            agent["route"](gate, "POST", "/agent/requeue", "", {"app": "sonarr", "queueId": 2})
        (grab, _), (requeue, _) = gate.suggestions_since(0)
        self.assertIsNone(gate.approve("made-up"))
        # Hours later: the grab lists the releases again (the *arr has forgotten them), then grabs.
        gate.clock = lambda: NOW + 5 * HOUR
        self.assertEqual(gate.approve(grab), ("Done: Grab Always Sunny S06", "Approved from the phone."))
        self.assertEqual(arr.writes(), [("sonarr", "release", {"guid": "g1", "indexerId": 5}, None)])
        self.assertIsNone(gate.approve(grab))
        self.assertEqual(len(arr.writes()), 1)
        restarted = agent["Agent"](recovery["State"](self.state.path), call=arr, clock=lambda: NOW + 25 * HOUR)
        self.assertEqual(restarted.approve(requeue)[0], "Expired: Re-queue Show S06")
        self.assertEqual(len(arr.writes()), 1)

    def test_a_tap_reports_when_the_step_no_longer_applies(self):
        arr, gate = self.read_only_gate()
        with patch.dict(os.environ, {}, clear=True):
            gate.search_releases("sonarr", series_id=5, season=6)
            agent["route"](gate, "POST", "/agent/grab", "", {"app": "sonarr", "guid": "g1", "indexerId": 5})
        (code, _), = gate.suggestions_since(0)
        arr.answers[("sonarr", "release?")] = []
        title, message = gate.approve(code)
        self.assertEqual(title, "Not done: Grab Always Sunny S06")
        self.assertIn("isn't offered any more", message)
        self.assertEqual(arr.writes(), [])

    def test_a_refused_grab_says_which_debrid_refused_it(self):
        arr, gate = self.read_only_gate()
        with patch.dict(os.environ, {}, clear=True):
            gate.search_releases("sonarr", series_id=5, season=6)
            agent["route"](gate, "POST", "/agent/grab", "", {"app": "sonarr", "guid": "g1", "indexerId": 5})
        (code, _), = gate.suggestions_since(0)
        # What Sonarr answers: Decypharr's refusal inside "couldn't reach qBittorrent".
        decypharr = json.dumps({"error": "failed to process torrent: failed to submit torrent to debrid: failed to "
                                         "process torrent: torbox API error: Status: 404\nrealdebrid API error: Status: 500",
                                "code": "provider_error"}, indent=2)
        sonarr = json.dumps({"message": "Failed to connect to qBittorrent, check your settings.",
                             "description": "DownloadClientException: Failed to connect to qBittorrent\n ---> HttpException: "
                                            f"HTTP request failed: [502:BadGateway]\n{decypharr}"}).encode()

        def refuse(body):
            def answer(path, sent):
                if sent is None:
                    return [{"guid": "g1", "indexerId": 5, "title": "Always.Sunny.S06.1080p.WEB.x264", "approved": True}]
                raise urllib.error.HTTPError("http://sonarr:8989/api/v3/release", 500, "Internal Server Error", {}, io.BytesIO(body))
            return answer
        arr.answers = {("sonarr", "release"): refuse(sonarr), **arr.answers}
        title, message = gate.approve(code)
        self.assertEqual(title, "Not done: Grab Always Sunny S06")
        self.assertEqual(message, "Refused by TorBox 404 and Real-Debrid 500: probably not cached any more. "
                                  "The next check looks again.")
        # Any other error keeps the plain status.
        gate.state.data["suggestions"][code]["done"] = 0
        arr.answers[("sonarr", "release")] = refuse(b'{"message": "Database is locked"}')
        self.assertEqual(gate.approve(code)[1], "500 from the *arr.")

    def test_report_buttons_post_their_codes_to_the_approvals_topic(self):
        with patch.dict(os.environ, {"TS_TAILNET": "tail.ts.net"}):
            few = agent["buttons"]([("a", "Grab X"), ("b", "Re-queue Y")])
            many = agent["buttons"]([(c, c.upper()) for c in "abcde"])
        self.assertEqual(few[0], {"action": "http", "label": "Grab X", "url": "https://ntfy.tail.ts.net/homeserver-approve",
                                  "method": "POST", "body": "a", "clear": True})
        self.assertEqual([(b["label"], b["body"]) for b in many], [("A", "a"), ("B", "b"), ("Also the other 3", "c d e")])

    def test_notify_adds_buttons_only_for_the_runs_suggestions(self):
        arr, gate = self.read_only_gate()
        with patch.dict(os.environ, {}, clear=True):
            agent["route"](gate, "POST", "/agent/requeue", "", {"app": "sonarr", "queueId": 2})
        sent = []
        def urlopen(request, timeout):
            sent.append(json.loads(request.data))
            return type("R", (), {"close": lambda self: None})()
        with patch.dict(os.environ, {"NTFY_URL": "http://ntfy:8080", "TS_TAILNET": "tail.ts.net"}), \
                patch("urllib.request.urlopen", urlopen):
            agent["route"](gate, "POST", "/agent/notify", "", {"title": "t", "suggestions_since": NOW})
            agent["route"](gate, "POST", "/agent/notify", "", {"title": "t", "suggestions_since": NOW + 1})
            agent["route"](gate, "POST", "/agent/notify", "", {"title": "t"})
        self.assertEqual([b["label"] for b in sent[0]["actions"]], ["Re-queue Show S06"])
        self.assertNotIn("actions", sent[1])
        self.assertNotIn("actions", sent[2])

    def test_listen_follows_the_approvals_topic_from_its_last_message(self):
        arr, gate = self.read_only_gate()
        with patch.dict(os.environ, {}, clear=True):
            agent["route"](gate, "POST", "/agent/requeue", "", {"app": "sonarr", "queueId": 2})
        (code, _), = gate.suggestions_since(0)
        lines = [{"event": "open", "id": "o1"}, {"event": "message", "id": "m1", "message": f"{code} junk"},
                 {"event": "keepalive", "id": "k1"}]
        opened, sent = [], []
        class Stream(list):
            def __enter__(self): return self
            def __exit__(self, *a): return False
        def urlopen(request, timeout):
            if isinstance(request, str):
                opened.append(request)
                return Stream(json.dumps(line).encode() + b"\n" for line in lines)
            sent.append(json.loads(request.data))
            return type("R", (), {"close": lambda self: None})()
        class Stop(Exception):
            pass
        def sleep(seconds):
            if len(opened) == 2:
                raise Stop
        with patch.dict(os.environ, {"NTFY_URL": "http://ntfy:8080"}), patch("urllib.request.urlopen", urlopen), \
                patch("time.sleep", sleep), self.assertRaises(Stop):
            agent["listen"](gate)
        self.assertEqual(opened, ["http://ntfy:8080/homeserver-approve/json?since=1h",
                                  "http://ntfy:8080/homeserver-approve/json?since=m1"])
        # Replayed or not, the tap is carried out once.
        self.assertEqual([m["title"] for m in sent], ["Done: Re-queue Show S06"])
        self.assertEqual(sent[0]["topic"], "homeserver-agents")
        self.assertEqual(len(arr.writes()), 1)

    def test_nothing_is_searched_or_grabbed_before_its_release(self):
        arr, gate = self.make({
            ("radarr", "movie/248"): {"title": "The Odyssey", "isAvailable": False,
                                      "digitalRelease": "2026-11-17T00:00:00Z", "physicalRelease": "2026-11-17T00:00:00Z"},
            ("radarr", "release?"): [{"guid": "asylum", "indexerId": 5, "title": "La Odisea (2026) (The Asylum)"}],
            ("sonarr", "episode/8"): {"airDateUtc": iso(NOW + 86400)},
            ("sonarr", "episode?seriesId=5&seasonNumber=3"): [{"airDateUtc": iso(NOW + 86400)}, {"airDateUtc": None}]})
        gate.search_releases("radarr", movie_id=248)
        for path, body in (("/agent/search", {"app": "radarr", "movieId": 248}),
                           ("/agent/grab", {"app": "radarr", "guid": "asylum", "indexerId": 5}),
                           ("/agent/search", {"app": "sonarr", "episodeIds": [8]}),
                           ("/agent/search", {"app": "sonarr", "seriesId": 5, "seasonNumber": 3})):
            for env in ({}, {"AGENT_MODE": "act"}):
                with patch.dict(os.environ, env, clear=True):
                    status, payload = agent["route"](gate, "POST", path, "", body)
                self.assertEqual(status, 403, (path, body, env))
        _, payload = agent["route"](gate, "POST", "/agent/search", "", {"app": "radarr", "movieId": 248})
        self.assertIn("The Odyssey isn't released yet (out 2026-11-17)", payload["error"])
        self.assertEqual(arr.writes(), [])
        self.assertEqual(gate.suggestions_since(0), [])

    def test_a_suggestion_tapped_before_release_is_still_refused(self):
        arr, gate = self.make({})
        with patch.dict(os.environ, {}, clear=True):
            agent["route"](gate, "POST", "/agent/search", "", {"app": "radarr", "movieId": 1})
        (code, _), = gate.suggestions_since(0)
        # Say the dates moved: the tap checks again.
        arr.answers[("radarr", "movie/")] = {"title": "Movie", "isAvailable": False}
        title, message = gate.approve(code)
        self.assertTrue(title.startswith("Not done"))
        self.assertIn("isn't released yet", message)
        self.assertEqual(arr.writes(), [])

    def test_reports_go_to_agents_while_read_only_then_problems_or_the_log(self):
        self.assertEqual([runner["report_group"](s, "read-only") for s in ("fixed", "partial", "needs-you")], ["agents"] * 3)
        self.assertEqual([runner["report_group"](s, "act") for s in ("fixed", "partial", "needs-you")],
                         ["log", "todo", "todo"])
        sent = []
        class Response:
            def close(self):
                pass
        with patch.object(runner["urllib"].request, "urlopen", lambda req, timeout: sent.append(json.loads(req.data)) or Response()):
            runner["notify"]("5 episodes need you", "…", "needs-you", group="agents", suggestions_since=NOW)
            runner["notify"]("Bleach fixed", "…", "fixed", group="log")
            runner["notify"]("2 downloads need you", "…", "needs-you")
        self.assertEqual([(m["group"], m["priority"]) for m in sent], [("agents", 3), ("log", 3), ("todo", 4)])
        self.assertEqual([m.get("suggestions_since") for m in sent], [NOW, None, None])

    def test_the_report_file_keeps_the_agents_report(self):
        text = runner["report_file_text"]("2026-10-25_1304", [{"key": "k", "label": "Bleach S17E43"}],
                                          {"result": "TITLE: 5 episodes need you\nSTATUS: needs-you", "total_cost_usd": 0.2}, 86.4)
        self.assertIn("TITLE: 5 episodes need you", text)
        self.assertNotIn("{report}", text)
        self.assertIn("86s, cost $0.20", text)
        self.assertIn("Bleach S17E43", text)


class RunnerTests(unittest.TestCase):
    def test_only_unseen_or_stale_problems_wake_the_agent(self):
        state = runner["State"](Path(tempfile.mkdtemp()) / "agent.json")
        state.data["seen"] = {"a": NOW - HOUR, "b": NOW - 13 * HOUR, "gone": NOW}
        fresh = runner["new_problems"](state, [{"key": "a"}, {"key": "b"}, {"key": "c"}], NOW)
        self.assertEqual([p["key"] for p in fresh], ["b", "c"])
        self.assertNotIn("gone", state.data["seen"])

    def test_problems_read_as_titles_grouped_by_what_happened(self):
        queue = lambda label, reason="importPending": {"kind": "queue", "app": "sonarr", "reason": reason, "label": label}
        problems = [{"kind": "health", "app": "sonarr", "reason": "error", "label": "Unable to communicate with Decypharr."}]
        problems += [queue(f"[ToonsHub] Mob Psycho 100 - S03E0{n} (WEB 1920x1080 x264 AAC)") for n in range(1, 8)]
        problems += [queue("Parks.And.Recreation.S01-S07.COMPLETE.1080p.BluRay.REMUX", "importBlocked")] * 2
        title, message, app = runner["summary"](problems)
        self.assertEqual((title, app), ("9 downloads need you", "sonarr"))
        self.assertEqual(message.splitlines(), [
            "**Sonarr says:**", "- Unable to communicate with Decypharr.",
            "**Downloaded, waiting to import:**", *[f"- Mob Psycho 100 - S03E0{n}" for n in range(1, 6)], "- and 2 more",
            "**Downloaded, but can't import by itself:**", "- Parks And Recreation S01-S07",
            "Tap to open the queue."])

    def test_one_problem_reads_as_its_own_title(self):
        title, message, app = runner["summary"]([{"kind": "missing", "app": "sonarr", "label": "Bleach S17E43"}])
        self.assertEqual(title, "Bleach S17E43: nothing usable found after several searches")
        title, _, _ = runner["summary"]([{"kind": "health", "app": "radarr", "label": "Indexers unavailable"}])
        self.assertEqual(title, "Radarr says: Indexers unavailable")

    def test_each_problem_is_told_once_then_reminded_once_a_day(self):
        state = runner["State"](Path(tempfile.mkdtemp()) / "agent.json")
        a = {"key": "a", "kind": "missing", "app": "sonarr", "label": "Bleach S17E43"}
        b = {"key": "b", "kind": "missing", "app": "radarr", "label": "Alien"}
        announce = runner["announce"]
        self.assertEqual(announce(state, [a], NOW)[0], "Bleach S17E43: nothing usable found after several searches")
        self.assertIsNone(announce(state, [a], NOW + 2 * HOUR))  # the sweep two hours later
        title, _, app = announce(state, [a, b], NOW + 4 * HOUR)
        self.assertEqual((title, app), ("Alien: nothing usable found after several searches", "radarr"))  # only the new one
        self.assertIsNone(announce(state, [a, b], NOW + 20 * HOUR))
        title, _, app = announce(state, [a, b], NOW + 29 * HOUR)
        self.assertEqual((title, app), ("Still waiting: 2 downloads: nothing usable found after several searches", None))
        self.assertIsNone(announce(state, [a, b], NOW + 30 * HOUR))
        self.assertIsNone(announce(state, [], NOW + 31 * HOUR))
        self.assertIsNotNone(announce(state, [a], NOW + 32 * HOUR))  # gone and back: new again

    def test_daily_run_limit(self):
        state = runner["State"](Path(tempfile.mkdtemp()) / "agent.json")
        state.data["runs"] = [NOW - 25 * HOUR] + [NOW - HOUR] * runner["MAX_RUNS_PER_DAY"]
        self.assertEqual(runner["runs_left"](state, NOW), 0)
        self.assertEqual(len(state.data["runs"]), runner["MAX_RUNS_PER_DAY"])

    def test_claude_is_held_to_the_arr_tool_and_takes_the_model(self):
        argv = runner["agent_command"]("claude", "", "fix it", "/tmp/r")
        self.assertEqual(argv[argv.index("--model") + 1], "sonnet")
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(argv[argv.index("--allowedTools") + 1], "Bash(arr *)")
        argv = runner["agent_command"]("claude", "opus", "fix it", "/tmp/r")
        self.assertEqual(argv[argv.index("--model") + 1], "opus")

    def test_codex_runs_in_the_workspace_and_writes_the_report_file(self):
        argv = runner["agent_command"]("codex", "", "fix it", "/tmp/r")
        self.assertEqual(argv[:3], ["codex", "exec", "fix it"])
        self.assertNotIn("-m", argv)
        self.assertEqual(argv[argv.index("-o") + 1], "/tmp/r")
        self.assertEqual(argv[argv.index("-C") + 1], str(runner["WORKSPACE"]))
        argv = runner["agent_command"]("codex", "gpt-x", "fix it", "/tmp/r")
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-x")
        with self.assertRaises(ValueError):
            runner["agent_command"]("gemini", "", "fix it", "/tmp/r")

    def test_login_detection_per_provider(self):
        home = Path(tempfile.mkdtemp())
        with patch.dict(os.environ, {"CLAUDE_CODE_OAUTH_TOKEN": "", "OPENAI_API_KEY": ""}):
            self.assertFalse(runner["logged_in"]("claude", home))
            self.assertFalse(runner["logged_in"]("codex", home))
            (home / ".codex").mkdir()
            (home / ".codex/auth.json").write_text("{}")
            self.assertTrue(runner["logged_in"]("codex", home))
        with patch.dict(os.environ, {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-x"}):
            self.assertTrue(runner["logged_in"]("claude", home))

    def test_the_playbook_has_the_households_language_policy(self):
        def load(code):
            with patch.dict(os.environ, {"MEDIA_LANGUAGE": code}):
                return runpy.run_path(str(ROOT / "services/arr-agent/runner.py"))
        spanish, german = load("es")["playbook"](), load("de")["playbook"]()
        self.assertIn("- **Language policy:** Castilian Spanish audio first (even over 4K)", spanish)
        self.assertIn("Never grab Latino-only audio, a different show/sequel, a\n", spanish)
        self.assertIn("audio in the household's language (the language tag `de`) first", german)
        self.assertIn("Never grab a different show/sequel, a\n", german)
        for text in (spanish, german, runner["playbook"]()):
            self.assertNotIn("{{", text)
        for word in ("Castilian", "Latino", "Spanish"):
            self.assertNotIn(word, german)
            self.assertNotIn(word, runner["playbook"]())  # English when MEDIA_LANGUAGE is unset

    def test_original_audio_households_are_never_pushed_a_dub(self):
        with patch.dict(os.environ, {"MEDIA_LANGUAGE": "es", "MEDIA_AUDIO": "original"}):
            text = runpy.run_path(str(ROOT / "services/arr-agent/runner.py"))["playbook"]()
        self.assertIn("- **Language policy:** original audio first; a dub is never better than the original.", text)
        self.assertIn("(the language tag `es`)", text)
        self.assertNotIn("Latino", text)

    def playbooks(self):
        def load(**env):
            with patch.dict(os.environ, env):
                return runpy.run_path(str(ROOT / "services/arr-agent/runner.py"))["playbook"]()
        return {"es": load(MEDIA_LANGUAGE="es"), "de": load(MEDIA_LANGUAGE="de"), "unset": runner["playbook"](),
                "es, original audio": load(MEDIA_LANGUAGE="es", MEDIA_AUDIO="original")}

    @staticmethod
    def grab_failures(text):
        """The rows of the playbook's "When a grab fails" table: (the literal words to find, what to do)."""
        section = text.split("### When a grab fails\n", 1)[1].split("\n## ", 1)[0]
        rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in section.splitlines() if line.startswith("|")]
        return [(re.findall(r"`([^`]+)`", signal), do) for signal, _means, do in rows[2:]]

    def test_the_playbook_says_what_to_do_on_every_refusal_a_grab_can_answer(self):
        # The signals are arr-recovery's own constants: one added or reworded there fails here until
        # the playbook covers it.
        for household, text in self.playbooks().items():
            rows = self.grab_failures(text)
            spanish = household == "es"
            own = [recovery["REFUSED_BEFORE"]] + [recovery["REFUSED_DUB"]] * spanish
            for words, find in ([(marker, lambda w, m=marker: m in w.lower()) for marker in recovery["REAL_DEBRID_REFUSAL"]]
                                + [(reply.decode(), lambda w, r=reply.decode(): w == r) for reply in own]):
                do = [do for signals, do in rows if any(find(s) for s in signals)]
                self.assertEqual(len(do), 1, f"{household}: {words}")
                self.assertRegex(do[0], r"`arr grab`|[Rr]eport", f"{household}: {words}")
            # The Spanish dub guard runs only for a Spanish household, so only its playbook names it.
            self.assertEqual(recovery["REFUSED_DUB"].decode() in text, spanish, household)
            self.assertNotIn("{{", text)
            self.assertEqual(rows[-1][0], [], "the last row is for anything else")

    def test_the_agent_can_find_the_playbooks_words_in_a_refused_grabs_answer(self):
        # What the agent reads: the gateway's 502 with the first 500 characters of Sonarr's error, which
        # wraps the download client's answer (Decypharr's, or arr-recovery's own).
        decypharr = json.dumps({"error": "failed to process torrent: failed to submit torrent to debrid: failed to "
                                         "process torrent: torbox API error: Status: 404\nrealdebrid API error: Status: 451",
                                "code": "provider_error"}, indent=2)
        self.assertEqual(recovery["failure_kind"](502, decypharr.encode(), fallback=False), "permanent")
        rows = self.grab_failures(self.playbooks()["es"])
        for answer in (decypharr, recovery["REFUSED_BEFORE"].decode(), recovery["REFUSED_DUB"].decode()):
            sonarr = json.dumps({"message": "Failed to connect to qBittorrent, check your settings.",
                                 "description": "DownloadClientException: Failed to connect to qBittorrent\n ---> "
                                                f"HttpException: HTTP request failed: [502:BadGateway]\n{answer}"}).encode()

            def call(app, path, body=None, method=None):
                if path == "release" and body:
                    raise urllib.error.HTTPError("http://sonarr", 500, "Internal Server Error", {}, io.BytesIO(sonarr))
                return ([{"guid": "g1", "indexerId": 5, "title": "Show S06"}] if path.startswith("release")
                        else [{"airDateUtc": iso(NOW - 30 * 86400)}] if path.startswith("episode?") else {})
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            state = recovery["State"](Path(tmp.name) / "recovery.json")
            gate = agent["Agent"](state, call=call, clock=lambda: NOW)
            with patch.dict(os.environ, {"AGENT_MODE": "act"}):
                gate.search_releases("sonarr", series_id=5, season=6)
                status, out = agent["route"](gate, "POST", "/agent/grab", "", {"app": "sonarr", "guid": "g1", "indexerId": 5})
            self.assertEqual(status, 502)
            # The detail is JSON inside JSON; the agent reads it as text, so the row's words must be there as written.
            found = [do for signals, do in rows if any(s in out["detail"] for s in signals)]
            self.assertEqual(len(found), 1, out["detail"])
        self.assertIn("answers `502` with the *arr's error in\n`detail`", self.playbooks()["es"])

    def test_the_playbook_names_a_refusal_by_what_the_answer_says(self):
        # Outside the literal words to match, a refusal is described by what the server does with it.
        for text in self.playbooks().values():
            prose = re.sub(r"`[^`]*`", "", text).lower()
            for word in ("infring", "451", "illegal", "pirat", "copyright"):
                self.assertNotIn(word, prose)

    def test_the_agent_works_in_a_folder_with_the_filled_in_playbook(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"AGENT_WORKSPACE": tmp + "/w", "MEDIA_LANGUAGE": "es"}):
            spanish = runpy.run_path(str(ROOT / "services/arr-agent/runner.py"))
            spanish["write_workspace"]()
            self.assertEqual((Path(tmp) / "w/AGENTS.md").read_text(), spanish["playbook"]())
            self.assertEqual((Path(tmp) / "w/CLAUDE.md").read_text().strip(), "@AGENTS.md")

    def test_report_header_is_parsed_for_the_notification(self):
        title, status, body = runner["parse_report"](
            "```\nTITLE: Interstellar fixed\nSTATUS: fixed\n- Interstellar: stuck → re-queued\n```")
        self.assertEqual((title, status), ("Interstellar fixed", "fixed"))
        self.assertEqual(body, "- Interstellar: stuck → re-queued")
        self.assertEqual(runner["parse_report"]("")[1], "needs-you")

    def test_the_alert_door_refuses_a_content_length_that_is_no_count(self):
        woken = threading.Event()
        server = ThreadingHTTPServer(("127.0.0.1", 0), runner["handler"](SimpleNamespace(wake=woken)))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for length, status in (("-1", b"400"), ("ten", b"400"), ("0", b"204")):
                with self.subTest(length=length), socket.create_connection(("127.0.0.1", server.server_port), 5) as client:
                    client.sendall(f"POST /alert HTTP/1.1\r\nHost: x\r\nContent-Length: {length}\r\n\r\n".encode())
                    self.assertEqual(client.recv(64).split()[1], status)  # the client never hangs up
            self.assertTrue(woken.is_set())
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
