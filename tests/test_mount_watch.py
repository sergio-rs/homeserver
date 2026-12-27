"""scripts/mount-watch.py: restart the readers of the debrid mount when Decypharr's restart leaves them
with the dead one, and only then."""
import errno
import http.client
import io
import json
import runpy
import shutil
import subprocess
import tempfile
import threading
import time
import types
import unittest
import unittest.mock
import urllib.error
from pathlib import Path

script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/mount-watch.py"))
plan, probe, readers, RETRY = script["plan"], script["probe"], script["readers"], script["RETRY"]
stranded = script["stranded"]
stale_source = script["stale_source"]
NOW = 1_800_000_000


def result(code, stderr=""):
    return subprocess.CompletedProcess([], code, "", stderr)


class StaleSourceTests(unittest.TestCase):
    def test_a_stopped_decypharr_with_a_dead_mount_left_behind(self):
        def inspect(state):
            return lambda *a, **k: subprocess.CompletedProcess([], 0, state + "\n", "")

        def dead(path):
            raise OSError(errno.ENOTCONN, "Transport endpoint is not connected")
        self.assertTrue(stale_source(inspect("exited"), dead))
        self.assertTrue(stale_source(inspect("running"), dead))  # restarted by Docker, without a mount
        self.assertFalse(stale_source(inspect("running"), lambda path: None))
        self.assertFalse(stale_source(inspect("restarting"), dead))
        self.assertFalse(stale_source(inspect("exited"), lambda path: None))  # nothing in the way: Docker restarts it


class CrashTests(unittest.TestCase):
    STAT = "123 (decypharr) {} 1 2 3"

    def inspect(self, *a, **k):
        return subprocess.CompletedProcess([], 0, "123\n", "")

    def test_a_zombie_main_process_is_a_crash_though_docker_says_up(self):
        crashed = script["crashed"]
        self.assertTrue(crashed(self.inspect, lambda path: self.STAT.format("Z")))
        self.assertFalse(crashed(self.inspect, lambda path: self.STAT.format("S")))

        def gone(path):
            raise FileNotFoundError(path)
        self.assertFalse(crashed(self.inspect, gone))

    def test_a_stuck_docker_is_not_a_crash(self):
        def hang(*a, **k):
            raise subprocess.TimeoutExpired("docker", 30)
        self.assertFalse(script["crashed"](hang, lambda path: self.STAT.format("Z")))

    def test_a_crashed_decypharr_counts_as_stale_without_touching_the_mount(self):
        def inspect(*a, **k):
            return subprocess.CompletedProcess([], 0, "running\n", "")

        def hangs(path):
            self.fail("stat on a crashed Decypharr's mount hangs")
        self.assertTrue(stale_source(inspect, hangs, zombie=lambda: True))

    def test_three_restarts_in_half_an_hour_want_a_person_once(self):
        crash_plan = script["crash_plan"]
        alerts, crashes = crash_plan([], NOW)
        self.assertEqual(alerts, [])
        _, crashes = crash_plan(crashes, NOW + 600)
        alerts, crashes = crash_plan(crashes, NOW + 1200)
        self.assertEqual([a["title"] for a in alerts], ["Decypharr keeps crashing"])
        self.assertEqual(crash_plan(crashes, NOW + 1500)[0], [])
        self.assertEqual(crash_plan([NOW - 3000, NOW - 2900], NOW)[0], [])


class RestartSourceTests(unittest.TestCase):
    def docker(self, statuses, start_hangs=False):
        """A run() that answers inspect with each status in turn, and logs the rest."""
        calls = []

        def run(command, **kwargs):
            if command[:2] == ["docker", "inspect"]:
                return subprocess.CompletedProcess([], 0, statuses.pop(0) + "\n", "")
            calls.append(command[1] if command[0] == "docker" else command[0])
            if start_hangs and command[1] == "start":
                raise subprocess.TimeoutExpired(command, 300)
            return subprocess.CompletedProcess([], 0, "", "")
        return run, calls

    def restart(self, run):
        aborted = []
        ok = script["restart_source"](run, lambda: "98", aborted.append, lambda seconds: None)
        return ok, aborted

    def test_a_clean_stop_is_unmounted_and_started(self):
        run, calls = self.docker(["exited", "running"])
        self.assertEqual(self.restart(run), (True, ["98"]))
        self.assertEqual(calls, ["stop", "fusermount3", "start"])

    def test_it_is_never_unmounted_while_it_runs(self):
        run, calls = self.docker(["running", "running"])
        self.assertEqual(self.restart(run), (False, ["98"]))
        self.assertEqual(calls, ["stop", "stop"])

    def test_a_zombie_stops_once_its_connection_is_aborted(self):
        run, calls = self.docker(["running", "exited", "running"])
        self.assertEqual(self.restart(run), (True, ["98", "98"]))
        self.assertEqual(calls, ["stop", "stop", "fusermount3", "start"])

    def test_a_start_that_hangs_is_reported_not_raised(self):
        run, calls = self.docker(["exited"], start_hangs=True)
        self.assertEqual(self.restart(run)[0], False)
        self.assertEqual(calls, ["stop", "fusermount3", "start"])

    def test_the_connection_comes_from_the_mount_table(self):
        table = ("24 1 0:22 / /sys rw - sysfs sysfs rw\n"
                 "99 24 0:87 / /srv/debrid rw,nosuid - fuse.decypharr decypharr rw\n"
                 "99 24 0:98 / /srv/debrid rw,nosuid - fuse.decypharr decypharr rw\n")
        self.assertEqual(script["fuse_connection"](lambda: table), "98")
        self.assertIsNone(script["fuse_connection"](lambda: "24 1 0:22 / /sys rw - sysfs sysfs rw\n"))


