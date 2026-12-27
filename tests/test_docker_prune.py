"""scripts/docker-prune.py: it frees Docker's unused space, and never next to an update that could
still roll back to an image it would remove."""
import fcntl
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/docker-prune.py"


class DockerPruneTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "state"
        self.state.mkdir()
        self.calls = Path(folder.name) / "calls"
        docker = Path(folder.name) / "bin/docker"
        docker.parent.mkdir()
        docker.write_text(f'#!/bin/sh\necho "$@" >> "{self.calls}"\necho "Total reclaimed space: 1GB"\n')
        docker.chmod(0o755)
        self.env = {**os.environ, "STATE_DIRECTORY": str(self.state), "PATH": f"{docker.parent}:{os.environ['PATH']}"}

    def run_prune(self, *args):
        done = subprocess.run([str(SCRIPT), *args], env=self.env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_it_removes_only_week_old_unused_images_and_build_cache(self):
        (self.state / "state.json").write_text(json.dumps({"deployed": "abc"}))
        self.assertEqual(self.run_prune(), ["image prune --all --force --filter until=168h",
                                            "builder prune --force --filter until=168h"])

    def test_a_first_run_without_deploy_state_prunes(self):
        self.assertEqual(len(self.run_prune()), 2)

    def test_nothing_is_removed_while_an_update_runs(self):
        with open(self.state / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.run_prune(), [])

    def test_nothing_is_removed_while_a_cut_off_update_may_roll_back(self):
        (self.state / "state.json").write_text(json.dumps({"updating": {"from": "a", "to": "b", "tries": 1}}))
        self.assertEqual(self.run_prune(), [])

    def test_a_dry_run_removes_nothing(self):
        self.assertEqual(self.run_prune("--dry-run"), [])

    def test_with_image_copies_on_they_come_first_and_a_failed_copy_fails_the_run(self):
        repo = self.state.parent / "repo"
        shutil.copytree(SCRIPT.parent, repo / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        copies = repo / "scripts/image-copies.py"
        copies.write_text(f'#!/bin/sh\necho copies >> "{self.calls}"\nexit 1\n')
        for value, first in (("yes", "copies"), ("", "image prune")):
            (repo / ".env").write_text(f"IMAGE_COPIES={value}\n")
            self.calls.write_text("")
            done = subprocess.run([str(repo / "scripts/docker-prune.py")], env=self.env, capture_output=True, text=True)
            said = self.calls.read_text().splitlines()
            self.assertTrue(said[0].startswith(first), said)
            self.assertIn("builder prune", said[-1])
            self.assertEqual(done.returncode, 1 if value else 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
