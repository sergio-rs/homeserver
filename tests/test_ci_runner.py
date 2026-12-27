"""The ci-runner module: doctor refuses a repository that isn't private and a host without the jobs'
firewall rule, the token stays out of the containers where jobs run, and the rule matches their networks."""
import io
import json
import os
import re
import runpy
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
hs = runpy.run_path(str(ROOT / "homeserver"))
COMPOSE = (ROOT / "stacks/ci-runner/compose.yaml").read_text()
BOOTSTRAP = (ROOT / "scripts/bootstrap-host.sh").read_text()
ENV = {"COMPOSE_PROFILES": "ci-runner", "CI_RUNNER_REPO": "you/app", "CI_RUNNER_TOKEN": "t0ken", "CI_RUNNER_CPUS": "2-3"}


def github(answers):
    """A urlopen that answers per repository: a dict is the JSON body, an int an HTTP error, an exception is raised."""
    def urlopen(request, timeout=None):
        assert request.get_header("Authorization") == "Bearer t0ken"
        answer = answers[request.full_url.removeprefix("https://api.github.com/repos/")]
        if isinstance(answer, int):
            raise urllib.error.HTTPError(request.full_url, answer, "", {}, None)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(json.dumps(answer).encode())
    return urlopen


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.active = True  # the unit that loads the rules
        self.firewall = Path(self.dir.name) / "homeserver-firewall.nft"
        self.firewall.write_text(re.search(r"homeserver-firewall\.nft <<'EOF2'\n(.*?)\nEOF2", BOOTSTRAP, re.S).group(1))

    def problems(self, answers, **env):
        return hs["ci_runner_problems"]({**ENV, **env}, github(answers), self.firewall, active=lambda unit: self.active)

    def test_a_private_repository_passes(self):
        self.assertEqual(self.problems({"you/app": {"private": True}}), [])

    def test_a_public_repository_is_an_error_that_says_why(self):
        (level, message, fix), = self.problems({"you/app": {"private": False}})
        self.assertEqual(level, "error")
        self.assertIn("you/app is a public repository: a stranger's pull request could run code on this server", message)
        self.assertIn("./homeserver env set CI_RUNNER_REPO", fix)

    def test_the_second_repository_is_checked_only_with_its_extra(self):
        answers = {"you/app": {"private": True}, "you/site": {"private": False}}
        self.assertEqual(self.problems(answers, CI_RUNNER_2_REPO="you/site"), [])
        (level, message, fix), = self.problems(answers, CI_RUNNER_2_REPO="you/site", COMPOSE_PROFILES="ci-runner,second-repo")
        self.assertEqual((level, message[:34]), ("error", "you/site is a public repository: a"))
        self.assertIn("CI_RUNNER_2_REPO", fix)
        (level, message, _), = self.problems(answers, COMPOSE_PROFILES="ci-runner,second-repo")
        self.assertEqual((level, message), ("error", "CI_RUNNER_2_REPO is empty in .env"))

    def test_a_repository_or_a_token_github_does_not_know_is_an_error(self):
        (level, message, _), = self.problems({"you/app": 404})
        self.assertEqual(level, "error")
        self.assertIn("GitHub shows no repository you/app to the CI runner's token", message)
        (level, message, _), = self.problems({"you/app": 401}, CI_RUNNER_2_REPO="you/site", COMPOSE_PROFILES="ci-runner,second-repo")
        self.assertEqual((level, message), ("error", "GitHub rejects the CI runner's token: it is wrong or it has expired"))

    def test_github_out_of_reach_is_a_warning_not_a_pass(self):
        for answer in (urllib.error.URLError("no route to host"), TimeoutError("timed out"), 403, 503, ["not", "an", "object"]):
            with self.subTest(answer=answer):
                (level, message, _), = self.problems({"you/app": answer})
                self.assertEqual(level, "warn")
                self.assertIn("Couldn't check that you/app is a private repository", message)

    def test_a_value_that_is_no_owner_and_name_never_reaches_github(self):
        (level, message, _), = self.problems({}, CI_RUNNER_REPO="you/app/../../user")
        self.assertEqual((level, message), ("error", "CI_RUNNER_REPO is 'you/app/../../user', which is no owner/name"))

    def test_a_host_without_the_jobs_firewall_rule_is_an_error(self):
        answers = {"you/app": {"private": True}}
        self.firewall.write_text('table inet homeserver {\n  chain input {\n    tcp dport 8080 iifname != "lo" drop\n  }\n}\n')
        (level, message, fix), = self.problems(answers)
        self.assertEqual(level, "error")
        self.assertIn("CI jobs could reach your home network", message)
        self.assertIn("sudo scripts/bootstrap-host.sh", fix)
        self.firewall.unlink()
        self.assertEqual([p[0] for p in self.problems(answers)], ["error"])

    def test_a_rule_in_the_file_that_did_not_load_is_an_error_too(self):
        self.active = False
        (level, message, fix), = self.problems({"you/app": {"private": True}})
        self.assertEqual(level, "error")
        self.assertIn("the firewall rule for them isn't loaded", message)
        self.assertIn("sudo systemctl restart homeserver-firewall", fix)
        self.active = None  # loaded without the unit, as the runbook lets a person do: doctor's warnings don't stop up
        (level, message, _), = self.problems({"you/app": {"private": True}})
        self.assertEqual(level, "warn")
        self.assertIn("only root can look", message)

    def test_doctor_reports_them_under_the_module(self):
        env_path = Path(self.dir.name) / ".env"
        env_path.write_text("")
        with mock.patch.dict(hs["check"].__globals__, {"ci_runner_problems": lambda env: [("warn", "a problem", "a fix")]}):
            found = hs["check"](hs["load_modules"](), {**ENV, "CI_RUNNER_TOKEN": ""}, env_path, docker=False)
            off = hs["check"](hs["load_modules"](), {**ENV, "COMPOSE_PROFILES": ""}, env_path, docker=False)
        mine = [(p["level"], p["message"], p["fix"]) for p in found if p["module"] == "ci-runner"]
        self.assertIn(("warn", "a problem", "a fix"), mine)
        self.assertIn("A GitHub token that can add the runner: not set yet", [message for _, message, _ in mine])
        self.assertEqual([p for p in off if p["module"] == "ci-runner"], [])