class KillerTests(unittest.TestCase):
    def test_a_read_that_crashes_decypharr_is_the_last_and_not_a_failed_file(self):
        reads = []

        def run(command, **kwargs):
            reads.append(command[-1])
            return subprocess.CompletedProcess(command, 0 if command[-1] == "good" else 1, b"x", b"Socket not connected")
        killers = []
        opened, failed = script["spot_check"](["good", "bad", "after"], run, zombie=lambda: True, killers=killers)
        self.assertEqual((opened, failed, killers, reads), (["good"], [], ["bad"], ["good", "bad"]))

    def test_a_read_that_hangs_on_a_crash_is_found_too(self):
        def run(command, **kwargs):
            raise subprocess.TimeoutExpired(command, 60)
        killers = []
        script["spot_check"](["bad"], run, zombie=lambda: True, killers=killers)
        self.assertEqual(killers, ["bad"])

    def test_a_download_loses_its_links_and_a_library_title_is_reported(self):
        dropped = []
        download = script["DOWNLOADS"] + "/sonarr/Pack S24/a.mkv"
        alerts, dead = script["killer_plan"]([download, "/srv/library/movies/Film/Film.mkv"], {}, NOW, dropped.append)
        self.assertEqual(dropped, [download])
        self.assertEqual(set(dead), {download, "/srv/library/movies/Film/Film.mkv"})
        self.assertEqual([a["title"] for a in alerts], ["Removed a download that crashed Decypharr",
                                                        "A library title crashes Decypharr"])

    def test_only_links_go_with_their_folder(self):
        folder = script["DOWNLOADS"] + "/sonarr/Pack S24"
        gone, removed = [], []
        script["drop_links"](folder + "/a.mkv",
                             walk=lambda path, topdown: [(folder + "/sub", [], ["b.mkv"]), (folder, ["sub"], ["a.mkv", "real.nfo"])],
                             islink=lambda path: not path.endswith(".nfo"), unlink=gone.append, rmdir=removed.append)
        self.assertEqual(gone, [folder + "/sub/b.mkv", folder + "/a.mkv"])
        self.assertEqual(removed, [folder + "/sub", folder])


class UnwaitedTests(unittest.TestCase):
    def test_it_answers_like_run_and_gives_up_on_time(self):
        result_ = script["unwaited"](["sh", "-c", "printf out; printf err >&2; exit 3"], capture_output=True, timeout=5)
        self.assertEqual((result_.returncode, result_.stdout, result_.stderr), (3, b"out", b"err"))
        with self.assertRaises(subprocess.TimeoutExpired):
            script["unwaited"](["sleep", "5"], capture_output=True, timeout=0.05)


class ProbeTests(unittest.TestCase):
    def test_a_dead_mount_is_told_from_a_slow_or_stopped_container(self):
        self.assertEqual(probe("jellyfin", run=lambda *a, **k: result(0)), "ok")
        self.assertEqual(probe("sonarr", run=lambda *a, **k: result(
            2, "ls: cannot access '/srv/debrid/__all__': Socket not connected")), "dead")
        self.assertEqual(probe("jellyfin", run=lambda *a, **k: result(
            2, "ls: cannot access '/srv/debrid/__all__': Transport endpoint is not connected")), "dead")
        self.assertEqual(probe("sonarr", run=lambda *a, **k: result(1, "Error: container is restarting")), "slow")

        def hang(*args, **kwargs):
            raise subprocess.TimeoutExpired(args[0], 30)
        self.assertEqual(probe("radarr", run=hang), "slow")

    def test_readers_are_the_running_containers_with_the_mount_decypharr_first(self):
        def run(cmd, **kwargs):
            if cmd[:2] == ["docker", "ps"]:
                return subprocess.CompletedProcess(cmd, 0, "jellyfin\nntfy\ndecypharr\n", "")
            return subprocess.CompletedProcess(cmd, 0, json.dumps([
                {"Name": "/jellyfin", "Mounts": [{"Destination": "/srv/debrid"}]},
                {"Name": "/ntfy", "Mounts": [{"Destination": "/var/cache/ntfy"}]},
                {"Name": "/decypharr", "Mounts": [{"Destination": "/srv/debrid"}]}]), "")
        self.assertEqual(readers(run), ["decypharr", "jellyfin"])

    def test_on_a_server_with_another_data_folder_the_mount_and_the_library_are_where_env_says(self):
        with tempfile.TemporaryDirectory() as folder:
            shutil.copytree(Path(__file__).resolve().parents[1] / "scripts", f"{folder}/scripts")
            Path(folder, ".env").write_text("DEBRID_MOUNT=/home/you/homeserver-data/debrid\nLIBRARY_DIR=/home/you/homeserver-data/library/\n")
            there = runpy.run_path(f"{folder}/scripts/mount-watch.py")

        def run(cmd, **kwargs):
            if cmd[:2] == ["docker", "ps"]:
                return subprocess.CompletedProcess(cmd, 0, "radarr\ndecypharr\n", "")
            return subprocess.CompletedProcess(cmd, 0, json.dumps([
                {"Name": f"/{name}", "Mounts": [{"Destination": "/home/you/homeserver-data/debrid"}]} for name in ("radarr", "decypharr")]), "")
        self.assertEqual(there["readers"](run), ["decypharr", "radarr"])
        self.assertEqual((there["MOUNT"], there["DOWNLOADS"]), ("/home/you/homeserver-data/debrid", "/home/you/homeserver-data/library/downloads"))
        self.assertEqual((script["MOUNT"], script["LIBRARY"]), ("/srv/debrid", "/srv/library"), "and in /srv without those lines")

    def test_stranded_are_the_stopped_readers_docker_couldnt_start_over_the_dead_mount(self):
        dead = "invalid mount config for type \"bind\": stat /srv/debrid: transport endpoint is not connected"
        def run(cmd, **kwargs):
            if cmd[:2] == ["docker", "ps"]:
                return subprocess.CompletedProcess(cmd, 0, "arr-recovery\nsonarr\nntfy\ndecypharr\n", "")
            return subprocess.CompletedProcess(cmd, 0, json.dumps([
                {"Name": "/arr-recovery", "Mounts": [{"Destination": "/srv/debrid"}], "State": {"Error": dead}},
                {"Name": "/sonarr", "Mounts": [{"Destination": "/srv/debrid"}], "State": {"Error": ""}},  # by hand
                {"Name": "/ntfy", "Mounts": [{"Destination": "/var/cache/ntfy"}], "State": {"Error": dead}},
                {"Name": "/decypharr", "Mounts": [{"Destination": "/srv/debrid"}], "State": {"Error": dead}}]), "")
        self.assertEqual(stranded(run), ["arr-recovery"])
        self.assertEqual(stranded(lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, "", "")), [])


