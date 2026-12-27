"""What one server owns stays in local/: .public-exclude lists it and the two files that tools read
at the root, and nothing else, so an owner-only script or test can't settle among the shared ones."""
import unittest
from pathlib import Path

LIST = Path(__file__).resolve().parents[1] / ".public-exclude"


@unittest.skipUnless(LIST.exists(), "the public repo has no list")
class PublicExclude(unittest.TestCase):
    def test_only_local_and_the_root_files(self):
        rules = [line for line in LIST.read_text().splitlines() if line and not line.startswith("#")]
        self.assertEqual(rules, [".claude/", "compose.override.yaml", "local/"],
                         "move the file into local/ (local/scripts, local/tests) and leave this list alone")


if __name__ == "__main__":
    unittest.main()
