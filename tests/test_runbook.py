"""Sure's sure-backup refuses to load a bundle while the web app and the worker hold connections to
the database ("Stop the app first"). The runbook's whole-server restore once sent the reader to
load the bundle after up, with both running."""
import re
import unittest
from pathlib import Path

RUNBOOK = (Path(__file__).resolve().parents[1] / "docs/runbook.md").read_text()
FENCES = re.compile(r"```sh\n(.*?)```", re.S)


class MoneyRestoreTests(unittest.TestCase):
    def test_every_bundle_restore_comes_after_the_app_is_stopped(self):
        blocks = [block for block in FENCES.findall(RUNBOOK) if "sure-backup restore" in block]
        self.assertTrue(blocks)
        for block in blocks:
            before = block.split("sure-backup restore")[0]
            stop = re.search(r"docker compose stop ([^\n]*)", before)
            self.assertTrue(stop, block)
            self.assertLessEqual({"sure-web", "sure-worker"}, set(stop.group(1).split()), block)

    def test_the_whole_server_restore_gives_the_commands_for_money_after_up(self):
        section = RUNBOOK.split("\n### The whole server\n")[1].split("\n### ")[0]
        started = section.split("./homeserver setup", 1)[1]
        commands = [line.split("  #")[0].strip() for block in FENCES.findall(started) for line in block.splitlines()]
        self.assertIn("docker exec sure-backup bin/sure-backup restore latest --yes", commands)
        restore = commands.index("docker exec sure-backup bin/sure-backup restore latest --yes")
        self.assertIn("docker compose stop sure-web sure-worker", commands[:restore])
        self.assertIn("./homeserver up", commands[restore:])


if __name__ == "__main__":
    unittest.main()