class PlanTests(unittest.TestCase):
    def test_all_reading_does_nothing(self):
        restart, alerts, _ = plan({"decypharr": "ok", "jellyfin": "ok", "sonarr": "ok"}, {}, NOW)
        self.assertEqual((restart, alerts), ([], []))

    def test_readers_left_on_the_old_mount_are_restarted_and_reported(self):
        restart, alerts, state = plan({"decypharr": "ok", "jellyfin": "dead", "sonarr": "dead", "radarr": "ok"},
                                      {}, NOW)
        self.assertEqual(restart, ["jellyfin", "sonarr"])
        self.assertEqual([a["title"] for a in alerts], ["Reconnected the debrid mount"])
        self.assertIn("Jellyfin and Sonarr", alerts[0]["message"])
        self.assertEqual(alerts[0]["group"], "log")
        # Next run, still restarting: left alone.
        restart, alerts, state = plan({"decypharr": "ok", "jellyfin": "dead", "sonarr": "ok"}, state, NOW + 120)
        self.assertEqual((restart, alerts), ([], []))
        # Still dead ten minutes on: one alert for a person, no more restarts.
        restart, alerts, state = plan({"decypharr": "ok", "jellyfin": "dead"}, state, NOW + RETRY)
        self.assertEqual(restart, [])
        self.assertEqual([a["title"] for a in alerts], ["Jellyfin can't read debrid"])
        self.assertEqual(plan({"decypharr": "ok", "jellyfin": "dead"}, state, NOW + 3 * RETRY)[:2], ([], []))
        # Reading again: a later death gets a restart again.
        _, _, state = plan({"decypharr": "ok", "jellyfin": "ok"}, state, NOW + 4 * RETRY)
        self.assertEqual(plan({"decypharr": "ok", "jellyfin": "dead"}, state, NOW + 5 * RETRY)[0], ["jellyfin"])

    def test_a_reader_dead_again_after_decypharr_restarted_again_is_restarted_again(self):
        _, _, state = plan({"decypharr": "ok", "radarr": "dead"}, {}, NOW, started=NOW - 60)
        # Decypharr dies and comes back before radarr was seen reading: radarr's restart was for the
        # old mount, so it gets another, not "can't read the debrid mount".
        restart, alerts, state = plan({"decypharr": "ok", "radarr": "dead"}, state, NOW + RETRY, started=NOW + 300)
        self.assertEqual(restart, ["radarr"])
        self.assertEqual([a["title"] for a in alerts], ["Reconnected the debrid mount"])

    def test_back_messages_replace_the_alerts_and_say_how_long(self):
        _, down, state = plan({"jellyfin": "dead"}, {}, NOW)
        self.assertEqual(down[0]["priority"], 5)
        _, back, state = plan({"decypharr": "ok", "jellyfin": "ok"}, state, NOW + 1200)
        self.assertEqual([(a["title"], a["priority"]) for a in back], [("Debrid plays again", 2)])
        self.assertIn("after 20 min", back[0]["message"])
        self.assertEqual(back[0]["sequence_id"], down[0]["sequence_id"])
        _, _, state = plan({"decypharr": "ok", "sonarr": "dead"}, {}, NOW)
        _, stuck, state = plan({"decypharr": "ok", "sonarr": "dead"}, state, NOW + RETRY)
        _, back, _ = plan({"decypharr": "ok", "sonarr": "ok"}, state, NOW + 2 * RETRY)
        self.assertEqual(back[0]["title"], "Sonarr reads debrid again")
        self.assertEqual(back[0]["sequence_id"], stuck[0]["sequence_id"])

    def test_decypharr_down_alerts_once_and_restarts_nothing(self):
        restart, alerts, state = plan({"jellyfin": "dead", "sonarr": "dead"}, {}, NOW)  # not running
        self.assertEqual(restart, [])
        self.assertEqual([a["title"] for a in alerts], ["Nothing on debrid plays"])
        self.assertEqual(plan({"decypharr": "dead", "jellyfin": "dead"}, state, NOW + 120)[:2], ([], []))
        # Back: the readers that kept the dead mount are restarted.
        restart, alerts, state = plan({"decypharr": "ok", "jellyfin": "dead"}, state, NOW + 240)
        self.assertEqual(restart, ["jellyfin"])
        self.assertIsNone(state["sourceDown"])

    def test_slow_debrid_is_not_a_dead_mount(self):
        self.assertEqual(plan({"decypharr": "slow", "jellyfin": "dead"}, {}, NOW)[:2], ([], []))
        self.assertEqual(plan({"decypharr": "ok", "jellyfin": "slow"}, {}, NOW)[:2], ([], []))


class SamplesTests(unittest.TestCase):
    def setUp(self):
        self.tree = dict(self.base)

    base = {
        "/srv/debrid/__all__": ["A.Movie", "B.Show", "C.film.mkv", "D.Movie"],
        "/srv/debrid/__all__/A.Movie": ["sample.txt", "a.mkv"],
        "/srv/debrid/__all__/B.Show": ["Season 1"],
        "/srv/debrid/__all__/B.Show/Season 1": ["e01.mp4", "e02.mp4"],
        "/srv/debrid/__all__/D.Movie": ["d.avi"],
        "/srv/debrid/__all__/E.Movie.mkv": ["E.Movie.mkv"],
    }

    def listdir(self, path):
        if path not in self.tree:
            raise NotADirectoryError(path)
        return self.tree[path]

    def test_one_video_per_torrent_spread_across_the_mount(self):
        self.assertEqual(script["samples"](self.listdir, count=2), [
            "/srv/debrid/__all__/A.Movie/a.mkv", "/srv/debrid/__all__/C.film.mkv"])

    def test_looks_inside_season_folders(self):
        self.assertEqual(script["samples"](self.listdir, count=4)[1], "/srv/debrid/__all__/B.Show/Season 1/e01.mp4")

    def test_a_folder_named_like_a_video_is_looked_into(self):
        self.tree["/srv/debrid/__all__"] = ["E.Movie.mkv"]
        self.assertEqual(script["samples"](self.listdir, count=1), ["/srv/debrid/__all__/E.Movie.mkv/E.Movie.mkv"])

    def test_an_unlistable_mount_gives_nothing(self):
        self.assertEqual(script["samples"](lambda path: (_ for _ in ()).throw(OSError(107, "x"))), [])


