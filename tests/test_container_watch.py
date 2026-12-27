"""scripts/container_watch.py: the phone hears of a container over its memory limit, and a hung one is
restarted once, then left to a person."""
import json
import runpy
import subprocess
import unittest
from pathlib import Path

watch = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/container_watch.py"))
plan, events, HUNG, RECOVER = watch["plan"], watch["events"], watch["HUNG"], watch["RECOVER"]
NOW = 1_800_000_000
GB = 2**30


class EventTests(unittest.TestCase):
    def test_reads_dockers_events(self):
        line = json.dumps({"Type": "container", "Action": "die", "time": NOW - 30,
                           "Actor": {"Attributes": {"name": "sonarr", "exitCode": "137", "image": "x"}}})
        run = lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, line + "\n", "")
        self.assertEqual(events(NOW - 120, NOW, run), [(NOW - 30, "sonarr", "die", "137")])


class OomTests(unittest.TestCase):
    def test_a_restart_after_running_out_of_memory_is_reported_with_the_limit(self):
        seen = [(NOW - 60, "sonarr", "oom", None), (NOW - 59, "sonarr", "die", "137")]
        restart, alerts, state = plan(seen, [], {"sonarr": 4 * GB}, {}, NOW)
        self.assertEqual(restart, [])
        alert, = alerts
        title, message = alert["title"], alert["message"]
        self.assertEqual((title, alert["group"]), ("Sonarr ran out of memory", "log"))
        self.assertIn("limit of 4 GB", message)
        self.assertIn("Docker restarted it", message)

    def test_a_killed_process_inside_a_running_container_says_so(self):
        _, alerts, _ = plan([(NOW - 60, "jellyfin", "oom", None)], [], {"jellyfin": 2 * GB}, {}, NOW)
        self.assertIn("kept running", alerts[0]["message"])

    def test_once_an_hour_per_container(self):
        _, _, state = plan([(NOW - 60, "sonarr", "oom", None)], [], {}, {}, NOW)
        _, alerts, _ = plan([(NOW + 600, "sonarr", "oom", None)], [], {}, state, NOW + 660)
        self.assertEqual(alerts, [])
        _, alerts, state = plan([(NOW + 3700, "sonarr", "oom", None)], [], {}, state, NOW + 3720)
        self.assertEqual([(a["title"], a["group"], a["priority"]) for a in alerts],
                         [("Sonarr keeps running out of memory", "todo", 4)])  # twice in a day
        _, alerts, state = plan([(NOW + 7400, "sonarr", "oom", None)], [], {}, state, NOW + 7420)
        self.assertEqual(alerts, [])  # the same day again: already told
        _, alerts, _ = plan([(NOW + 3 * 86400, "sonarr", "oom", None)], [], {}, state, NOW + 3 * 86400)
        self.assertEqual(alerts[0]["group"], "log")  # days later: bad luck again

    def test_an_ordinary_restart_is_not_an_alert(self):
        self.assertEqual(plan([(NOW - 60, "decypharr", "die", "137")], [], {}, {}, NOW)[:2], ([], []))


class HungTests(unittest.TestCase):
    def test_restarted_after_ten_minutes_unhealthy_then_one_alert(self):
        restart, alerts, state = plan([], ["seerr"], {}, {}, NOW)
        self.assertEqual((restart, alerts), ([], []))
        restart, alerts, state = plan([], ["seerr"], {}, state, NOW + HUNG)
        self.assertEqual(restart, ["seerr"])
        self.assertEqual(alerts[0]["title"], "Restarted Seerr")
        restart, alerts, state = plan([], ["seerr"], {}, state, NOW + HUNG + 120)
        self.assertEqual((restart, alerts), ([], []))
        restart, alerts, state = plan([], ["seerr"], {}, state, NOW + 2 * HUNG)
        self.assertEqual(restart, [])
        self.assertEqual(alerts[0]["title"], "Seerr isn't working")
        self.assertEqual(plan([], ["seerr"], {}, state, NOW + 5 * HUNG)[:2], ([], []))

    def test_a_hung_service_that_recovers_replaces_its_alert(self):
        _, _, state = plan([], ["seerr"], {}, {}, NOW)
        _, _, state = plan([], ["seerr"], {}, state, NOW + HUNG)
        _, alerts, state = plan([], ["seerr"], {}, state, NOW + 2 * HUNG)
        _, back, state = plan([], [], {}, state, NOW + 3 * HUNG)
        self.assertEqual(back, [])  # one passing check isn't recovery yet
        _, back, _ = plan([], [], {}, state, NOW + 3 * HUNG + RECOVER)
        self.assertEqual(back[0]["title"], "Seerr works again")
        self.assertIn("after 30 min", back[0]["message"])
        self.assertEqual(back[0]["sequence_id"], alerts[0]["sequence_id"])
        self.assertEqual(back[0]["priority"], 2)

    def test_healthy_again_starts_over(self):
        _, _, state = plan([], ["seerr"], {}, {}, NOW)
        _, _, state = plan([], ["seerr"], {}, state, NOW + HUNG)
        _, _, state = plan([], [], {}, state, NOW + HUNG + 120)
        _, _, state = plan([], [], {}, state, NOW + HUNG + 120 + RECOVER)
        self.assertEqual(state["sick"], {})
        self.assertEqual(state["restarted"], {})
        _, _, state = plan([], ["seerr"], {}, state, NOW + 2 * HUNG)
        self.assertEqual(plan([], ["seerr"], {}, state, NOW + 2 * HUNG + 300)[0], [])


    def test_a_flickering_health_check_keeps_its_clock(self):
        """A hung WARP passes a check now and then, and each pass would start the ten minutes over."""
        state, restarted = {}, []
        for minute in range(0, 12, 2):
            sick = [] if minute in (4, 8) else ["warp"]
            restart, _, state = plan([], sick, {}, state, NOW + 60 * minute)
            restarted += restart
        self.assertEqual(restarted, ["warp"])


