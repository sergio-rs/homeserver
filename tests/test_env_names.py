"""Docker Compose takes a variable from the environment it runs in before .env, so a setting named
like one the shell, the locale or systemd sets is silently replaced: LANGUAGE=en_GB:en from the
locale once turned the Spanish rules off on a server whose .env said es."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAKEN = {"LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "LC_MESSAGES", "HOME", "USER", "LOGNAME", "PATH", "SHELL",
         "PWD", "TERM", "HOSTNAME", "DISPLAY", "EDITOR", "INVOCATION_ID", "JOURNAL_STREAM", "STATE_DIRECTORY"}


class EnvNameTests(unittest.TestCase):
    def test_no_setting_shares_a_name_the_environment_sets(self):
        names = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]*)=", (ROOT / ".env.example").read_text(), re.M))
        for compose in [ROOT / "compose.yaml", *ROOT.glob("compose.*.yaml"), *ROOT.glob("stacks/*/compose.yaml")]:
            names |= set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", compose.read_text()))
        self.assertEqual(sorted(names & TAKEN), [])


if __name__ == "__main__":
    unittest.main()