class ModuleFilesTests(unittest.TestCase):
    def services(self):
        body = COMPOSE.split("\nservices:\n", 1)[1].split("\nvolumes:\n", 1)[0]
        return {re.match(r"\s*([a-z0-9-]+):", block).group(1): block for block in re.split(r"\n  (?=[a-z0-9-]+:\n)", "\n" + body) if block.strip()}

    def test_only_the_register_container_gets_the_token(self):
        services = self.services()
        self.assertEqual(set(services), {"ci-runner-register", "ci-runner", "ci-runner-2"})
        self.assertEqual([name for name, block in services.items() if "CI_RUNNER_TOKEN" in block], ["ci-runner-register"])

    def test_the_token_reaches_curl_on_standard_input_never_as_an_argument(self):
        # register.sh up to its loop, serving one folder once, with a curl and a jq that record.
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "wanted").touch()
            (tmp / "curl").write_text('#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$LOG/argv"\ncat >> "$LOG/stdin"\n')
            (tmp / "jq").write_text('#!/bin/sh\ncat >/dev/null\n[ "$2" = .private ] && echo true || echo registration-token\n')
            for name in ("curl", "jq"):
                (tmp / name).chmod(0o755)
            script = (ROOT / "stacks/ci-runner/register.sh").read_text().split("\nwhile sleep", 1)[0]
            r = subprocess.run(["bash", "-c", script + '\nserve "$LOG" you/app\n'], capture_output=True, text=True,
                               env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "LOG": str(tmp), "ACCESS_TOKEN": "t0ken-s3cret"})
            self.assertEqual((r.returncode, r.stdout), (0, "Gave the runner of you/app a registration token.\n"), r.stderr)
            self.assertEqual((tmp / "token").read_text(), "registration-token")
            argv = (tmp / "argv").read_text()
            self.assertIn("https://api.github.com/repos/you/app/actions/runners/registration-token", argv)
            self.assertNotIn("t0ken-s3cret", argv)
            self.assertEqual((tmp / "stdin").read_text(), "Authorization: Bearer t0ken-s3cret\n" * 2)

    def test_a_runner_shares_only_its_own_folder_with_the_register_container(self):
        services = self.services()
        self.assertIn("ci-runner-registration:/registration/1", services["ci-runner-register"])
        self.assertIn("ci-runner-2-registration:/registration/2", services["ci-runner-register"])
        self.assertEqual(re.findall(r"^      - (\S+)$", services["ci-runner"], re.M), ["ci-runner-registration:/registration"])
        self.assertEqual(re.findall(r"^      - (\S+)$", services["ci-runner-2"], re.M), ["ci-runner-2-registration:/registration"])

    def test_every_network_has_a_bridge_name_the_firewall_rule_matches(self):
        networks = COMPOSE.split("\nnetworks:\n", 1)[1]
        names = re.findall(r"^  ([a-z0-9-]+):\n    driver_opts:\n      com\.docker\.network\.bridge\.name: (\S+)$", networks, re.M)
        self.assertEqual(sorted(n for n, _ in names), sorted(set(re.findall(r"networks: \[([a-z0-9-]+)\]", COMPOSE))))
        for _, bridge in names:
            with self.subTest(bridge):
                self.assertRegex(bridge, r"^hs-ci[a-z0-9-]{0,10}$")  # an interface name holds 15 characters
        rules = re.search(r"homeserver-firewall\.nft <<'EOF2'\n(.*?)\nEOF2", BOOTSTRAP, re.S).group(1)
        self.assertIn('iifname "hs-ci*" drop', rules.split("chain forward")[0])
        forward = rules.split("chain forward")[1]
        for net in ("10.0.0.0/8", "100.64.0.0/10", "172.16.0.0/12", "192.168.0.0/16"):
            self.assertRegex(forward, rf'iifname "hs-ci\*" ip daddr \{{[^}}]*{re.escape(net)}[^}}]*\}} drop')


if __name__ == "__main__":
    unittest.main()
