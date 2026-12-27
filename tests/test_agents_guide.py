"""docs/agents.md names only commands and flags the CLI has, so the guide an agent follows can't
drift from ./homeserver."""
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUIDE = (ROOT / "docs/agents.md").read_text()


def cli_help(*command):
    return subprocess.run([sys.executable, str(ROOT / "homeserver"), *command, "--help"],
                          capture_output=True, text=True, check=True).stdout


class AgentsGuide(unittest.TestCase):
    def test_every_command_and_flag_exists(self):
        commands = set(re.findall(r"^    (\w[\w-]*) ", cli_help(), re.M))
        used = re.findall(r"\./homeserver((?: +[\w+,=./<>-]+)+)", GUIDE)
        self.assertGreater(len(used), 10)
        for words in used:
            words = words.split()
            flags = [w for w in words if w.startswith("--")]
            names = [w for w in words if not w.startswith("-")]
            self.assertTrue(names, f"./homeserver {' '.join(words)}: no command")
            self.assertIn(names[0], commands, f"./homeserver {' '.join(words)}")
            text = cli_help(names[0])
            for flag in flags:
                self.assertIn(flag, text, f"./homeserver {' '.join(words)}")

    def test_the_repo_points_agents_at_it(self):
        self.assertIn("docs/agents.md", (ROOT / "AGENTS.md").read_text())
        self.assertIn("docs/agents.md", (ROOT / "README.md").read_text())


if __name__ == "__main__":
    unittest.main()
