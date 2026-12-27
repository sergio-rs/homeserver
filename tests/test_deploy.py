"""scripts/deploy.py: from the files a commit changed, what to recreate, rebuild, restart or leave to a
person; and when the containers it touched count as healthy."""
import json
import os
import runpy
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

deploy = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/deploy.py"))
version = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/version.py"))
plan, sources, touched, verdict = deploy["plan"], deploy["sources"], deploy["touched"], deploy["verdict"]
ROOT, SETTLE, TRIES = deploy["ROOT"], deploy["SETTLE"], deploy.get("TRIES", 3)
SERVICES = {
    "arr-recovery": {"mounts": ["services/arr-recovery"], "build": None},
    "arr-agent": {"mounts": [], "build": "services/arr-agent"},
    "backrest": {"mounts": ["scripts/immich-dump.sh"], "build": "services/backrest"},
    "homepage": {"mounts": ["config/homepage"], "build": None},
    "sonarr": {"mounts": [], "build": None},
}
TARGETS = {"arr-init", "seerr-init", "monitoring-init", "up"}
NOW = 1_800_000_000


class PlanTests(unittest.TestCase):
    def test_a_new_image_tag_is_compose_up(self):
        steps = plan(["stacks/media/compose.yaml"], SERVICES, TARGETS)
        self.assertEqual(steps, {"compose": True, "build": [], "restart": [], "manual": []})

    def test_the_owner_override_is_compose_up(self):
        for file in ("compose.override.yaml", "local/compose.override.yaml"):  # the second: kept in the own folder's repository
            self.assertTrue(plan([file], SERVICES, TARGETS)["compose"], file)

    def test_mounted_code_and_config_restart_their_service(self):
        steps = plan(["services/arr-recovery/app.py", "config/homepage/services.yaml", "scripts/immich-dump.sh"],
                     SERVICES, TARGETS)
        self.assertEqual(steps["restart"], ["arr-recovery", "homepage", "backrest"])
        self.assertFalse(steps["compose"])

    def test_a_build_context_is_rebuilt_not_just_restarted(self):
        steps = plan(["services/arr-agent/Dockerfile", "services/backrest/Dockerfile", "scripts/immich-dump.sh"],
                     SERVICES, TARGETS)
        self.assertEqual(steps["build"], ["arr-agent", "backrest"])
        self.assertEqual(steps["restart"], [])

    def test_kuma_checks_wait_for_monitoring_init(self):
        for checks in ("config/monitoring/monitors.json", "local/monitors.json"):
            self.assertEqual(deploy["plan"]([checks], SERVICES, TARGETS)["manual"], ["make monitoring-init"])

    def test_a_servers_own_host_steps_are_left_to_a_person_too(self):
        steps = plan(["local/host.sh", "local/scripts/library-timers.sh"], SERVICES, TARGETS)
        self.assertEqual(steps["manual"], ["sudo local/scripts/library-timers.sh", "sudo scripts/bootstrap-host.sh"])

    def test_init_scripts_and_bootstrap_are_left_to_a_person(self):
        steps = plan(["scripts/arr-init.py", "scripts/seerr-init.py", "scripts/photos-init.py",
                      "scripts/bootstrap-host.sh", "scripts/archive-import-timers.sh"], SERVICES, TARGETS)
        self.assertEqual(steps["manual"], ["make arr-init", "make seerr-init", "scripts/photos-init.py",
                                           "sudo scripts/archive-import-timers.sh", "sudo scripts/bootstrap-host.sh"])
        self.assertEqual((steps["compose"], steps["build"], steps["restart"]), (False, [], []))

    def test_docs_tests_and_host_scripts_need_nothing(self):
        steps = plan(["docs/runbook.md", "tests/test_deploy.py", "scripts/mount-watch.py", "renovate.json"],
                     SERVICES, TARGETS)
        self.assertEqual(steps, {"compose": False, "build": [], "restart": [], "manual": []})

    def test_a_prefix_is_a_folder_not_a_name_start(self):
        steps = plan(["services/arr-recovery-old/x.py"], SERVICES, TARGETS)
        self.assertEqual(steps["restart"], [])


class UpTests(unittest.TestCase):
    def test_a_dead_debrid_mount_is_cleared_and_up_tried_again(self):
        import subprocess
        calls = []

        def run(cmd, **kwargs):
            calls.append(cmd[:3])
            if cmd[:2] == ["docker", "compose"] and len([c for c in calls if c[:2] == ["docker", "compose"]]) == 1:
                raise subprocess.CalledProcessError(1, cmd, "", "invalid mount config for type \"bind\": stat "
                                                    "/srv/debrid: transport endpoint is not connected")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        real = deploy["subprocess"].run
        for env, mount in (({}, "/srv/debrid"), ({"DEBRID_MOUNT": "/home/you/homeserver-data/debrid"}, "/home/you/homeserver-data/debrid")):
            calls.clear()
            deploy["up"].__globals__["subprocess"].run = run
            try:
                with mock.patch.dict(deploy["ntfy"], load_env=lambda: env):
                    deploy["up"]("--remove-orphans")
            finally:
                deploy["up"].__globals__["subprocess"].run = real
            self.assertEqual(calls, [["docker", "compose", "up"], ["fusermount3", "-uz", mount], ["docker", "compose", "up"]],
                             "the mount .env names, wherever init put the data")


class SourcesTests(unittest.TestCase):
    def test_repo_mounts_and_build_contexts_from_compose_config(self):
        config = {"services": {
            "arr-recovery": {"volumes": [{"type": "bind", "source": f"{ROOT}/services/arr-recovery"},
                                         {"type": "bind", "source": "/srv/appdata/arr-recovery"},
                                         {"type": "volume", "source": "data"}]},
            "arr-agent": {"build": {"context": f"{ROOT}/services/arr-agent"}},
            "sonarr": {}}}
        self.assertEqual(sources(config), {
            "arr-recovery": {"mounts": ["services/arr-recovery"], "build": None},
            "arr-agent": {"mounts": [], "build": "services/arr-agent"},
            "sonarr": {"mounts": [], "build": None}})


