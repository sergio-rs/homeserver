"""scripts/service-failed.py, and the systemd files scripts/bootstrap-host.sh writes to start it."""
import contextlib
import getpass
import io
import os
import re
import runpy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
script = runpy.run_path(str(ROOT / "scripts/service-failed.py"))
STEP = re.search(r'^step "Background services: .*?"\n(.*?)^\nstep ', (ROOT / "scripts/bootstrap-host.sh").read_text(),
                 re.S | re.M).group(1)
UNIT = "homeserver-backup-watch.service"
DAY = 86400


class NoticeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.sent, self.slept = Path(folder.name), [], []

    def fail(self, at, unit=UNIT, states=("failed",), ntfy_down=0):
        """One run at that time; states: what systemd says each time it's asked, the last one for good;
        ntfy_down: how many tries it refuses. Returns how many notices went out."""
        states = list(states)
        before, refused = len(self.sent), iter(range(ntfy_down))

        def send(message):
            if next(refused, None) is not None:
                raise OSError("connection refused")
            self.sent.append(message)
        with contextlib.redirect_stdout(io.StringIO()):
            script["main"](unit, self.folder, send, lambda unit: states.pop(0) if len(states) > 1 else states[0], self.slept.append, lambda: at)
        return len(self.sent) - before

    def test_a_service_that_fails_all_day_is_told_once_and_again_the_next_day(self):
        times = range(DAY, 3 * DAY, 300)
        self.assertEqual([at for at in times if self.fail(at)], [DAY, 2 * DAY])

    def test_the_limit_is_each_service_s_own(self):
        self.assertEqual((self.fail(DAY), self.fail(DAY + 1, "homeserver-disk-health.service")), (1, 1))

    def test_one_that_works_again_by_itself_is_not_told_and_does_not_use_up_the_day(self):
        self.assertEqual(self.fail(DAY, states=["inactive"]), 0)
        self.assertEqual(self.fail(DAY + 600), 1)

    def test_a_run_that_is_still_going_is_waited_for(self):
        self.assertEqual(self.fail(DAY, states=["activating"] * 20 + ["inactive"]), 0)
        self.assertEqual(self.fail(DAY, states=["activating"] * 20 + ["failed"]), 1, "it hangs before it fails, every time")

    def test_a_run_that_never_ends_is_told_after_the_limit(self):
        self.assertEqual(self.fail(DAY, states=["activating"]), 1)
        self.assertEqual(sum(self.slept), script["RECOVER"] + script["HANG"])

    def test_with_ntfy_down_it_gives_up_without_failing_and_the_next_failure_tells(self):
        self.assertEqual(self.fail(DAY, ntfy_down=99), 0)
        self.assertEqual(len(self.slept), 1 + script["TRIES"] - 1, "the wait to recover, and one between two tries")
        self.assertEqual(self.fail(DAY + 600), 1)

    def test_ntfy_back_within_the_tries_gets_one_notice(self):
        self.assertEqual(self.fail(DAY, ntfy_down=1), 1)

    def test_the_notice_goes_to_the_to_do_group_and_names_the_task(self):
        self.fail(DAY)
        self.assertEqual((self.sent[0]["group"], self.sent[0]["title"]), ("todo", "A background task failed: backup watch"))
        self.assertIn("journalctl -u homeserver-backup-watch ", self.sent[0]["message"])


class SystemdFilesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.units = Path(folder.name) / "units"
        repo = Path(folder.name) / "home server"  # a checkout in a folder with a space in its name
        repo.mkdir()
        self.units.mkdir()
        (repo / "scripts").symlink_to(ROOT / "scripts")
        step = STEP.replace("/etc/systemd/system", str(self.units))
        for _ in range(2):  # bootstrap can run again
            subprocess.run(["bash", "-euo", "pipefail", "-c", "systemctl() { :; }\n" + step], check=True,
                           env={**os.environ, "repo": str(repo), "owner": getpass.getuser()})

    def test_every_homeserver_service_starts_it_and_it_never_starts_itself(self):
        handler, = self.units.glob("*.service")
        self.assertEqual(handler.name, "failed-homeserver@.service")
        self.assertFalse(handler.name.startswith("homeserver-"), "the drop-in would make its own failure start it again")
        drop_in = (self.units / "homeserver-.service.d/on-failure.conf").read_text()
        self.assertIn("OnFailure=failed-homeserver@%n.service", drop_in)

    def test_the_wait_and_the_tries_fit_in_its_time_limit(self):
        limit = int(re.search(r"TimeoutStartSec=(\d+)min", STEP).group(1)) * 60
        self.assertGreater(limit, script["RECOVER"] + script["HANG"] + script["TRIES"] * (script["BETWEEN"] + 20))

    @unittest.skipUnless(shutil.which("systemd-analyze"), "needs systemd")
    def test_systemd_takes_the_files(self):
        (self.units / UNIT).write_text("[Service]\nType=oneshot\nExecStart=/bin/true\n")
        handler = f"failed-homeserver@{UNIT}.service"
        shutil.copy(self.units / "failed-homeserver@.service", self.units / handler)
        r = subprocess.run(["systemd-analyze", "verify", "--man=no", str(self.units / UNIT), str(self.units / handler)], capture_output=True, text=True,
                           env={**os.environ, "SYSTEMD_UNIT_PATH": f"{self.units}:"})
        self.assertEqual([line for line in r.stderr.splitlines() if "homeserver" in line], [])

    def test_no_unit_breaks_in_a_folder_with_a_space(self):
        bootstrap = (ROOT / "scripts/bootstrap-host.sh").read_text()
        self.assertEqual(re.findall(r"^(?:Exec\w+|BindReadOnlyPaths)=.*(?<!\")\$repo.*$", bootstrap, re.M), [])


if __name__ == "__main__":
    unittest.main()
