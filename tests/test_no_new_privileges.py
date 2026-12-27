"""No program in a container can gain rights it didn't start with (a setuid file, say), but for the few that need to."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OPTION = "no-new-privileges:true"
NEEDS_MORE = {
    "decypharr": "mounts the debrid library as your user with fusermount3, a setuid program",
    "warp": "its image starts as the user warp and sets up the tunnel with sudo",
    "ci-runner": "a job may use sudo, as on GitHub's own runners",
    "ci-runner-2": "a job may use sudo, as on GitHub's own runners",
}


def services():
    """{container name: its text}, with the text of the file's x- blocks it merges (no YAML parser in
    the standard library)."""
    found = {}
    for path in sorted(ROOT.glob("stacks/*/compose.yaml")):
        text = path.read_text()
        shared = dict(re.findall(r"^x-[a-z-]+: &([a-z-]+)\n((?:  .*\n)+)", text, re.M))
        for block in re.split(r"\n  (?=[a-z0-9-]+:\n)", text):
            name = re.search(r"^    container_name: (\S+)", block, re.M)
            if name:
                found[name[1]] = block + "".join(shared.get(a, "") for a in re.findall(r"^    <<: \*([a-z-]+)", block, re.M))
    return found


class NoNewPrivilegesTests(unittest.TestCase):
    def test_every_container_has_it_but_the_ones_that_need_more(self):
        found = services()
        self.assertLessEqual(set(NEEDS_MORE), set(found), "a listed container is gone")
        for name, text in found.items():
            with self.subTest(name):
                self.assertEqual(bool(re.search(rf"^ +security_opt:.*{OPTION}", text, re.M)), name not in NEEDS_MORE)

    def test_a_new_module_starts_with_it(self):
        template = (ROOT / "homeserver").read_text().split('NEW_COMPOSE = """', 1)[1].split('"""', 1)[0]
        self.assertIn(f"security_opt: [{OPTION}]", template)


if __name__ == "__main__":
    unittest.main()