if __name__ == "__main__":
    unittest.main()


class NightlyTests(unittest.TestCase):
    """warp fills its 512 MB in a few days and hangs; it's restarted every night instead."""
    nightly, started = staticmethod(watch["nightly"]), staticmethod(watch["started"])
    at = staticmethod(lambda h: (lambda now: h))

    def test_restarted_in_its_hour_when_up_for_long(self):
        self.assertEqual(self.nightly({"warp": NOW - 86400}, NOW, self.at(watch["NIGHTLY_HOUR"])), ["warp"])

    def test_not_outside_its_hour(self):
        self.assertEqual(self.nightly({"warp": NOW - 86400}, NOW, self.at(watch["NIGHTLY_HOUR"] + 1)), [])

    def test_once_a_night_and_not_after_a_recent_restart(self):
        self.assertEqual(self.nightly({"warp": NOW - 120}, NOW, self.at(watch["NIGHTLY_HOUR"])), [])

    def test_started_reads_dockers_start_times(self):
        out = "/warp 2026-11-12T07:03:11.297206203Z\n"
        run = lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, out, "")
        self.assertEqual(self.started(["warp"], run), {"warp": 1794466991})

    def test_tsdproxy_and_warp(self):
        """TSDProxy near its memory target passes a 4K film at a tenth of its speed."""
        self.assertEqual(watch["NIGHTLY"], ("tsdproxy", "warp"))


class CompanionTests(unittest.TestCase):
    """A container in another's network (warp-exit in warp's) has none after that one restarts, until it
    restarts itself, after it."""
    companions, restart_order = staticmethod(watch["companions"]), staticmethod(watch["restart_order"])
    RUNNING = {"warp": ("a1", "proxy"), "warp-exit": ("b2", "container:a1"),
               "sidecar": ("c3", "container:d4"), "jellyfin": ("d4", "proxy"), "seerr": ("e5", "bridge")}

    def docker(self, cmd, **_):
        by_id = {cid: (name, mode) for name, (cid, mode) in self.RUNNING.items()}
        if cmd[:2] == ["docker", "ps"]:
            out = "".join(f"{cid}\n" for cid in by_id)
        elif cmd[3] == "{{.Id}}":
            out = "".join(f"{self.RUNNING[name][0]}\n" for name in cmd[4:] if name in self.RUNNING)
        else:
            out = "".join(f"/{by_id[cid][0]} {by_id[cid][1]}\n" for cid in cmd[4:])
        return subprocess.CompletedProcess(cmd, 0, out, "")

    def test_a_container_in_the_restarted_ones_network_is_named(self):
        self.assertEqual(self.companions(["warp"], self.docker), ["warp-exit"])

    def test_one_in_another_containers_network_or_an_ordinary_one_is_not(self):
        self.assertEqual(self.companions(["seerr"], self.docker), [])
        self.assertEqual(self.companions(["warp", "seerr"], self.docker), ["warp-exit"])

    def test_nothing_to_restart_asks_docker_nothing(self):
        def never(cmd, **_):
            raise AssertionError(cmd)
        self.assertEqual(self.companions([], never), [])

    def test_no_containers_running(self):
        run = lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, "", "")
        self.assertEqual(self.companions(["warp"], run), [])

    def test_companions_restart_after_the_rest(self):
        self.assertEqual(self.restart_order(["warp", "seerr"], ["warp-exit"]), (["seerr", "warp"], ["warp-exit"]))

    def test_a_hung_companion_still_waits_for_the_one_it_depends_on(self):
        self.assertEqual(self.restart_order(["warp-exit", "warp"], ["warp-exit"]), (["warp"], ["warp-exit"]))

    def test_without_companions_one_restart(self):
        self.assertEqual(self.restart_order(["seerr", "warp", "seerr"], []), (["seerr", "warp"], []))