class ContentTests(unittest.TestCase):
    files = ["/a.mkv", "/b.mkv", "/c.mkv"]
    eio = b"head: error reading '/a.mkv': Input/output error"

    def run_with(self, *answers):
        answers = iter(answers)

        def run(cmd, **kwargs):
            answer = next(answers)
            if answer is TimeoutError:
                raise subprocess.TimeoutExpired(cmd, 60)
            return answer
        return lambda files: script["content"](files, run)

    def test_one_opening_is_enough(self):
        ok = subprocess.CompletedProcess([], 0, b"\x1aE", b"")
        self.assertEqual(self.run_with(result(1, self.eio), ok)(self.files), "ok")

    def test_all_failing_with_io_errors_is_broken(self):
        self.assertEqual(self.run_with(*[result(1, self.eio)] * 3)(self.files), "broken")

    def test_a_slow_read_or_another_error_is_unknown(self):
        self.assertEqual(self.run_with(result(1, self.eio), TimeoutError)(self.files), "unknown")
        self.assertEqual(self.run_with(result(1, b"No such file or directory"))(self.files), "unknown")

    def test_too_few_files_to_tell(self):
        self.assertEqual(self.run_with()(self.files[:1]), "unknown")


class ContentPlanTests(unittest.TestCase):
    plan = staticmethod(lambda *a, **k: script["content_plan"](*a, **k))

    def test_broken_restarts_decypharr_once_with_a_log_message(self):
        heal, alerts, state = self.plan("broken", {}, NOW)
        self.assertTrue(heal)
        self.assertEqual([(a["title"], a["group"]) for a in alerts], [("Restarted Decypharr", "log")])
        self.assertEqual(state["contentHealed"], NOW)

    def test_still_broken_after_the_restart_alerts_once_and_stops_restarting(self):
        _, _, state = self.plan("broken", {}, NOW)
        heal, alerts, state = self.plan("broken", state, NOW + 600, started=NOW)
        self.assertFalse(heal)
        self.assertEqual([(a["title"], a["group"]) for a in alerts], [("Nothing on debrid plays", "problems")])
        self.assertEqual(self.plan("broken", state, NOW + 1200, started=NOW)[:2], (False, []))

    def test_waits_for_decypharr_to_settle_after_a_start(self):
        self.assertEqual(self.plan("broken", {}, NOW, started=NOW - 60)[:2], (False, []))

    def test_unknown_changes_nothing(self):
        state = {"contentHealed": NOW, "contentAlerted": None, "providerAlerted": {}}
        self.assertEqual(self.plan("unknown", state, NOW + 900), (False, [], state))

    def test_opening_again_clears_it_and_says_so_after_an_alert(self):
        heal, alerts, state = self.plan("ok", {"contentHealed": NOW, "contentAlerted": NOW}, NOW + 900)
        self.assertEqual((heal, [a["title"] for a in alerts]), (False, ["Debrid plays again"]))
        self.assertEqual(state, {"contentHealed": None, "contentAlerted": None, "providerAlerted": {}})
        self.assertEqual(self.plan("ok", {"contentHealed": NOW}, NOW + 900)[1], [])


DOWN = "TorBox isn't answering (an outage on their side, most likely)"


class DebridTests(unittest.TestCase):
    """TorBox's API stops answering and its share of the library doesn't play; restarting Decypharr
    wouldn't help."""
    plan = staticmethod(lambda *a, **k: script["content_plan"](*a, **k))

    def test_both_failing_while_they_answer_is_decypharr(self):
        heal, alerts, _ = self.plan({"TorBox": "broken", "Real-Debrid": "broken"}, {}, NOW,
                                    up={"TorBox": True, "Real-Debrid": True})
        self.assertTrue(heal)
        self.assertEqual([a["title"] for a in alerts], ["Restarted Decypharr"])

    def test_one_failing_is_that_debrid_not_decypharr(self):
        heal, alerts, state = self.plan({"TorBox": "broken", "Real-Debrid": "ok"}, {}, NOW, up={"TorBox": DOWN})
        self.assertFalse(heal)
        self.assertEqual([(a["title"], a["group"]) for a in alerts], [("TorBox titles don't play", "problems")])
        self.assertIn("isn't answering", alerts[0]["message"])
        self.assertIn("Real-Debrid ones do", alerts[0]["message"])
        self.assertEqual(self.plan({"TorBox": "broken", "Real-Debrid": "ok"}, state, NOW + 120,
                                   up={"TorBox": DOWN})[:2], (False, []))

    def test_one_failing_while_it_answers_points_at_its_subscription(self):
        _, alerts, _ = self.plan({"TorBox": "broken", "Real-Debrid": "ok"}, {}, NOW, up={"TorBox": True})
        self.assertIn("subscription", alerts[0]["message"])

    def test_both_failing_and_not_answering_is_an_outage(self):
        heal, alerts, _ = self.plan({"TorBox": "broken", "Real-Debrid": "broken"}, {}, NOW,
                                    up={"TorBox": DOWN, "Real-Debrid": "Real-Debrid isn't answering"})
        self.assertFalse(heal)
        self.assertEqual(sorted(a["title"] for a in alerts), ["Real-Debrid titles don't play", "TorBox titles don't play"])

    def test_it_says_when_that_debrid_plays_again(self):
        _, _, state = self.plan({"TorBox": "broken", "Real-Debrid": "ok"}, {}, NOW, up={"TorBox": DOWN})
        heal, alerts, state = self.plan({"TorBox": "ok", "Real-Debrid": "ok"}, state, NOW + 3600)
        self.assertEqual((heal, [a["title"] for a in alerts]), (False, ["TorBox plays again"]))
        self.assertEqual(state["providerAlerted"], {})

    def test_answers_tells_an_outage_from_a_refusal(self):
        def opener(code):
            def open_(req, timeout):
                if code == "timeout":
                    raise TimeoutError
                raise urllib.error.HTTPError(req.full_url, code, "", {}, None)
            return open_
        self.assertFalse(script["answers"]("https://x", opener("timeout")))
        self.assertFalse(script["answers"]("https://x", opener(500)))
        self.assertTrue(script["answers"]("https://x", opener(401)))

    def test_torbox_is_asked_through_warp_first(self):
        up = script["service_up"]
        asked = []

        def route(name, answer):
            return lambda url: asked.append(name) or answer
        self.assertIs(up("TorBox", route("direct", False), route("warp", True)), True)
        self.assertEqual(asked, ["warp"])
        self.assertIn("not through WARP", up("TorBox", route("direct", True), route("warp", False)))
        self.assertIn("directly or through WARP", up("TorBox", route("direct", False), route("warp", False)))
        self.assertIs(up("Real-Debrid", route("direct", True), route("warp", False)), True)
        self.assertIn("isn't answering", up("Real-Debrid", route("direct", False), route("warp", True)))

    def test_a_warp_failure_is_named_in_the_alert(self):
        why = script["service_up"]("TorBox", lambda url: True, lambda url: False)
        _, alerts, _ = self.plan({"TorBox": "broken", "Real-Debrid": "ok"}, {}, NOW, up={"TorBox": why})
        self.assertIn("docker logs warp", alerts[0]["message"])
        self.assertNotIn("outage", alerts[0]["message"])

    def test_answers_through_warp_reads_curls_status(self):
        def run(code):
            return lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, code, "")
        through = script["answers_through_warp"]
        self.assertTrue(through("https://x", run("401")))
        self.assertFalse(through("https://x", run("000")))
        self.assertFalse(through("https://x", run("502")))
        self.assertFalse(through("https://x", run("")))
        self.assertFalse(through("https://x", lambda cmd, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 30))))

    def test_samples_read_one_debrid_folder(self):
        tree = {"/srv/debrid/TorBox": ["A"], "/srv/debrid/TorBox/A": ["a.mkv"]}

        def listdir(path):
            if path not in tree:
                raise NotADirectoryError(path)
            return tree[path]
        self.assertEqual(script["samples"](listdir, count=1, root="/srv/debrid/TorBox"), ["/srv/debrid/TorBox/A/a.mkv"])