class ConfigCheckTests(unittest.TestCase):
    SERVICES = {"homeassistant": {"mounts": ["local/homeassistant"], "build": None}, **SERVICES}
    NOTHING = {"compose": False, "build": [], "restart": [], "manual": []}

    def check(self, steps, says, code=0, services=None):
        calls = []

        def run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, code, says, "")
        with mock.patch.object(deploy["subprocess"], "run", run):
            deploy["check_configs"](steps, self.SERVICES if services is None else services)
        return calls

    def test_new_packages_are_checked_in_a_container_of_their_own(self):
        steps = plan(["local/homeassistant/litter-box/cat_litter.yaml"], self.SERVICES, TARGETS)
        self.assertEqual(steps["restart"], ["homeassistant"])
        (cmd,) = self.check(steps, "\x1b[1mTesting configuration at /config\x1b[0m\n")
        self.assertEqual(cmd[:4], ["docker", "compose", "run", "--rm"])
        self.assertIn("tsdproxy.enable=false", cmd, "never a second ha.<tailnet>")
        self.assertIn("check_config", cmd)

    def test_a_partial_config_is_refused_though_check_config_exits_0(self):
        for says in ("General Errors:\n  - HA_URL\n\x1b[1;37mSuccessful config (partial)\x1b[0m\n",
                     "ERROR:homeassistant.components.automation:Automation with ID 'x' could not be validated\n",
                     "Failed config\n"):
            with self.subTest(says), self.assertRaises(subprocess.CalledProcessError) as refused:
                self.check({**self.NOTHING, "restart": ["homeassistant"]}, says)
            self.assertNotIn("\x1b", refused.exception.stdout)
            self.assertEqual(refused.exception.cmd, ["homeassistant's config check"])

    def test_only_when_the_service_is_on_and_would_restart(self):
        self.assertEqual(self.check(self.NOTHING, "Failed config"), [], "docs, tests: nothing restarts")
        self.assertEqual(len(self.check({**self.NOTHING, "compose": True}, "")), 1, "a compose change may recreate it")
        self.assertEqual(self.check({**self.NOTHING, "compose": True}, "Failed config", services=SERVICES), [],
                         "a server without Home Assistant")


class HealthTests(unittest.TestCase):
    def state(self, status="running", health="", started=NOW - 600, restarts=0):
        return {"status": status, "health": health, "started": started, "restarts": restarts}

    def test_touched_are_the_new_recreated_or_restarted(self):
        before = {"a": ("1", "t1"), "b": ("2", "t2"), "c": ("3", "t3")}
        after = {"a": ("1", "t1"), "b": ("9", "t9"), "c": ("3", "t4"), "d": ("4", "t5")}
        self.assertEqual(touched(before, after), ["b", "c", "d"])

    def test_healthy_or_settled(self):
        self.assertEqual(verdict({"a": self.state(health="healthy"), "b": self.state()}, NOW), "ok")

    def test_waits_for_a_health_check_or_a_fresh_start(self):
        self.assertEqual(verdict({"a": self.state(health="starting")}, NOW), "wait")
        self.assertEqual(verdict({"a": self.state(started=NOW - SETTLE + 5)}, NOW), "wait")
        self.assertEqual(verdict({"a": self.state(status="restarting")}, NOW), "wait")
        self.assertEqual(verdict({"a": self.state(health="unhealthy")}, NOW), "wait")

    def test_an_exited_container_is_bad_at_once(self):
        self.assertEqual(verdict({"a": self.state(), "b": self.state(status="exited")}, NOW), "bad")


FAKE_DOCKER = """#!/bin/sh
[ -z "$DOCKER_LOG" ] || echo "$*" >> "$DOCKER_LOG"
case " $* " in *" ${DOCKER_CUT_ON:-never} "*) kill -TERM $PPID; sleep 1 ;; esac  # the unit's timeout ends the updater here
case "$*" in *"${DOCKER_CUT_BACK:-never}"*)  # the same while it goes back: after an `up`, on the version before
  [ "$(git rev-parse HEAD)" = "$DOCKER_OLD" ] && [ "$(grep -c ' up ' "$DOCKER_LOG")" -ge 1 ] && { kill -TERM $PPID; sleep 1; } ;; esac
case " $* " in *" ${DOCKER_DIES_ON:-never} "*) touch "$DOCKER_DOWN" ;; esac
case " $* " in *" up "*) [ ! -e "${DOCKER_PULL_REFUSED:-/nonexistent}" ] || {  # as Docker Hub when it rate-limits a pull
  echo "Error response from daemon: error from registry: retry-after: 602.066µs, allowed: 44000/minute" >&2; exit 1; } ;; esac
if [ -e "$DOCKER_DOWN" ]; then  # as the CLI while the daemon restarts: only what reads files still works
  case " $* " in *" config "*) ;; *) echo "Cannot connect to the Docker daemon. Is the docker daemon running?" >&2; exit 1 ;; esac
fi
if [ "$1" = compose ] && grep -q '^COMPOSE_FILE=.*local/compose.yaml' .env; then  # as Compose: an include that is gone fails every command
  for file in $(sed -n 's/^ *- *//p' local/compose.yaml); do
    [ -f "$file" ] || { echo "open $PWD/$file: no such file or directory" >&2; exit 1; }
  done
fi
# As Compose with a version whose container can't start (DOCKER_BAD, a commit): its `up` leaves that container
# behind (DOCKER_LEFT), and while it is there every `up` recreates it with its mounts and fails the same way.
case " $* " in *" up "*)
  [ -z "$DOCKER_BAD" ] || [ "$(git rev-parse HEAD)" != "$DOCKER_BAD" ] || echo "$DOCKER_BAD" > "$DOCKER_LEFT"
  [ ! -e "$DOCKER_LEFT" ] || { echo 'error mounting "/srv/music" to rootfs at "/music/Library": read-only file system' >&2; exit 1; } ;;
esac
case " $* " in
  *" rm -f left "*) rm "$DOCKER_LEFT" ;;
  *" config --hash "*) echo "navidrome $(git rev-parse HEAD)" ;;
  *config-hash*) [ ! -e "$DOCKER_LEFT" ] || echo "left navidrome $(cat "$DOCKER_LEFT")" ;;
  *" config --format json "*) if [ -n "$DOCKER_CONFIG_JSON" ]; then echo "$DOCKER_CONFIG_JSON"; else echo '{"services": {}}'; fi ;;
  *" ps "*) if [ -n "$DOCKER_JELLYFIN" ]; then echo c1; elif [ -e "$DOCKER_LEFT" ]; then echo left; else echo '[]'; fi ;;
  *" run "*) echo "$DOCKER_RUN_SAYS" ;;
  # DOCKER_JELLYFIN: there are two containers, made anew by each `up`. Jellyfin runs before the first one, and
  # after that on these commits only. Bazarr is broken from before the update to the end.
  *RestartCount*) state=exited
    grep -q ' up ' "$DOCKER_LOG" || state=running
    case " $DOCKER_JELLYFIN " in *" $(git rev-parse HEAD) "*) state=running ;; esac
    for one in jellyfin:$state bazarr:exited; do
      case " $* " in *" /${one%:*} "*|*" ${one%:*} "*) printf '/%s 0 {"Status": "%s", "StartedAt": "2026-01-01T00:00:00Z"}\\n' ${one%:*} ${one#*:} ;; esac
    done ;;
  *StartedAt*) [ -z "$DOCKER_JELLYFIN" ] || for one in jellyfin bazarr; do echo "/$one $one $(grep -c ' up ' "$DOCKER_LOG")"; done ;;
esac
"""



