"""A module that ships is in every place a person looks for it. Each failure names the file to edit; the steps
for a new app are in CONTRIBUTING.md, "Adding an app"."""
import re
import runpy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = {name: m for name, m in runpy.run_path(str(ROOT / "homeserver"))["load_modules"](ROOT).items() if not m.get("local")}


class ModuleDocsTests(unittest.TestCase):
    def same(self, listed, shipped, place, how):
        self.assertFalse(shipped - listed, f"{place} lacks {', '.join(sorted(shipped - listed))}: {how}")
        self.assertFalse(listed - shipped, f"{place} still has {', '.join(sorted(listed - shipped))}, which no module.toml has: remove it")

    def test_the_readme_lists_every_module(self):
        section = (ROOT / "README.md").read_text().split("## What you can run\n")[1].split("<details>")[0]
        self.same(set(re.findall(r"^\|[^|]*\|[^|]*\| `([a-z0-9-]+)` \|", section, re.M)), set(MODULES),
                  'README.md, the table under "What you can run",', "add a row with what it does, its name and the apps it uses")

    def test_the_readme_lists_every_extra(self):
        extras = {f"{name}+{extra}" for name, m in MODULES.items() for extra in m.get("extras", {})}
        self.same(set(re.findall(r"^\| `([a-z0-9-]+\+[a-z0-9-]+)` \|", (ROOT / "README.md").read_text(), re.M)), extras,
                  'README.md, the table under "Extras some modules have",', "add a row with what it adds")

    def test_the_runbook_has_a_section_for_every_module(self):
        section = (ROOT / "docs/runbook.md").read_text().split("\n## Modules\n")[1].split("\n## ")[0]
        self.same(set(re.findall(r"^### .+ \(`([a-z0-9-]+)`\)$", section, re.M)), set(MODULES),
                  'docs/runbook.md, under "Modules",', "add a section headed ### Its title (`its-name`), like the others")

    def test_the_dashboard_has_a_tile_for_every_module_with_a_page(self):
        tiles = set(re.findall(r"^    - .+:  # (\S+)$", (ROOT / "config/homepage/services.yaml").read_text(), re.M))
        for name, m in MODULES.items():
            services = set(re.findall(r"^  ([a-z0-9-]+):$", (ROOT / "stacks" / name / "compose.yaml").read_text(), re.M))
            if m.get("urls"):
                self.assertTrue(services & tiles, f"config/homepage/services.yaml has no tile for {name}, which has the address "
                                f"{m['urls'][0]}: add one, and end its first line with # and the Compose service")


if __name__ == "__main__":
    unittest.main()