class StuckLinkTests(unittest.TestCase):
    """Some of a debrid's files give "Input/output error" at once while the rest play:
    Decypharr keeps a failed link check until it restarts."""
    plan = staticmethod(lambda *a, **k: script["stuck_plan"](*a, **k))
    B99 = "/srv/library/series/B99/Season 06/B99 - S06E11.mkv"
    OK = "/srv/library/movies/A/A.mkv"
    LATER = NOW + 3600  # Decypharr started long enough ago
    WAITING = script["DOWNLOADS"] + "/sonarr/Pack/x.mkv"

    def suspect(self, *paths, **state):
        """State in which these files have failed for long enough, with no restart for a long time."""
        return {"suspects": {path: self.LATER - script["RECHECK"] for path in paths}, **state}

    def test_one_failing_while_others_open_restarts_decypharr_with_a_log_message(self):
        heal, alerts, state = self.plan([self.OK], [self.B99], self.suspect(self.B99), self.LATER, NOW,
                                        watching=lambda: False)
        self.assertTrue(heal)
        self.assertEqual([(a["title"], a["group"]) for a in alerts], [("Restarted Decypharr", "log")])
        self.assertIn("B99 - S06E11", alerts[0]["message"])
        self.assertEqual((state["stuckHealed"], state["stuckFiles"]), (self.LATER, [self.B99]))

    def test_not_while_someone_watches_a_debrid_is_down_or_it_just_started(self):
        known = self.suspect(self.B99)
        for kwargs in ({"watching": lambda: True}, {"watching": lambda: False, "up": lambda: False}):
            self.assertEqual(self.plan([self.OK], [self.B99], known, self.LATER, NOW, **kwargs)[:2], (False, []))
        self.assertFalse(self.plan([self.OK], [self.B99], known, NOW + 60, NOW, watching=lambda: False)[0])

    def test_nothing_opening_is_left_to_the_content_check(self):
        self.assertFalse(self.plan([], [self.B99], self.suspect(self.B99), self.LATER, NOW, watching=lambda: False)[0])

    def test_a_first_failure_only_makes_a_suspect(self):
        heal, alerts, state = self.plan([self.OK], [self.B99], {}, self.LATER, NOW, watching=lambda: False)
        self.assertEqual((heal, alerts), (False, []))
        self.assertEqual(state["suspects"], {self.B99: self.LATER})

    def test_a_suspect_has_to_go_on_failing_for_ten_minutes(self):
        state = self.plan([self.OK], [self.B99], {}, self.LATER, NOW)[2]
        soon = self.LATER + script["RECHECK"] - 1
        heal, _, state = self.plan([self.OK], [self.B99], state, soon, NOW, watching=lambda: False)
        self.assertFalse(heal)
        self.assertTrue(self.plan([self.OK], [self.B99], state, soon + 1, NOW, watching=lambda: False)[0])

    def test_a_suspect_that_opens_is_dropped_and_counted(self):
        state = self.plan([self.OK], [self.B99], {}, self.LATER, NOW)[2]
        heal, _, state = self.plan([self.OK, self.B99], [], state, self.LATER + 120, NOW, watching=lambda: False)
        self.assertFalse(heal)
        self.assertEqual((state["suspects"], state["stuckCleared"]), ({}, 1))
        self.assertEqual(self.plan([self.OK], [], state, self.LATER + 240, NOW)[2]["stuckCleared"], 1)

    def test_a_suspect_that_is_gone_or_slow_is_dropped_uncounted(self):
        state = self.plan([self.OK], [], self.suspect(self.B99), self.LATER, NOW)[2]
        self.assertEqual((state["suspects"], state["stuckCleared"]), ({}, 0))

    def test_reads_just_after_a_start_neither_make_nor_lose_a_suspect(self):
        state = self.plan([self.OK], [self.B99], self.suspect(self.OK), NOW + 60, NOW)[2]
        self.assertEqual(list(state["suspects"]), [])
        known = self.suspect(self.B99)
        self.assertEqual(self.plan([self.OK], [], known, NOW + 60, NOW)[2]["suspects"], known["suspects"])

    def test_a_restart_clears_the_suspects(self):
        state = self.plan([self.OK], [self.B99], self.suspect(self.B99), self.LATER, NOW, watching=lambda: False)[2]
        self.assertEqual(state["suspects"], {})

    def test_library_files_restart_at_most_every_six_hours(self):
        every = script["LIBRARY_STUCK_EVERY"]
        for since, expected in ((every - 60, False), (every, True)):
            known = self.suspect(self.B99, stuckHealed=self.LATER - since)
            self.assertEqual(self.plan([self.OK], [self.B99], known, self.LATER, NOW, watching=lambda: False)[0], expected)

    def test_a_waiting_download_restarts_at_most_every_hour(self):
        every = script["STUCK_EVERY"]
        for since, expected in ((every - 60, False), (every, True)):
            known = self.suspect(self.WAITING, stuckHealed=self.LATER - since)
            self.assertEqual(self.plan([self.OK], [self.WAITING], known, self.LATER, NOW, watching=lambda: False)[0],
                             expected)

    def test_a_library_file_goes_along_with_a_waiting_download(self):
        known = self.suspect(self.B99, self.WAITING, stuckHealed=self.LATER - script["STUCK_EVERY"])
        heal, _, state = self.plan([self.OK], [self.B99, self.WAITING], known, self.LATER, NOW, watching=lambda: False)
        self.assertTrue(heal)
        self.assertEqual(sorted(state["stuckFiles"]), sorted([self.B99, self.WAITING]))

    def test_still_failing_after_the_restart_is_gone_said_once_and_ignored(self):
        _, _, state = self.plan([self.OK], [self.B99], self.suspect(self.B99), self.LATER, NOW, watching=lambda: False)
        after = self.LATER + script["STUCK_EVERY"]
        heal, alerts, state = self.plan([self.OK], [self.B99], state, after, self.LATER, watching=lambda: False)
        self.assertFalse(heal)
        self.assertEqual([a["title"] for a in alerts], ["Library titles that don't open"])
        self.assertIn(self.B99, state["deadFiles"])
        self.assertEqual(self.plan([self.OK], [self.B99], state, after + 120, self.LATER,
                                   watching=lambda: False)[:2], (False, []))

    def test_a_torrent_a_restart_didnt_bring_back_takes_no_more_restarts(self):
        """A pack half gone from its debrid would take one hourly restart per file the spot check reads."""
        first, second = script["DOWNLOADS"] + "/sonarr/S05/E08.mp4", script["DOWNLOADS"] + "/sonarr/S06/E03.mp4"
        torrent = lambda path: "/srv/debrid/__all__/Pack" if "/S0" in path else path
        state = {"stuckHealed": self.LATER - 3600, "stuckFiles": [first]}
        state = self.plan([self.OK], [first, second], state, self.LATER, NOW, torrent=torrent)[2]
        self.assertIn(first, state["deadFiles"])
        self.assertEqual(list(state["suspects"]), [second])
        later = self.LATER + script["STUCK_EVERY"]
        heal, alerts, state = self.plan([self.OK], [second], state, later, NOW, watching=lambda: False,
                                        torrent=torrent)
        self.assertEqual((heal, alerts), (False, []))
        self.assertIn(second, state["deadFiles"])

    def test_a_spent_torrents_library_file_is_said_once(self):
        torrent = lambda path: "/srv/debrid/__all__/Pack"
        dead = script["DOWNLOADS"] + "/sonarr/Pack/x.mkv"
        state = self.suspect(self.B99, deadFiles={dead: self.LATER - 600})
        heal, alerts, state = self.plan([self.OK], [self.B99], state, self.LATER, NOW, watching=lambda: False,
                                        torrent=torrent)
        self.assertFalse(heal)
        self.assertEqual([a["title"] for a in alerts], ["Library titles that don't open"])
        self.assertIn(self.B99, state["deadFiles"])

    def test_a_torrent_spent_over_a_day_ago_may_restart_again(self):
        torrent = lambda path: "/srv/debrid/__all__/Pack"
        dead = script["DOWNLOADS"] + "/sonarr/Pack/x.mkv"
        state = self.suspect(self.B99, deadFiles={dead: self.LATER - script["SPENT_FOR"]})
        self.assertTrue(self.plan([self.OK], [self.B99], state, self.LATER, NOW, watching=lambda: False,
                                  torrent=torrent)[0])

    def test_torrent_of_is_the_links_folder_in_the_mount(self):
        self.assertEqual(script["torrent_of"]("a", readlink=lambda p: "/srv/debrid/__all__/Pack/e.mkv"),
                         "/srv/debrid/__all__/Pack")

        def unlinked(path):
            raise OSError(errno.EINVAL, "not a link")
        self.assertEqual(script["torrent_of"]("a", readlink=unlinked), "a")

    def test_up_and_watching_are_only_asked_when_due(self):
        def ask():
            raise AssertionError("asked")
        self.plan([self.OK], [], {}, self.LATER, NOW, up=ask, watching=ask)

    def test_spot_check_tells_refused_from_slow(self):
        answers = iter([subprocess.CompletedProcess([], 0, b"\x1aE", b""),
                        result(1, b"head: error reading 'b': Input/output error"), None,
                        result(1, b"head: cannot open 'd': No such file or directory")])

        def run(cmd, **kwargs):
            answer = next(answers)
            if answer is None:
                raise subprocess.TimeoutExpired(cmd, 60)
            return answer
        self.assertEqual(script["spot_check"](["a", "b", "c", "d"], run), (["a"], ["b"]))

    def test_a_stuck_file_is_explained_before_the_restart(self):
        run = lambda *a, **k: result(1, b"head: cannot open 'a: b.mkv' for reading: Input/output error")
        ticks = iter([10, 10.04])
        asked = []

        def answer(folder, name, env):
            asked.append((folder, name))
            return "no link (412): 404"
        lines = script["explain"](["/lib/a: b.mkv"], {}, run, lambda path: "/srv/debrid/__all__/Pack/b.mkv", answer,
                                  lambda: next(ticks))
        self.assertEqual(asked, [("Pack", "b.mkv")])
        self.assertEqual(lines, ["stuck: /lib/a: b.mkv: read: Input/output error after 0.0 s; link: no link (412): 404"])

    def test_explaining_never_stops_the_restart(self):
        def hangs(command, **kwargs):
            raise subprocess.TimeoutExpired(command, 60)

        def down(*args):
            raise http.client.BadStatusLine("")
        self.assertEqual(script["explain"](["/lib/a.mkv"], {}, hangs, lambda path: "/srv/debrid/__all__/P/a.mkv", down),
                         ["stuck: /lib/a.mkv: read: TimeoutExpired; link: Decypharr not asked (BadStatusLine)"])

    def test_a_whole_pack_is_explained_until_time_runs_out(self):
        run = lambda *a, **k: result(1, b"head: error reading 'x': Input/output error")
        read = lambda path: "/srv/debrid/__all__/P/" + path
        paths = [f"{n}.mkv" for n in range(12)]
        lines = script["explain"](paths, {}, run, read, lambda *a: "ok")
        self.assertEqual(sum("link: ok" in line for line in lines), 12)
        release = threading.Event()
        self.addCleanup(release.set)

        def answer(folder, name, env):
            if name == "2.mkv":
                release.wait(30)
            return "ok"
        began = time.monotonic()
        lines = script["explain"](paths, {}, run, read, answer, seconds=0.3)
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual(["link: ok" in line for line in lines], [True] * 2 + [False] * 10)
        self.assertEqual(lines[2], "stuck: 2.mkv: out of time")

    def test_no_form_of_an_address_shows_its_key(self):
        line = 'Failed to get download link error="Head \\"https://store.torbox.app%s\\": EOF" file=a.mkv'

        def opener(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 412, "", {}, None)
        with tempfile.TemporaryDirectory() as folder, \
                unittest.mock.patch.dict(script["ntfy"], container_ip=lambda name: "decypharr"):
            (Path(folder) / "decypharr").mkdir()
            (Path(folder) / "decypharr/auth.json").write_text('{"api_token": "t"}')
            for rest in ("?token=SECRET", "/x?id=1&token=SECRET", "/x?id=1\\u0026token=SECRET"):
                why = script["link_answer"]("P", "a.mkv", {"APPDATA_DIR": folder}, opener, lambda seconds: line % rest)
                self.assertIn("https://store.torbox.app/...", why)
                self.assertIn("EOF", why)
                self.assertNotIn("SECRET", why)

    def test_decypharrs_reason_is_read_without_the_accounts_key(self):
        log = ('2026-12-27T11:29:13Z | ERROR | [http] Failed to get download link error="HEAD request failed: Head '
               '\\"https://api.torbox.app/v1/requestdl?token=SECRET&id=1\\": EOF" file=a.mkv torrent=P\n')

        def asked(code):
            def opener(request, timeout):
                self.assertTrue(request.full_url.endswith("/api/browse/download/P%20%5B1%2F2%5D/a.mkv"))
                raise urllib.error.HTTPError(request.full_url, code, "", {"Location": "https://store.torbox.app/x?token=SECRET"},
                                             None)
            with tempfile.TemporaryDirectory() as folder, \
                    unittest.mock.patch.dict(script["ntfy"], container_ip=lambda name: "decypharr"):
                (Path(folder) / "decypharr").mkdir()
                (Path(folder) / "decypharr/auth.json").write_text('{"api_token": "t"}')
                return script["link_answer"]("P [1/2]", "a.mkv", {"APPDATA_DIR": folder}, opener, lambda seconds: log)
        self.assertEqual(asked(302), "Decypharr has one at store.torbox.app")
        self.assertIn("HEAD request failed", asked(412))
        self.assertIn("https://api.torbox.app/...", asked(412))
        self.assertIn("EOF", asked(412))
        self.assertNotIn("SECRET", asked(412))

    def test_waiting_downloads_are_settled_links_into_the_mount(self):
        now = 100_000
        ages = {"new.mkv": 60, "ok.mkv": 3600, "old.mkv": 86400, "sub.srt": 3600, "local.mkv": 3600}
        root = "/srv/library/downloads"
        tree = [(f"{root}/sonarr/Pack", [], list(ages))]
        readlink = lambda path: ("/data/x" if "local" in path else "/srv/debrid/__all__/Pack/x")
        lstat = lambda path: types.SimpleNamespace(st_mtime=now - ages[path.rsplit("/", 1)[1]])
        self.assertEqual(script["waiting_downloads"](now, walk=lambda top: tree, readlink=readlink, lstat=lstat),
                         [f"{root}/sonarr/Pack/ok.mkv"])

    def test_a_download_that_stays_dead_is_no_library_alert(self):
        path = script["DOWNLOADS"] + "/sonarr/Pack/x.mkv"
        restart, alerts, state = self.plan([self.OK], [path], {"stuckHealed": self.LATER - 7200, "stuckFiles": [path]},
                                           self.LATER, self.LATER - 3600)
        self.assertEqual((restart, alerts), (False, []))
        self.assertIn(path, state["deadFiles"])

    def test_library_files_are_its_links_into_the_mount(self):
        tree = {"/srv/library/series": [("/srv/library/series/S", [], ["e.mkv", "e.nfo", "local.mkv"])]}
        links = {"/srv/library/series/S/e.mkv": "/srv/debrid/__all__/S/e.mkv",
                 "/srv/library/series/S/local.mkv": "/srv/media/local.mkv"}

        def readlink(path):
            if path not in links:
                raise OSError(errno.EINVAL, "not a link")
            return links[path]
        self.assertEqual(script["library_files"](walk=lambda top: tree.get(top, []), readlink=readlink),
                         ["/srv/library/series/S/e.mkv"])

    def test_playing_reads_jellyfin_sessions_and_assumes_yes_when_it_cant(self):
        inspect = lambda *a, **k: subprocess.CompletedProcess([], 0, "172.18.0.5 \n", "")

        class Response:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, *a):
                return self.body
        env = {"JELLYFIN_API_KEY": "k"}
        idle = lambda req, timeout: Response(b'[{"UserName": "Rosa"}]')
        busy = lambda req, timeout: Response(b'[{"UserName": "Rosa", "NowPlayingItem": {"Name": "x"}}]')
        self.assertFalse(script["playing"](env, inspect, idle))
        self.assertTrue(script["playing"](env, inspect, busy))
        self.assertTrue(script["playing"]({}, inspect, idle))

        def down(req, timeout):
            raise urllib.error.URLError("refused")
        self.assertTrue(script["playing"](env, inspect, down))


