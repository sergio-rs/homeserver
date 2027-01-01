"""The health check of Sure's daily backup, as stacks/finance/compose.yaml has it, on folders of the test's."""
import json
import os
import re
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICE = re.search(r"^  sure-backup:\n(.*?)^networks:", (ROOT / "stacks/finance/compose.yaml").read_text(), re.S | re.M).group(1)
CHECK = json.loads(re.search(r"^      test: (\[.*\])$", SERVICE, re.M).group(1))[1].replace("$$", "$")
HOUR = 3600


class SureBackupHealthTests(unittest.TestCase):
    def healthy(self, bundles, container_age=30 * 24 * HOUR, uptime=30 * 24 * HOUR, clock=10):
        """bundles: {folder: its age in seconds}; clock: the hour it is, in UTC."""
        with tempfile.TemporaryDirectory() as folder:
            backups, made, up = Path(folder) / "backups", Path(folder) / "dockerenv", Path(folder) / "uptime"
            backups.mkdir()
            for name, age in bundles.items():
                (backups / name).mkdir(parents=True)
                manifest = backups / name / "manifest.json"
                manifest.touch()
                os.utime(manifest, (time.time() - age,) * 2)
            made.touch()
            os.utime(made, (time.time() - container_age,) * 2)
            up.write_text(f"{uptime}.52 100.00\n")
            check = CHECK
            for real, own in (("/backups", backups), ("/.dockerenv", made), ("/proc/uptime", up), ("$(date +%s)", int(20000 * 24 * HOUR + clock * HOUR))):
                self.assertEqual(check.count(real), 1)
                check = check.replace(real, str(own))
            return subprocess.run(["sh", "-c", check]).returncode == 0

    def test_a_bundle_from_last_night_is_healthy_and_older_ones_do_not_matter(self):
        self.assertTrue(self.healthy({"0.7/20261224-020000-scheduled": 8 * HOUR, "0.7/20261220-020000-scheduled": 104 * HOUR}))

    def test_a_night_without_a_bundle_is_told_two_hours_later(self):
        for clock, healthy in ((1.9, True), (2.5, True), (3.9, True), (4.1, False), (10, False), (23.9, False)):
            with self.subTest(clock=clock):  # the last one is from 02:00 the day before
                self.assertEqual(self.healthy({"0.7/20261223-020000-scheduled": (22 + clock) * HOUR}, clock=clock), healthy)

    def test_a_bundle_that_was_never_finished_does_not_count(self):
        self.assertFalse(self.healthy({"0.7/20261223-020000-scheduled": 32 * HOUR, ".tmp-x-1": 60}))

    def test_a_new_install_has_until_the_next_night_to_make_its_first_bundle(self):
        self.assertTrue(self.healthy({}, container_age=7 * HOUR))
        self.assertFalse(self.healthy({}, container_age=9 * HOUR))

    def test_a_server_that_was_off_at_two_has_until_the_next_night_too(self):
        self.assertTrue(self.healthy({"0.7/20261220-020000-scheduled": 104 * HOUR}, uptime=7 * HOUR))

    def test_a_server_that_restarts_every_day_is_told_all_the_same(self):
        self.assertFalse(self.healthy({"0.7/20261220-020000-scheduled": 104 * HOUR}, uptime=16 * HOUR))


if __name__ == "__main__":
    unittest.main()
