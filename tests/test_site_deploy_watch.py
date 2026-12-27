"""What scripts/site-deploy-watch.py tells the phone about a site's deploys, against a fake Cloudflare."""
import runpy
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
script = runpy.run_path(str(ROOT / "scripts/site-deploy-watch.py"))
ENV = {"SITE_DEPLOY_ACCOUNT": "acct", "SITE_DEPLOY_PROJECT": "site", "SITE_DEPLOY_TOKEN": "t",
       "SITE_DEPLOY_NAME": "example.com"}
NOW = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc).timestamp()


class FakeCloudflare:
    """Pages' deployments list in the shape the API answers with: newest first."""

    def __init__(self):
        self.deployments, self.down, self.tokens = [], False, set()

    def push(self, id, commit_message, stage="deploy", status="success", minutes_ago=5):
        created = datetime.fromtimestamp(NOW - minutes_ago * 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        self.deployments.insert(0, {
            "id": id, "environment": "production", "created_on": created, "url": f"https://{id}.site.pages.dev",
            "latest_stage": {"name": stage, "status": status, "ended_on": created},
            "deployment_trigger": {"type": "github:push",
                                   "metadata": {"branch": "main", "commit_hash": f"{id}sha",
                                                "commit_message": commit_message}},
            "source": {"type": "github", "config": {"owner": "owner", "repo_name": "repo"}}})
        return self.deployments[0]

    def __call__(self, path, token):
        self.tokens.add(token)
        if self.down:
            raise OSError("HTTP Error 503: Service Unavailable")
        assert path == "accounts/acct/pages/projects/site/deployments?env=production&per_page=25", path
        return self.deployments


class SiteDeployWatchTests(unittest.TestCase):
    def setUp(self):
        self.cf, self.state, self.sent = FakeCloudflare(), {}, []

    def run_watch(self, minutes_later=0):
        before = len(self.sent)
        script["watch"](ENV, self.state, NOW + minutes_later * 60, self.sent.append, api=self.cf)
        return self.sent[before:]

    def test_first_run_tells_only_the_newest_deploy(self):
        self.cf.push("a1", "Old change (#1)", minutes_ago=600)
        self.cf.push("b2", "Real 404 page (#15)\n\nbody")
        [m] = self.run_watch()
        self.assertEqual((m["title"], m["group"], m["priority"]), ("example.com is live: Real 404 page", "log", 2))
        self.assertEqual(m["click"], "https://github.com/owner/repo/pull/15")
        self.assertEqual(self.cf.tokens, {"t"})

    def test_each_deploy_is_told_once_oldest_first(self):
        self.cf.push("a1", "First (#1)")
        self.run_watch()
        self.cf.push("b2", "Merge pull request #2 from owner/feat/x\n\nSecond, merged")
        self.cf.push("c3", "Third, pushed straight to main")
        told = self.run_watch()
        self.assertEqual([(m["title"], m["click"]) for m in told], [
            ("example.com is live: Second, merged", "https://github.com/owner/repo/pull/2"),
            ("example.com is live: Third, pushed straight to main", "https://github.com/owner/repo/commit/c3sha")])
        self.assertEqual(self.run_watch(5), [])

    def test_a_deploy_still_building_waits_and_holds_the_ones_after_it(self):
        self.cf.push("a1", "First (#1)")
        self.run_watch()
        building = self.cf.push("b2", "Building (#2)", stage="build", status="active")
        self.cf.push("c3", "Done (#3)")
        self.assertEqual(self.run_watch(), [])
        building["latest_stage"] = {"name": "deploy", "status": "success"}
        self.assertEqual([m["title"] for m in self.run_watch(5)], ["example.com is live: Building",
                                                                   "example.com is live: Done"])

    def test_a_failed_deploy_is_a_problem_and_the_next_success_replaces_it(self):
        self.cf.push("a1", "First (#1)")
        self.run_watch()
        self.cf.push("b2", "Broken build (#2)", stage="build", status="failure")
        [failed] = self.run_watch()
        self.assertEqual((failed["title"], failed["group"], failed["priority"]),
                         ("example.com didn't deploy: Broken build", "problems", 4))
        self.assertIn("build step failed", failed["message"])
        self.assertIn("[Build log](https://dash.cloudflare.com/acct/pages/view/site/b2)", failed["message"])
        self.assertEqual((self.state["failed"], self.state["at"]), (True, "2026-11-17T11:55:00.000000Z"))
        self.cf.push("c3", "Fix the build (#3)")
        [back] = self.run_watch(5)
        self.assertEqual((back["title"], back["group"], back["priority"]), ("example.com deploys again", "problems", 2))
        self.assertEqual(back["sequence_id"], failed["sequence_id"])
        self.cf.push("d4", "Next (#4)")
        self.assertEqual(self.run_watch(10)[0]["group"], "log")

    def test_skipped_cancelled_and_stuck_deploys_are_passed_over_quietly(self):
        self.cf.push("a1", "First (#1)")
        self.run_watch()
        self.cf.push("b2", "Skipped (#2)", stage="queued", status="skipped")
        self.cf.push("c3", "Superseded (#3)", stage="build", status="canceled")
        self.cf.push("d4", "Stuck in the queue (#4)", stage="queued", status="idle")
        self.assertEqual(self.run_watch(), [])
        self.cf.push("e5", "Newest (#5)")
        self.assertEqual([m["title"] for m in self.run_watch(61)], ["example.com is live: Newest"])

    def test_cloudflare_failing_is_one_problem_after_an_hour_then_its_back_message(self):
        self.cf.push("a1", "First (#1)")
        self.run_watch()
        self.cf.down = True
        self.assertEqual(self.run_watch(5) + self.run_watch(30), [])
        [alert] = self.run_watch(65)
        self.assertEqual((alert["title"], alert["group"]), ("Can't check example.com's deploys", "problems"))
        self.assertEqual(self.run_watch(70) + self.run_watch(200), [])
        self.cf.down = False
        self.cf.push("b2", "While down (#2)", minutes_ago=-100)
        back, deploy = self.run_watch(205)
        self.assertEqual((back["title"], back["priority"], back["sequence_id"]),
                         ("example.com's deploys are watched again", 2, alert["sequence_id"]))
        self.assertEqual(deploy["title"], "example.com is live: While down")
        self.assertEqual(self.state, {"last": "b2", "failed": False, "at": "2026-11-17T13:40:00.000000Z"})

    def test_a_message_ntfy_refuses_is_sent_again_next_run(self):
        self.cf.push("a1", "First (#1)")

        def refuse(m):
            raise OSError("ntfy is down")
        with self.assertRaises(OSError):
            script["watch"](ENV, self.state, NOW, refuse, api=self.cf)
        self.assertNotIn("last", self.state)
        self.assertEqual(len(self.run_watch()), 1)


    def test_the_smoke_check_goes_through_warp_only_when_the_address_is_blocked_here(self):
        block = script["block"]
        observe, proxy = block["observe"], block["warp_proxy"]
        self.addCleanup(block.update, observe=observe, warp_proxy=proxy)
        block["warp_proxy"] = lambda: ("172.18.0.15", 1080)
        for through_warp, expected in ((True, "http://172.18.0.15:1080"), (False, None)):
            asked = []

            def reach(host, ip, proxy=None, path="/"):
                asked.append((host, path))
                return bool(proxy) and through_warp
            block["observe"] = lambda hosts, proxy: observe(hosts, proxy, resolve=lambda host: ["203.0.113.7"], reach=reach)
            self.assertEqual(script["smoke_route"]("https://abc123.site.pages.dev"), expected)
            self.assertEqual(set(asked), {("abc123.site.pages.dev", "/")})

    def test_smoke_checks_only_the_latest_live_version_and_reports_recovery(self):
        checks = []

        def smoke(command, url):
            checks.append((command, url))
            return (False, "blocked by CSP") if len(checks) == 1 else (True, "")

        def watch():
            script["watch"]({**ENV, "SITE_DEPLOY_SMOKE": "/check"}, self.state, NOW, self.sent.append,
                            api=self.cf, smoke=smoke)

        self.cf.push("a1", "First")
        self.run_watch()
        self.cf.push("b2", "Superseded")
        self.cf.push("c3", "Broken page")
        watch()
        watch()
        self.assertEqual(checks, [("/check", "https://c3.site.pages.dev")])
        failed = self.sent[-2]
        self.assertEqual((failed["title"], failed["priority"], failed["click"]),
                         ("example.com didn't pass its check", 4, "https://c3.site.pages.dev"))
        self.assertEqual(failed["message"], "blocked by CSP")
        self.cf.push("d4", "Fixed page")
        watch()
        self.assertEqual(self.sent[-2]["title"], "example.com passes its check again")
        self.assertEqual(self.sent[-2]["sequence_id"], failed["sequence_id"])

    def test_smoke_command_distinguishes_site_failure_from_runner_failure(self):
        url = "https://a1.site.pages.dev"
        with tempfile.TemporaryDirectory() as directory:
            command = Path(directory) / "check"
            command.touch(mode=0o755)
            for code, expected in [(0, True), (10, False), (1, None)]:
                command.write_text(f"#!/bin/sh\nprintf '%s' \"$1\"\nexit {code}\n")
                self.assertEqual(script["smoke_check"](str(command), url, route=lambda u: None), (expected, url))

    def test_a_preview_address_blocked_here_is_checked_through_warp(self):
        url = "https://a1.site.pages.dev"
        with tempfile.TemporaryDirectory() as directory:
            command = Path(directory) / "check"
            command.write_text("#!/bin/sh\nprintf '%s' \"$SITE_DEPLOY_SMOKE_PROXY\"\n")
            command.chmod(0o755)
            self.assertEqual(script["smoke_check"](str(command), url, route=lambda u: "http://172.18.0.15:1080"),
                             (True, "http://172.18.0.15:1080"))
            self.assertEqual(script["smoke_check"](str(command), url, route=lambda u: None), (True, ""))


if __name__ == "__main__":
    unittest.main()
