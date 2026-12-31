"""Checks for the Decypharr config arr-init writes: queue cleanup stays off, TorBox through WARP."""
import copy
import json
import runpy
import subprocess
import unittest
from pathlib import Path


setup = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/arr-init.py"))
ENV = {"TORBOX_API_KEY": "tb"}


def config(rules):
    return {"debrids": [{"provider": "torbox", "name": "TorBox", "api_key": "tb"}],
            "repair": {"enabled": True, "source": "arr", "schedule": "2h", "recheck_interval": "72h",
                       "auto_repair": True},
            "queue_cleanup": {"rules": rules}}


class RepairTests(unittest.TestCase):
    def test_the_repair_sweep_runs_two_workers(self):
        # Five at once took Decypharr past its memory limit.
        cfg = config([])
        cfg["repair"]["workers"] = 5
        self.assertTrue(setup["set_debrids"](cfg, ENV))
        self.assertEqual(cfg["repair"]["workers"], 2)


class ProxyTests(unittest.TestCase):
    def test_only_torbox_goes_through_warp(self):
        # TorBox's API is behind Cloudflare, which this network can't always reach; Real-Debrid's isn't.
        cfg = config([])
        cfg["debrids"].append({"provider": "realdebrid", "name": "Real-Debrid", "api_key": "rd",
                               "proxy": "http://old:1"})
        self.assertTrue(setup["set_debrids"](cfg, {**ENV, "REAL_DEBRID_API_KEY": "rd"}))
        self.assertEqual([d.get("proxy") for d in cfg["debrids"]], ["http://debrid-proxy:1080", None])


class LinkExpiryTests(unittest.TestCase):
    def test_torbox_links_are_renewed_before_they_expire(self):
        # TorBox opens a link for 3 hours; Decypharr's default keeps it 3 days. Real-Debrid's tuning is left alone.
        cfg = config([])
        cfg["debrids"][0]["auto_expire_links_after"] = "3d"
        cfg["debrids"].append({"provider": "realdebrid", "name": "Real-Debrid", "api_key": "rd",
                               "auto_expire_links_after": "2d"})
        env = {**ENV, "REAL_DEBRID_API_KEY": "rd"}
        self.assertTrue(setup["set_debrids"](cfg, env))
        self.assertEqual([d["auto_expire_links_after"] for d in cfg["debrids"]], ["1h", "2d"])
        self.assertFalse(setup["set_debrids"](copy.deepcopy(cfg), env))


class RestartTests(unittest.TestCase):
    """After Decypharr's restart: every container holding its mount, then wait until they're up."""

    def test_the_readers_are_every_running_container_with_the_mount(self):
        # A fixed list goes stale: a reader missing from it is restarted by the mount watch mid-setup.
        def run(cmd, **kwargs):
            if cmd[:2] == ["docker", "ps"]:
                return subprocess.CompletedProcess(cmd, 0, "sonarr\nntfy\ndecypharr\narr-recovery\n", "")
            self.assertNotIn("decypharr", cmd)
            return subprocess.CompletedProcess(cmd, 0, json.dumps([
                {"Name": "/sonarr", "Mounts": [{"Destination": "/srv/debrid"}]},
                {"Name": "/ntfy", "Mounts": [{"Destination": "/var/cache/ntfy"}]},
                {"Name": "/arr-recovery", "Mounts": [{"Destination": "/srv/debrid"}]}]), "")
        self.assertEqual(setup["mount_readers"]("/srv/debrid", run), ["arr-recovery", "sonarr"])

    def answers(self, *rounds):
        asked, rounds = [], list(rounds)
        def run(cmd, **kwargs):
            asked.append(cmd[4:])
            return subprocess.CompletedProcess(cmd, 0, rounds.pop(0), "")
        return asked, run

    def test_waits_until_healthy_or_running_without_a_health_check(self):
        asked, run = self.answers("/jellyfin starting\n/radarr running\n", "/jellyfin healthy\n")
        sleeps = []
        setup["wait_ready"](["jellyfin", "radarr"], run, sleeps.append)
        self.assertEqual(asked, [["jellyfin", "radarr"], ["jellyfin"]])
        self.assertEqual(sleeps, [5])

    def test_gives_up_naming_who_isnt_ready(self):
        asked, run = self.answers(*["/arr-recovery unhealthy\n"] * 3)
        with self.assertRaisesRegex(RuntimeError, "arr-recovery"):
            setup["wait_ready"](["arr-recovery"], run, lambda s: None, tries=3)


class ArrTests(unittest.TestCase):
    def test_every_arr_with_a_key_is_listed_and_ui_options_kept(self):
        cfg = config([])
        cfg["arrs"] = [{"name": "sonarr", "host": "http://old:1", "token": "old", "skip_repair": True},
                       {"name": "whisparr", "host": "http://whisparr:6969", "token": "w"}]
        env = {**ENV, "SONARR_API_KEY": "s", "RADARR_API_KEY": "r"}
        self.assertTrue(setup["set_debrids"](cfg, env))
        self.assertEqual(cfg["arrs"], [
            {"name": "sonarr", "host": "http://sonarr:8989", "token": "s", "skip_repair": True},
            {"name": "radarr", "host": "http://radarr:7878", "token": "r", "skip_repair": False,
             "selected_debrid": "", "source": ""},
            {"name": "whisparr", "host": "http://whisparr:6969", "token": "w"}])
        again = copy.deepcopy(cfg)
        self.assertFalse(setup["set_debrids"](again, env))
        self.assertEqual(again, cfg)


class QueueCleanupTests(unittest.TestCase):
    def test_default_rules_are_kept_with_no_action(self):
        cfg = config([{"id": "matched_by_id", "match": "Matched to series/movie by ID", "action": "import"},
                      {"id": "no_eligible_files", "match": "No files", "action": "blacklist_research"},
                      {"id": "not_grabbed", "match": "Not grabbed"}])
        self.assertTrue(setup["set_debrids"](cfg, ENV))
        self.assertEqual(cfg["queue_cleanup"]["rules"], [
            {"id": "matched_by_id", "match": "Matched to series/movie by ID"},
            {"id": "no_eligible_files", "match": "No files"}, {"id": "not_grabbed", "match": "Not grabbed"}])
        again = copy.deepcopy(cfg)
        self.assertFalse(setup["set_debrids"](again, ENV))
        self.assertEqual(again, cfg)

    def test_missing_rules_are_written_out_so_defaults_dont_return(self):
        cfg = config([])
        del cfg["queue_cleanup"]
        setup["set_debrids"](cfg, ENV)
        rules = cfg["queue_cleanup"]["rules"]
        self.assertEqual([r["id"] for r in rules], setup["QUEUE_CLEANUP_RULES"])
        self.assertFalse(any(r.get("action") for r in rules))
