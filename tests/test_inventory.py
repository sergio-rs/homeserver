"""docs/inventory.md says what the compose files say. The page is written by scripts/inventory.py, so a change
to a stack that leaves it behind fails here, with the command that brings it up to date."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def compose_version():
    if not shutil.which("docker"):
        return (0,)
    ran = subprocess.run(["docker", "compose", "version", "--short"], capture_output=True, text=True)
    return tuple(int(n) for n in re.findall(r"\d+", ran.stdout)[:2])


@unittest.skipUnless(compose_version() >= (2, 40) or os.environ.get("CI"), "needs Docker Compose 2.40 or newer")
class InventoryTests(unittest.TestCase):
    def run_in(self, root, *flags):
        return subprocess.run([str(root / "scripts/inventory.py"), *flags], capture_output=True, text=True)

    def copy(self):
        """A copy of what the page is made from, to change."""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        for name in ("stacks", "cli", "scripts"):
            shutil.copytree(ROOT / name, root / name)
        (root / "docs").mkdir()
        for name in ("compose.yaml", ".env.example", "homeserver", "docs/inventory.md"):
            shutil.copy2(ROOT / name, root / name)
        return root

    def test_the_page_is_up_to_date(self):
        ran = self.run_in(ROOT, "--check")
        self.assertEqual(ran.returncode, 0, ran.stderr)

    def test_a_new_network_makes_the_page_stale_until_it_is_written_again(self):
        root = self.copy()
        with (root / "compose.yaml").open("a") as compose:
            compose.write("services:\n  extra:\n    image: example/extra:1\n    networks: [brand-new]\nnetworks:\n  brand-new:\n")
        stale = self.run_in(root, "--check")
        self.assertEqual(stale.returncode, 1)
        self.assertIn("Run scripts/inventory.py", stale.stderr)
        self.assertIn("brand-new", stale.stderr)
        self.assertEqual(self.run_in(root).returncode, 0)
        self.assertEqual(self.run_in(root, "--check").returncode, 0)

    def test_a_new_version_of_an_image_leaves_the_page_alone(self):
        root = self.copy()
        for path in root.glob("stacks/*/compose.yaml"):
            path.write_text(re.sub(r"(image: \S+):[^:@\s]+@sha256:\w+", r"\1:99.9", path.read_text()))
        self.assertIn(":99.9", (root / "stacks/media/compose.yaml").read_text())
        ran = self.run_in(root, "--check")
        self.assertEqual(ran.returncode, 0, ran.stderr)

    def test_a_network_no_file_declares_is_named(self):
        root = self.copy()
        with (root / "compose.yaml").open("a") as compose:
            compose.write("services:\n  extra:\n    image: example/extra:1\n    networks: [nowhere]\n")
        ran = self.run_in(root, "--check")
        self.assertEqual(ran.returncode, 1)
        self.assertIn("extra is on the network nowhere", ran.stderr)


if __name__ == "__main__":
    unittest.main()
