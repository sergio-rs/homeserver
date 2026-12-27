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
    def healthy(self, bundles, container_age=30 * 24 * HOUR, uptime=30 * 24 * HOUR):
        """bundles: {folder: its age in seconds}."""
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
            for real, own in (("/backups", backups), ("/.dockerenv", made), ("/proc/uptime", up)):
                self.assertEqual(check.count(real), 1)
                check = check.replace(real, str(own))
            return subprocess.run(["sh", "-c", check]).returncode == 0

    def test_a_bundle_from_last_night_is_healthy_and_older_ones_do_not_matter(self):
        self.assertTrue(self.healthy({"0.7/20261224-020000-scheduled": 25 * HOUR, "0.7/20261220-020000-scheduled": 120 * HOUR}))

    def test_a_newest_bundle_over_26_hours_old_is_unhealthy(self):
        self.assertFalse(self.healthy({"0.7/20261223-020000-scheduled": 27 * HOUR}))

    def test_a_bundle_that_was_never_finished_does_not_count(self):
        self.assertFalse(self.healthy({"0.7/20261223-020000-scheduled": 27 * HOUR, ".tmp-x-1": 60}))

    def test_a_new_install_has_a_day_to_make_its_first_bundle(self):
        self.assertTrue(self.healthy({}, container_age=HOUR))
        self.assertFalse(self.healthy({}, container_age=27 * HOUR))

    def test_a_server_that_was_off_at_two_has_a_day_too(self):
        self.assertTrue(self.healthy({"0.7/20261220-020000-scheduled": 120 * HOUR}, uptime=HOUR))


if __name__ == "__main__":
    unittest.main()