def hs_env(path):
    return runpy.run_path(str(Path(__file__).resolve().parents[1] / "homeserver"))["read_env"](path)

class ReleaseChannelTests(unittest.TestCase):
    """The whole update on real git repositories: an origin with release tags, a server's clone of an
    older one, and a docker that only answers what deploy.py asks."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        repo = Path(__file__).resolve().parents[1]
        origin, self.server, bin_ = self.tmp / "origin", self.tmp / "server", self.tmp / "bin"
        files = subprocess.run(["git", "ls-files", "-z"], cwd=repo, capture_output=True, text=True, check=True).stdout
        for name in filter(None, files.split("\0")):
            if (repo / name).is_file():
                (origin / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(repo / name, origin / name)
        git = lambda cwd, *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd,
                                            capture_output=True, text=True, check=True).stdout.strip()
        self.git = git
        self.origin = origin
        (origin / "config/release-signers").write_text(f"# the release key\n{self.new_key('release')}\n")
        git(origin, "init", "-q", "-b", "main")
        git(origin, "add", "-A")
        git(origin, "commit", "-qm", "first release")
        git(origin, "tag", "v2026.11.1")
        compose = origin / "stacks/media/compose.yaml"
        compose.write_text(compose.read_text() + "# a change\n")
        git(origin, "commit", "-qam", "Jellyfin: a change")
        self.sign("v2026.11.2")
        git(origin, "branch", "stable")  # what release.yml does once the tag passed its checks
        self.release = git(origin, "rev-parse", "HEAD")
        (origin / "README.md").write_text("not released yet\n")
        git(origin, "commit", "-qam", "unreleased")
        git(origin, "tag", "v2026.11.4")  # a tag release.yml hasn't checked yet: stable isn't on it
        git(self.tmp, "clone", "-q", str(origin), str(self.server))
        git(self.server, "reset", "-q", "--hard", "v2026.11.1")
        env = (origin / ".env.example").read_text().replace("APPDATA_DIR=/srv/appdata", f"APPDATA_DIR={self.tmp}/appdata")
        env = env.replace("AUTO_UPDATE=\n", "AUTO_UPDATE=yes\n")
        (self.server / ".env").write_text(env)
        bin_.mkdir()
        (bin_ / "docker").write_text(FAKE_DOCKER)
        (bin_ / "docker").chmod(0o755)
        (self.tmp / "state").mkdir()
        self.env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "STATE_DIRECTORY": str(self.tmp / "state"),
                    "DOCKER_DOWN": str(self.tmp / "docker-down"), "DOCKER_LOG": str(self.tmp / "docker.log")}

    def new_key(self, name):
        """A new SSH key in the test's folder; returns its line for config/release-signers."""
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(self.tmp / name)], check=True)
        return 'releases namespaces="git" ' + " ".join((self.tmp / f"{name}.pub").read_text().split()[:2])

    def sign(self, tag, key="release"):
        self.git(self.origin, "-c", "gpg.format=ssh", "-c", f"user.signingkey={self.tmp / key}", "tag", "-s", tag, "-m", tag)

    def publish(self, tag, key="release", signers=None):
        """One more commit on origin's main, tagged and on stable, as a release (or as someone who
        can push there would fake one). signers: the new text of config/release-signers."""
        self.git(self.origin, "checkout", "-q", "stable")
        (self.origin / "README.md").write_text(f"{tag}\n")
        if signers is not None:
            (self.origin / "config/release-signers").write_text(signers)
        self.git(self.origin, "commit", "-qam", f"what {tag} brings")
        self.sign(tag, key) if key else self.git(self.origin, "tag", tag)
        return self.git(self.origin, "rev-parse", "HEAD")

    def refused(self, target):
        result = self.update()
        self.assertEqual(result["status"], "unverified", result)
        self.assertIn(target[:7], result["message"])
        self.assertEqual(self.git(self.server, "describe", "--tags"), "v2026.11.1", "nothing was installed")
        self.assertFalse((self.tmp / "appdata").exists(), "and nothing of the new version ran")
        self.assertEqual(json.loads((self.tmp / "state/state.json").read_text()), {"unverified": target})

    def update(self, *flags):
        out = subprocess.run([str(self.server / "scripts/deploy.py"), "--json", *flags], cwd=self.server,
                             env=self.env, capture_output=True, text=True, check=True).stdout
        return json.loads(out.splitlines()[-1])

    def set_env(self, line):
        with open(self.server / ".env", "a") as f:
            f.write(line + "\n")

    def test_a_server_moves_to_the_newest_release_not_past_it(self):
        self.assertEqual(self.update("--dry-run")["status"], "available")
        result = self.update()
        self.assertEqual((result["status"], result["version"]), ("updated", "v2026.11.2"))
        self.assertEqual(result["commits"][0].split(" ", 1)[1], "Jellyfin: a change")
        self.assertEqual(self.git(self.server, "rev-parse", "HEAD"), self.release)
        self.assertTrue((self.tmp / "appdata").is_dir(), "init made the new version's folders")
        self.assertEqual(self.update()["status"], "up to date")

    def test_a_server_with_its_own_module_still_updates_and_keeps_it(self):
        made = subprocess.run([str(self.server / "homeserver"), "--json", "new", "notes"], cwd=self.server,
                              env=self.env, capture_output=True, text=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        compose = (self.server / "local/stacks/notes/compose.yaml").read_text()
        self.assertEqual(self.git(self.server, "status", "--porcelain"), "", "local/ is the person's, out of git")
        self.assertEqual((self.update()["status"]), "updated")
        self.assertEqual(self.git(self.server, "rev-parse", "HEAD"), self.release)
        self.assertEqual((self.server / "local/stacks/notes/compose.yaml").read_text(), compose)
        self.assertIn("local/stacks/notes/compose.yaml", (self.server / "local/compose.yaml").read_text())
        self.assertIn("local/compose.yaml", hs_env(self.server / ".env")["COMPOSE_FILE"])

    def test_a_module_folder_deleted_by_hand_does_not_stop_the_update(self):
        for update in (lambda: self.update(), lambda: self.homeserver("update")[1]):  # the timer's, then a person's
            self.git(self.server, "reset", "-q", "--hard", "v2026.11.1")
            (self.tmp / "state/state.json").unlink(missing_ok=True)
            self.assertEqual(self.homeserver("new", "notes")[0], 0)
            shutil.rmtree(self.server / "local/stacks/notes")
            self.assertEqual(update()["status"], "updated")
            self.assertEqual(self.git(self.server, "rev-parse", "HEAD"), self.release)

    def test_auto_update_off_waits_for_a_person(self):
        self.set_env("AUTO_UPDATE=no")
        self.assertEqual(self.update()["status"], "off")
        self.assertEqual(self.update("--now")["status"], "updated")

    def test_nobody_chose_automatic_updates_so_the_timer_waits(self):
        env = self.server / ".env"
        env.write_text(env.read_text().replace("AUTO_UPDATE=yes\n", "AUTO_UPDATE=\n"))
        self.assertEqual(self.update()["status"], "off")
        env.write_text(env.read_text().replace("AUTO_UPDATE=\n", ""))
        self.assertEqual(self.update()["status"], "off")
        self.assertEqual(self.git(self.server, "describe", "--tags"), "v2026.11.1")
        self.assertEqual(self.homeserver("update", "--auto", "on")[0], 0)
        self.assertEqual(self.update()["status"], "updated")

    def homeserver(self, *argv):
        r = subprocess.run([str(self.server / "homeserver"), "--json", *argv], cwd=self.server, env=self.env,
                           capture_output=True, text=True)
        return r.returncode, json.loads(r.stdout)

    def test_homeserver_update_checks_then_installs(self):
        code, found = self.homeserver("update", "--check")
        self.assertEqual((code, found["status"], found["version"]), (0, "available", "v2026.11.2"))
        self.assertEqual(self.git(self.server, "describe", "--tags"), "v2026.11.1", "a check changes nothing")
        code, done = self.homeserver("update")
        self.assertEqual((code, done["status"]), (0, "updated"))
        self.assertEqual(self.homeserver("update")[1]["status"], "up to date")

    def test_an_update_and_changes_list_the_subject_of_each_commit(self):
        self.git(self.origin, "checkout", "-q", "stable")
        compose = self.origin / "stacks/media/compose.yaml"
        compose.write_text(compose.read_text() + "# another change\n")
        self.git(self.origin, "commit", "-qam", "Films start faster\n\n- a list in the commit's body\n")
        self.sign("v2026.11.3")
        notes = ["Films start faster", "Jellyfin: a change"]
        code, found = self.homeserver("update", "--check")
        self.assertEqual((code, found["status"], found["version"], found["notes"]), (0, "available", "v2026.11.3", notes))
        text = subprocess.run([str(self.server / "homeserver"), "update", "--check"], cwd=self.server, env=self.env,
                              capture_output=True, text=True).stderr
        self.assertIn("v2026.11.3 is ready, with 2 changes:", text)
        self.assertIn("Films start faster", text)
        self.assertEqual(self.update()["notes"], notes)
        code, past = self.homeserver("changes", "--last", "2")
        self.assertEqual((code, past["version"]), (0, "v2026.11.3"))
        self.assertEqual([(r["version"], r["notes"]) for r in past["releases"]],
                         [("v2026.11.3", notes[:1]), ("v2026.11.2", notes[1:])])
        self.assertEqual(past["releases"][0]["released"], int(self.git(self.server, "log", "-1", "--format=%ct")))
        self.git(self.server, "commit", "-q", "--allow-empty", "-m", "by hand")  # past the newest release
        newest = self.homeserver("changes", "--last", "1")[1]["releases"]
        self.assertEqual([(r["version"], r["notes"]) for r in newest], [(self.git(self.server, "describe", "--tags"), ["by hand"])])

    def test_a_commit_without_a_message_does_not_stop_an_update(self):
        head = self.git(self.server, "rev-parse", "HEAD")
        self.git(self.server, "commit", "-q", "--allow-empty", "--allow-empty-message", "-m", "")
        self.assertEqual(deploy["changes"](head, "HEAD", repo=self.server)[1], [""])

    def test_homeserver_update_auto_off_is_kept_in_env(self):
        self.assertEqual(self.homeserver("update", "--auto", "off")[0], 0)
        self.assertIn("AUTO_UPDATE=no", (self.server / ".env").read_text())
        self.assertEqual(self.update()["status"], "off")

    def test_before_the_first_release_nothing_happens(self):
        self.git(self.tmp / "origin", "branch", "-D", "stable")
        self.assertEqual(self.update(), {"status": "up to date", "message": "no release yet"})

    def test_an_unsigned_release_is_refused_and_said_once(self):
        target = self.publish("v2026.11.3", key=None)
        self.refused(target)
        self.refused(target)
        code, found = self.homeserver("update")
        self.assertEqual((code, found["status"]), (1, "unverified"))
        self.assertEqual(self.homeserver("update", "--check")[0], 1)
        self.assertEqual(self.git(self.server, "describe", "--tags"), "v2026.11.1")

    def test_the_real_release_installs_after_a_fake_one_took_its_name(self):
        self.refused(self.publish("v2026.11.3", key=None))
        self.git(self.origin, "reset", "-q", "--hard", "v2026.11.2")  # the maintainer puts stable back
        self.git(self.origin, "tag", "-d", "v2026.11.3")
        target = self.publish("v2026.11.3")
        result = self.update()
        self.assertEqual((result["status"], result["version"]), ("updated", "v2026.11.3"), result)
        self.assertEqual(self.git(self.server, "rev-parse", "HEAD"), target)

    def test_the_trusted_keys_are_the_installed_ones_not_the_fetched_ones(self):
        theirs = self.new_key("stranger")
        self.refused(self.publish("v2026.11.3", key="stranger", signers=theirs + "\n"))
        self.assertNotIn(theirs, (self.server / "config/release-signers").read_text())

    def test_the_releases_channel_refuses_a_signed_beta_or_candidate_that_stable_points_at(self):
        for tag in ("v1.0.0-beta.1", "v1.0.0-rc.1"):
            target = self.cut(tag)
            self.git(self.origin, "branch", "-f", "stable", target)
            self.refused(target)
        self.git(self.origin, "tag", "v1.0.0", target)  # an unsigned final name beside the signed candidate
        self.refused(target)
        self.server_on("beta")
        self.assertEqual(self.update()["status"], "updated", "the beta channel takes it")

    def test_a_signed_beta_under_a_final_version_s_name_is_refused(self):
        target = self.cut("v1.0.0-beta.1")
        self.git(self.origin, "update-ref", "refs/tags/v1.0.0", "refs/tags/v1.0.0-beta.1")
        self.git(self.origin, "tag", "-d", "v1.0.0-beta.1")
        self.git(self.origin, "branch", "-f", "stable", target)
        self.refused(target)

    def test_a_signed_tag_whose_name_is_no_version_is_refused(self):
        self.refused(self.publish("vnext"))

    def test_a_tag_named_as_the_branch_does_not_take_its_place(self):
        self.git(self.origin, "tag", "origin/stable", "main")
        self.git(self.origin, "tag", "stable", "main")
        self.updated_to("v2026.11.2", self.release)

    def test_a_version_that_lists_no_key_refuses_every_release(self):
        (self.server / "config/release-signers").write_text("# no key yet\n")
        self.assertEqual(self.update()["status"], "unverified")
        self.assertEqual(self.git(self.server, "describe", "--tags"), "v2026.11.1")

    def test_a_refusal_is_forgotten_once_the_channel_is_back_on_a_signed_release(self):
        self.refused(self.publish("v2026.11.3", key=None))
        self.git(self.origin, "checkout", "-q", "main")
        self.git(self.origin, "branch", "-f", "stable", "v2026.11.2")
        self.assertEqual(self.update()["status"], "updated")
        self.assertEqual(json.loads((self.tmp / "state/state.json").read_text()), {"deployed": self.release})

    def test_a_new_key_arrives_in_a_release_the_old_key_signed(self):
        new = self.new_key("next")
        old = (self.origin / "config/release-signers").read_text()
        self.publish("v2026.11.3", signers=old + new + "\n")
        target = self.publish("v2026.11.5", key="next", signers=new + "\n")
        result = self.update()  # from v2026.11.1, which only knows the old key, past the release that added the new one
        self.assertEqual((result["status"], result["version"]), ("updated", "v2026.11.5"))
        self.assertEqual(self.git(self.server, "rev-parse", "HEAD"), target)

    def test_a_new_key_no_signed_release_brought_is_not_trusted(self):
        new = self.new_key("next")
        self.publish("v2026.11.3", key=None, signers=new + "\n")
        self.refused(self.publish("v2026.11.5", key="next"))

    def test_a_rollback_says_why_init_failed(self):
        (self.tmp / "appdata").write_text("a file where the apps' folder should go\n")
        result = self.update()
        self.assertEqual(result["status"], "rolled back", result)
        self.assertIn("--json init --no-setup: ", result["message"])
        self.assertIn(f"{self.tmp}/appdata", result["message"], "init's own error, which --json prints on stdout")
        self.assertEqual(self.git(self.server, "describe", "--tags"), "v2026.11.1")

    def state(self):
        return json.loads((self.tmp / "state/state.json").read_text())

    def test_a_rollback_starts_the_version_before_whatever_the_failed_one_left(self):
        self.env["DOCKER_BAD"], self.env["DOCKER_LEFT"] = self.release, str(self.tmp / "left")
        result = self.update()
        self.assertEqual(result["status"], "rolled back", result)
        self.assertIn("read-only file system", result["message"], "why the new version didn't start")
        self.assertNotIn("the rollback failed too", result["message"])
        self.assertEqual(self.git(self.server, "describe", "--tags"), "v2026.11.1")

    def phone(self):
        """What the phone hears from now on: a list the fake ntfy fills with each message."""
        heard = []

        class Ntfy(BaseHTTPRequestHandler):
            def do_POST(self):
                heard.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Ntfy)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        ntfy = self.server / "scripts/ntfy.py"
        ntfy.write_text(ntfy.read_text().replace('return f"http://{container_ip(\'ntfy\')}:8080/"',
                                                 f'return "http://127.0.0.1:{server.server_port}/"'))
        self.git(self.server, "update-index", "--assume-unchanged", "scripts/ntfy.py")
        return heard

    def test_a_rollback_whose_containers_run_again_says_so(self):
        heard = self.phone()
        self.env["DOCKER_JELLYFIN"] = self.git(self.server, "rev-parse", "HEAD")
        self.assertEqual(self.update()["status"], "rolled back")
        self.assertIn("works as before", heard[-1]["message"], "Bazarr was broken before the update too")
        self.assertEqual([m["priority"] for m in heard], [4])

    def test_a_rollback_whose_containers_do_not_run_either_is_a_failed_one_and_urgent(self):
        heard = self.phone()
        self.env["DOCKER_JELLYFIN"] = "no-commit"
        result = self.update()
        self.assertEqual(result["status"], "rollback failed", result)
        self.assertTrue(result["message"].endswith("the rollback failed too: jellyfin"), "and Bazarr isn't blamed on it: " + result["message"])
        self.assertEqual([m["priority"] for m in heard], [5])
        self.assertIn("Apps may be down", heard[0]["title"])
        self.assertIn("jellyfin", heard[0]["message"])
        self.assertNotIn("works as before", heard[0]["message"])
        self.assertEqual(self.git(self.server, "describe", "--tags"), "v2026.11.1")
        self.assertEqual(self.state(), {"bad": self.release}, "that version isn't tried again")

    def cut_while_going_back(self, during):
        self.env.update(DOCKER_JELLYFIN="no-commit", DOCKER_OLD=self.git(self.server, "rev-parse", "HEAD"), DOCKER_CUT_BACK=during)
        with self.assertRaises(subprocess.CalledProcessError):
            self.update()
        self.assertEqual(self.git(self.server, "describe", "--tags"), "v2026.11.1")
        del self.env["DOCKER_CUT_BACK"]

    def test_a_run_cut_off_in_the_wait_after_going_back_does_not_install_the_version_again(self):
        self.cut_while_going_back("RestartCount")
        self.assertEqual(self.state(), {"bad": self.release})
        result = self.update()
        self.assertEqual((result["status"], result.get("bad")), ("up to date", True))
        self.assertEqual(self.git(self.server, "describe", "--tags"), "v2026.11.1")

    def test_a_run_cut_off_before_it_has_gone_back_is_finished_by_the_next_one(self):
        self.cut_while_going_back("compose up")
        self.assertEqual(self.state()["updating"]["to"], self.release)
        heard = self.phone()
        # The next run finds containers the first one left, so it can't tell which were broken before.
        self.assertEqual(self.update()["status"], "rolled back")
        self.assertEqual(self.state(), {"bad": self.release})
        self.assertEqual([m["priority"] for m in heard], [4])
        self.assertIn("maybe not before the update either: bazarr, jellyfin", heard[0]["message"])
        self.assertNotIn("works as before", heard[0]["message"])

    def test_a_failed_rollback_fails_the_command_and_says_apps_may_be_down(self):
        self.env["DOCKER_JELLYFIN"] = "no-commit"
        ran = subprocess.run([str(self.server / "homeserver"), "update"], cwd=self.server, env=self.env, capture_output=True, text=True)
        self.assertEqual(ran.returncode, 1)
        self.assertIn("some apps may be down", " ".join(ran.stderr.split()))

    def test_a_config_its_check_refuses_is_rolled_back_with_nothing_restarted(self):
        self.env["DOCKER_CONFIG_JSON"] = json.dumps({"services": {"homeassistant": {"volumes": [
            {"type": "bind", "source": f"{self.server}/local/homeassistant", "target": "/config/packages"}]}}})
        self.env["DOCKER_RUN_SAYS"] = "General Errors:\n  - HA_URL\nSuccessful config (partial)"
        result = self.update()
        self.assertEqual(result["status"], "rolled back", result)
        self.assertIn("homeassistant's config check: ", result["message"])
        self.assertIn("HA_URL", result["message"], "what the check said")
        self.assertEqual(self.git(self.server, "describe", "--tags"), "v2026.11.1")
        self.assertNotIn(" up ", (self.tmp / "docker.log").read_text(), "nothing was started, nor started again")
        self.env["DOCKER_RUN_SAYS"] = "Testing configuration at /config"
        self.assertEqual(self.update()["status"], "up to date", "that version isn't tried again")

    def test_a_docker_that_does_not_answer_makes_the_update_wait_not_fail(self):
        (self.tmp / "docker-down").touch()
        for _ in range(TRIES + 1):  # an hour without Docker is many runs of the timer
            result = self.update()
            self.assertEqual(result["status"], "waiting", result)
            self.assertIn("Docker isn't answering", result["message"])
            self.assertEqual(self.git(self.server, "describe", "--tags"), "v2026.11.1", "nothing was touched")
            self.assertFalse((self.tmp / "state/state.json").exists() and "bad" in self.state())
        (self.tmp / "docker-down").unlink()
        self.updated_to("v2026.11.2", self.release)

    def test_a_version_that_takes_docker_down_each_time_is_given_up_after_three_starts(self):
        self.env["DOCKER_DIES_ON"] = "up"
        for _ in range(TRIES - 1):
            result = self.update()
            self.assertEqual(result["status"], "waiting", result)
            self.assertIn("Docker stopped answering", result["message"])
            self.assertEqual(self.git(self.server, "describe", "--tags"), "v2026.11.1", "back on the version before")
            self.assertNotIn("bad", self.state())
            (self.tmp / "docker-down").unlink()  # Docker is back before the next run
        self.assertEqual(self.update()["status"], "rollback failed", "Docker is down, so nothing started again either")
        self.assertEqual(self.state(), {"bad": self.release})
        (self.tmp / "docker-down").unlink()
        del self.env["DOCKER_DIES_ON"]
        result = self.update()
        self.assertEqual((result["status"], self.git(self.server, "describe", "--tags")), ("up to date", "v2026.11.1"))
        self.assertIn("failed its health check before", result["message"])

    def test_a_docker_that_went_away_once_during_an_update_does_not_cost_the_version(self):
        self.env["DOCKER_DIES_ON"] = "up"
        self.assertEqual(self.update()["status"], "waiting")
        (self.tmp / "docker-down").unlink()
        del self.env["DOCKER_DIES_ON"]
        self.updated_to("v2026.11.2", self.release)
        self.assertEqual(self.state(), {"deployed": self.release})

    def test_a_rate_limited_pull_makes_the_update_wait_however_long_it_lasts(self):
        self.env["DOCKER_PULL_REFUSED"] = str(self.tmp / "refused")
        (self.tmp / "refused").touch()
        for _ in range(TRIES + 1):  # a limit can outlast the starts a version is given
            result = self.update()
            self.assertEqual(result["status"], "waiting", result)
            self.assertIn("rate-limited", result["message"])
            self.assertEqual(self.git(self.server, "describe", "--tags"), "v2026.11.1", "back on the version before")
            self.assertNotIn("bad", self.state())
        self.assertEqual(open(self.tmp / "docker.log").read().count(" up "), TRIES + 1, "and no rollback ran")
        (self.tmp / "refused").unlink()
        self.updated_to("v2026.11.2", self.release)

    def cut_off(self):
        """One run of the updater that is ended during docker compose up, after the checkout moved."""
        self.env["DOCKER_CUT_ON"] = "up"
        with self.assertRaises(subprocess.CalledProcessError):
            self.update()
        del self.env["DOCKER_CUT_ON"]
        self.assertEqual(self.git(self.server, "rev-parse", "HEAD"), self.release, "the files are the new version's")
        self.assertNotIn("deployed", self.state())
        (self.tmp / "docker.log").unlink()

    def test_an_update_that_was_cut_off_is_finished_by_the_next_run(self):
        self.cut_off()
        result = self.update()
        self.assertEqual((result["status"], result["version"]), ("updated", "v2026.11.2"), result)
        self.assertEqual(result["commits"][0].split(" ", 1)[1], "Jellyfin: a change")
        self.assertIn("compose up -d --remove-orphans", (self.tmp / "docker.log").read_text(), "the containers get it now")
        self.assertEqual(self.state(), {"deployed": self.release})
        self.assertEqual(self.update()["status"], "up to date")

    def test_an_update_that_was_cut_off_shows_as_waiting_to_be_installed(self):
        self.cut_off()
        result = self.update("--dry-run")  # what ./homeserver update asks first
        self.assertEqual((result["status"], result["version"]), ("available", "v2026.11.2"), result)
        self.assertEqual(self.update("--now")["status"], "updated")

    def test_an_update_that_is_cut_off_each_time_is_rolled_back_after_three_starts(self):
        for _ in range(TRIES):
            self.cut_off()
        result = self.update()
        self.assertEqual(result["status"], "rolled back", result)
        self.assertIn(f"started {TRIES} times and never finished", result["message"])
        self.assertEqual(self.git(self.server, "describe", "--tags"), "v2026.11.1")
        self.assertEqual(self.state(), {"bad": self.release})
        self.assertEqual(self.update()["status"], "up to date")

    def test_a_version_marked_bad_by_an_older_updater_stays_skipped_and_the_next_one_installs(self):
        (self.tmp / "state/state.json").write_text(json.dumps({"bad": self.release}))
        self.assertEqual(self.update()["status"], "up to date")
        self.assertEqual(self.git(self.server, "describe", "--tags"), "v2026.11.1")
        self.git(self.origin, "checkout", "-q", "stable")
        self.updated_to("v2026.11.3", self.publish("v2026.11.3"))

    def test_no_channel_in_env_means_the_signed_releases(self):
        self.git(self.origin, "branch", "deployable", "main")  # newer, unsigned: what an unset channel used to follow
        env = self.server / ".env"
        for value in ("", "UPDATE_CHANNEL=\n", "UPDATE_CHANNEL=deployable\n"):
            env.write_text(env.read_text().replace("UPDATE_CHANNEL=releases\n", value))
            self.assertEqual(self.update("--dry-run")["version"], "v2026.11.2", value)
            env.write_text(env.read_text().replace(value, "UPDATE_CHANNEL=releases\n") if value else env.read_text() + "UPDATE_CHANNEL=releases\n")
        self.assertEqual(self.update()["status"], "updated")
        self.assertEqual(self.git(self.server, "rev-parse", "HEAD"), self.release)

    def test_the_main_channel_takes_what_ci_passed_without_a_signature(self):
        self.git(self.origin, "branch", "deployable", "main")
        self.set_env("UPDATE_CHANNEL=main")
        self.assertEqual(self.update()["status"], "updated")
        self.assertEqual(self.git(self.server, "rev-parse", "HEAD"), self.git(self.origin, "rev-parse", "main"))

    def test_an_untagged_commit_is_named_as_git_describes_it_not_by_its_branch(self):
        self.git(self.origin, "checkout", "-q", "main")
        self.git(self.origin, "commit", "-q", "--allow-empty", "-m", "fix: one past the release")
        self.git(self.origin, "branch", "deployable", "main")
        self.set_env("UPDATE_CHANNEL=main")
        described = self.git(self.origin, "describe", "--tags", "main")
        self.assertRegex(described, r"^v[\d.]+-1-g[0-9a-f]+$")
        self.assertEqual(self.update("--dry-run")["version"], described)
        self.assertEqual(self.update()["version"], described)
        self.assertEqual(self.update(), {"status": "up to date", "version": described})
        self.git(self.server, "commit", "-q", "--allow-empty", "-m", "by hand")  # ahead of the channel
        self.assertEqual(self.update(), {"status": "up to date", "version": self.git(self.server, "describe", "--tags")})

    def cut(self, tag, key="release", change=True):
        """One more commit on top of origin's newest release, tagged, with the branches the Release
        workflow moves for that version (scripts/version.py channels)."""
        newest = "beta" if self.git(self.origin, "branch", "--list", "beta") else "stable"
        self.git(self.origin, "checkout", "-q", "--detach", newest)
        if change:
            (self.origin / "README.md").write_text(f"{tag}\n")
            self.git(self.origin, "commit", "-qam", f"what {tag} brings")
        self.sign(tag, key) if key else self.git(self.origin, "tag", tag)
        for branch in version["channels"](tag):
            self.git(self.origin, "branch", "-f", branch, "HEAD")
        return self.git(self.origin, "rev-parse", "HEAD")

    def server_on(self, channel, at="v2026.11.1"):
        self.git(self.server, "reset", "-q", "--hard", at)
        (self.tmp / "state/state.json").unlink(missing_ok=True)
        self.set_env(f"UPDATE_CHANNEL={channel}")

    def updated_to(self, tag, commit):
        result = self.update()
        self.assertEqual((result["status"], result["version"]), ("updated", tag), result)
        self.assertEqual(self.git(self.server, "rev-parse", "HEAD"), commit)
        self.assertEqual(self.update()["status"], "up to date")

    def test_before_the_first_final_version_too_the_releases_channel_gets_no_beta(self):
        self.assertEqual(self.update()["status"], "updated")  # a server on the default channel, on the newest dated release
        dated = self.git(self.server, "rev-parse", "HEAD")
        for tag in ("v1.0.0-beta.1", "v1.0.0-beta.2", "v1.0.0-rc.1"):
            self.cut(tag)
            self.assertEqual(self.update()["status"], "up to date", tag)
            self.assertEqual(self.git(self.server, "rev-parse", "HEAD"), dated, tag)
        self.server_on("beta")
        self.updated_to("v1.0.0-rc.1", self.git(self.origin, "rev-parse", "beta"))  # the beta channel got them
        self.server_on("releases", at=dated)
        self.updated_to("v1.0.0", self.cut("v1.0.0"))
        self.server_on("beta", at="v1.0.0-rc.1")
        self.assertEqual(self.update()["version"], "v1.0.0", "and the beta channel is on the same one")

    def test_with_dated_betas_finals_and_later_betas_each_channel_takes_its_own_newest(self):
        self.git(self.origin, "branch", "deployable", "main")
        for tag in ("v1.0.0-beta.1", "v1.0.0-beta.2", "v1.0.0-rc.1", "v1.0.0"):
            self.cut(tag)
        patch = self.cut("v1.0.1")
        self.cut("v1.1.0-beta.1")
        candidate = self.cut("v1.1.0-rc.1")
        tags = self.git(self.origin, "tag", "--list", "v*", "--sort=-v:refname").split()
        self.assertEqual(tags[0], "v2026.11.4", "by their numbers alone, a dated tag would be the newest")
        self.assertEqual(self.update("--dry-run")["version"], "v1.0.1")
        self.updated_to("v1.0.1", patch)  # releases: the newest final version, not the later betas, not a dated tag
        self.server_on("beta")
        self.updated_to("v1.1.0-rc.1", candidate)
        self.server_on("releases", at="v1.1.0-rc.1")  # someone leaves the betas: nothing goes back
        self.assertEqual(self.update()["status"], "up to date")
        self.assertEqual(self.git(self.server, "rev-parse", "HEAD"), candidate)
        self.updated_to("v1.1.0", self.cut("v1.1.0"))  # and the final version arrives on both channels
        self.server_on("beta", at="v1.0.1")
        self.assertEqual(self.update()["version"], "v1.1.0")
        self.server_on("main")
        self.assertEqual(self.update()["status"], "updated")
        self.assertEqual(self.git(self.server, "rev-parse", "HEAD"), self.git(self.origin, "rev-parse", "main"))

    def test_a_server_still_on_the_updater_of_the_last_dated_release_follows_stable_to_the_new_numbers(self):
        """Every install made before version numbers runs this updater (tests/fixtures holds it as
        v2026.11.5 had it) until its first update, so what it does with the new tags is what keeps them updating."""
        old = Path(__file__).resolve().parent / "fixtures/deploy-v2026.11.5.py"
        (self.server / "scripts/deploy.py").write_text(old.read_text())
        (self.server / "scripts/version.py").unlink()
        self.git(self.server, "update-index", "--assume-unchanged", "scripts/deploy.py", "scripts/version.py")
        self.assertEqual(self.update()["version"], "v2026.11.2")  # the newest dated release
        self.cut("v1.0.0-beta.1")
        self.cut("v1.0.0-rc.1")
        self.assertEqual(self.update()["status"], "up to date", "stable never moved to the pre-releases")
        self.updated_to("v1.0.0", self.cut("v1.0.0"))
        patch = self.cut("v1.0.1")
        self.cut("v1.1.0-beta.1")
        self.updated_to("v1.0.1", patch)
        self.assertEqual((self.server / "scripts/deploy.py").read_text(), old.read_text(), "the old updater did all of it")

    def test_a_release_candidate_that_becomes_the_final_version_as_it_is_reaches_the_releases_channel(self):
        self.updated_to("v1.0.0", self.cut("v1.0.0"))
        candidate = self.cut("v1.1.0-rc.1")
        self.assertEqual(self.update()["status"], "up to date")
        self.assertEqual(self.cut("v1.1.0", change=False), candidate)
        self.updated_to("v1.1.0", candidate)
        self.server_on("beta", at="v1.1.0-rc.1")  # already on that commit: nothing to install, and it has its final name
        self.assertEqual((self.update()["status"], self.update()["version"]), ("up to date", "v1.1.0"))
        self.assertEqual(self.git(self.server, "describe", "--tags"), "v1.1.0")

    def test_a_release_with_a_dated_tag_too_is_called_by_its_version(self):
        self.git(self.origin, "checkout", "-q", "stable")
        self.sign("v1.0.0-beta.1")
        self.assertEqual(self.update("--dry-run")["version"], "v1.0.0-beta.1")

    def test_the_beta_channel_follows_stable_while_the_origin_has_no_beta_branch(self):
        self.server_on("beta")
        self.updated_to("v2026.11.2", self.release)

    def test_the_beta_channel_checks_signatures_too(self):
        self.cut("v1.0.0")
        self.server_on("beta")
        self.new_key("stranger")
        for key in (None, "stranger"):
            target = self.cut("v1.1.0-beta.1", key=key)
            self.refused(target)
            self.git(self.origin, "tag", "-d", "v1.1.0-beta.1")
            self.git(self.origin, "branch", "-f", "beta", "stable")
            (self.tmp / "state/state.json").unlink()
        self.git(self.server, "reset", "-q", "--hard", "v1.0.0")
        self.assertEqual(self.update()["status"], "up to date")
        self.updated_to("v1.1.0-beta.1", self.cut("v1.1.0-beta.1"))

    def own_folder(self):
        """The server on the newest release, with local/ as a clone of the person's own repository,
        which then gets one more commit: a Home Assistant package. Returns that commit."""
        self.assertEqual(self.update()["status"], "updated")
        # Where these tests run from a repository that tracks a local/ of its own, the server lets go of it first.
        self.git(self.server, "rm", "-rq", "--cached", "--ignore-unmatch", "local")
        self.git(self.server, "commit", "-qm", "local/ is its own repository", "--allow-empty")
        shutil.rmtree(self.server / "local", ignore_errors=True)
        mine = self.tmp / "mine"
        (mine / "homeassistant").mkdir(parents=True)
        (mine / "homeassistant/lights.yaml").write_text("light: []\n")
        self.git(mine, "init", "-q", "-b", "main")
        self.git(mine, "add", "-A")
        self.git(mine, "commit", "-qm", "my lights")
        self.git(self.tmp, "clone", "-q", str(mine), str(self.server / "local"))
        (mine / "homeassistant/lights.yaml").write_text("light: [desk]\n")
        self.git(mine, "commit", "-qam", "Lights: the desk lamp")
        self.env["DOCKER_CONFIG_JSON"] = json.dumps({"services": {"homeassistant": {"volumes": [
            {"type": "bind", "source": f"{self.server}/local/homeassistant", "target": "/config/packages"}]}}})
        (self.tmp / "docker.log").unlink()
        return self.git(mine, "rev-parse", "HEAD")

    def test_an_own_folder_that_is_a_repository_is_updated_too(self):
        new = self.own_folder()
        found = self.update("--dry-run")
        self.assertEqual((found["status"], found["version"], found["changed"]),
                         ("available", f"local/ {new[:7]}", ["local/homeassistant/lights.yaml"]), found)
        result = self.update()
        self.assertEqual((result["status"], result["notes"]), ("updated", ["Lights: the desk lamp"]), result)
        self.assertEqual(self.git(self.server / "local", "rev-parse", "HEAD"), new)
        self.assertIn("restart homeassistant", (self.tmp / "docker.log").read_text(), "what mounts the changed file")
        self.assertEqual(self.update()["status"], "up to date")

    def test_an_own_folder_whose_new_version_fails_goes_back_alone(self):
        new = self.own_folder()
        before = self.git(self.server / "local", "rev-parse", "HEAD")
        server = self.git(self.server, "rev-parse", "HEAD")
        self.env["DOCKER_RUN_SAYS"] = "Failed config\n  light: desk"
        result = self.update()
        self.assertEqual(result["status"], "rolled back", result)
        self.assertEqual(self.git(self.server / "local", "rev-parse", "HEAD"), before)
        self.assertEqual(self.git(self.server, "rev-parse", "HEAD"), server, "the server's own version stays")
        again = self.update()
        self.assertEqual((again["status"], again.get("bad")), ("up to date", True), "that commit isn't tried again")
        self.assertIn(new[:7], again["message"])

    def test_an_own_folder_with_uncommitted_changes_waits(self):
        self.own_folder()
        (self.server / "local/homeassistant/lights.yaml").write_text("light: [edited on the server]\n")
        result = self.update()
        self.assertEqual((result["status"], result["message"]), ("waiting", "local/ has changes that aren't committed"))

    def test_local_changes_wait(self):
        (self.server / "README.md").write_text("edited on the server\n")
        self.assertEqual(self.update()["status"], "waiting")


if __name__ == "__main__":
    unittest.main()