class DebridKeyTests(unittest.TestCase):
    """A debrid's key was regenerated: nobody would hear of it while its files hang."""
    ENV = {"TORBOX_API_KEY": "new-torbox-key", "REAL_DEBRID_API_KEY": "rd-key"}

    def refused(self, code, body):
        def opener(request, timeout):
            raise urllib.error.HTTPError(request.full_url, code, "refused", {}, io.BytesIO(body))
        return opener

    def config(self, torbox="new-torbox-key", rd="rd-key"):
        return {"debrids": [{"provider": "torbox", "name": "TorBox", "api_key": torbox, "download_api_keys": [torbox],
                             "torrents_refresh_interval": "10m"},
                            {"provider": "realdebrid", "name": "Real-Debrid", "api_key": rd}]}

    def test_a_refused_key_is_told_from_a_debrid_that_cannot_be_reached(self):
        rejected = script["key_rejected"]
        auth_error = json.dumps({"success": False, "error": "AUTH_ERROR", "detail": "..."}).encode()
        self.assertIs(rejected("TorBox", "fake", self.refused(403, auth_error)), True)
        self.assertIsNone(rejected("TorBox", "fake", self.refused(403, b"<html>Cloudflare</html>")))
        self.assertIs(rejected("Real-Debrid", "fake", self.refused(401, b'{"error": "bad_token"}')), True)
        self.assertIs(rejected("Real-Debrid", "fake", self.refused(403, b'{"error": "permission_denied"}')), True)
        self.assertIsNone(rejected("Real-Debrid", "fake", self.refused(503, b"")))

        def down(request, timeout):
            raise urllib.error.URLError("timed out")
        self.assertIsNone(rejected("TorBox", "fake", down))
        seen = []

        def taken(request, timeout):
            seen.append(request.get_header("Authorization"))
            return io.BytesIO(b"{}")
        self.assertIs(rejected("TorBox", "good", taken), False)
        self.assertEqual(seen, ["Bearer good"])

    def test_decypharrs_keys_are_compared_with_env(self):
        match = script["keys_match"]
        self.assertEqual(match(self.ENV, self.config()), {"TorBox": True, "Real-Debrid": True})
        self.assertEqual(match(self.ENV, self.config(torbox="old-torbox-key")), {"TorBox": False, "Real-Debrid": True})
        stale_download = self.config()
        stale_download["debrids"][0]["download_api_keys"] = ["old-torbox-key"]
        self.assertEqual(match(self.ENV, stale_download)["TorBox"], False)
        self.assertEqual(match(self.ENV, {"debrids": []}), {"TorBox": False, "Real-Debrid": False})
        self.assertEqual(match({"REAL_DEBRID_API_KEY": "rd-key"}, self.config()), {"Real-Debrid": True})

    def test_a_refused_key_alerts_once_with_the_fix_and_quietly_when_taken_again(self):
        key_plan = script["key_plan"]
        alerts, keys = key_plan({"TorBox": True, "Real-Debrid": False}, {"TorBox": True, "Real-Debrid": True}, {})
        self.assertEqual([(a["title"], a["priority"]) for a in alerts], [("TorBox refuses its key", 5)])
        self.assertIn("Copy the key from torbox.app/settings and run scripts/debrid-key.sh torbox", alerts[0]["message"])
        self.assertEqual(keys, {"rejected": ["TorBox"], "mismatch": []})
        self.assertEqual(key_plan({"TorBox": True}, {"TorBox": True}, {"keys": keys})[0], [])
        self.assertEqual(key_plan({"TorBox": None}, {"TorBox": True}, {"keys": keys}), ([], keys))  # no answer: unchanged
        alerts, keys = key_plan({"TorBox": False}, {"TorBox": True}, {"keys": keys})
        self.assertEqual([(a["title"], a["priority"]) for a in alerts], [("TorBox takes its key again", 2)])
        alerts, _ = key_plan({"Real-Debrid": True}, {}, {})
        self.assertIn("Copy the key from real-debrid.com/apitoken and run scripts/debrid-key.sh,", alerts[0]["message"])

    def test_decypharr_holding_another_key_alerts_once_without_either_key(self):
        key_plan, match = script["key_plan"], script["keys_match"]
        matching = match(self.ENV, self.config(torbox="old-torbox-key"))
        alerts, keys = key_plan({}, matching, {})
        self.assertEqual([(a["title"], a["priority"]) for a in alerts], [("Decypharr's TorBox key isn't the one in .env", 4)])
        self.assertNotIn("torbox-key", json.dumps(alerts))
        self.assertEqual(key_plan({}, matching, {"keys": keys})[0], [])
        alerts, _ = key_plan({}, match(self.ENV, self.config()), {"keys": keys})
        self.assertEqual([a["title"] for a in alerts], ["Decypharr's TorBox key matches .env again"])


