"""Every container has a memory limit that swap can't stretch (see compose.yaml)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def services():
    """{container name: {key: value}} for the top-level keys of each service, read as text (no YAML
    parser in the standard library)."""
    found = {}
    for path in sorted(ROOT.glob("stacks/*/compose.yaml")):
        for block in re.split(r"\n  (?=[a-z0-9-]+:\n)", path.read_text()):
            keys = dict(re.findall(r"^    ([a-z_]+): ?([^#\n]*?)\s*(?:#.*)?$", block, re.M))
            if "container_name" in keys:
                found[keys["container_name"]] = keys
    return found


class MemoryLimitTests(unittest.TestCase):
    def test_every_container_has_a_limit_without_swap(self):
        found = services()
        self.assertIn("sonarr", found)
        for name, keys in found.items():
            with self.subTest(name):
                self.assertRegex(keys.get("mem_limit", ""), r"^\d+[mg]$")
                self.assertEqual(keys["mem_limit"], keys.get("memswap_limit"))


if __name__ == "__main__":
    unittest.main()