class DecypharrSyncTests(unittest.TestCase):
    LINE = ("{}Z \x1b[90m2026-11-25 14:45:20\x1b[0m \x1b[31m| ERROR |\x1b[0m [manager] Failed to get remote "
            "\x1b[36merror=\x1b[0m\x1b[31m\x1b[1m\"get TorBox torrents at offset 0: torbox API error: Status: 403\"\x1b[0m"
            "\x1b[0m \x1b[36mdebrid=\x1b[0mTorBox\n")
    OTHER = "2026-11-25T13:45:20.1Z [manager] Torrent refresh failed debrid=TorBox\n"

    def log(self, *minutes_ago):
        return "".join(self.LINE.format(time.strftime("%Y-%m-%dT%H:%M:%S.000000000", time.gmtime(NOW - m * 60)))
                       for m in minutes_ago) + self.OTHER

    def test_decypharrs_log_lines_are_read_per_debrid(self):
        self.assertEqual(script["sync_failures"](self.log(25, 15, 5)), {"TorBox": [NOW - 1500, NOW - 900, NOW - 300]})
        self.assertEqual(script["interval"]("10m"), 600)
        self.assertEqual(script["interval"]("30s"), 30)
        self.assertEqual(script["interval"](None), 600)

    def test_three_failed_refreshes_in_a_row_alert_once_and_quietly_when_it_syncs(self):
        sync_plan, failures = script["sync_plan"], script["sync_failures"]
        self.assertEqual(sync_plan(failures(self.log(15, 5)), 600, {}, NOW), ([], []))
        alerts, failing = sync_plan(failures(self.log(25, 15, 5)), 600, {}, NOW)
        self.assertEqual([(a["title"], a["priority"]) for a in alerts], [("Decypharr can't sync TorBox", 4)])
        self.assertIn("Failed to get remote", alerts[0]["message"])
        self.assertEqual(failing, ["TorBox"])
        self.assertEqual(sync_plan(failures(self.log(15, 5)), 600, {"syncFailing": failing}, NOW), ([], failing))
        alerts, failing = sync_plan(failures(self.log(30, 20)), 600, {"syncFailing": failing}, NOW)
        self.assertEqual([a["title"] for a in alerts], ["Decypharr syncs TorBox again"])
        self.assertEqual(failing, [])
        self.assertEqual(sync_plan(failures(self.log(36, 26, 16)), 600, {}, NOW), ([], []))  # over, not now


if __name__ == "__main__":
    unittest.main()
