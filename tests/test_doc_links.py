"""A link from one doc to another leads to a file and a heading that exist, and what the architecture pages
name exists too: a renamed section, script or container shows up here and not in front of a reader."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = sorted([*ROOT.glob("*.md"), *ROOT.glob("docs/*.md")])
FENCE = re.compile(r"^ *```.*?^ *```", re.S | re.M)


def anchors(path):
    """The ids GitHub gives the headings of a page."""
    found = set()
    for heading in re.findall(r"^#+ (.+)$", FENCE.sub("", path.read_text()), re.M):
        text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading).strip().lower()
        slug, n = re.sub(r"[^\w\- ]", "", text).replace(" ", "-"), 0
        while (name := f"{slug}-{n}" if n else slug) in found:
            n += 1
        found.add(name)
    return found


class DocLinkTests(unittest.TestCase):
    def test_every_link_leads_to_a_file_and_a_heading(self):
        for doc in DOCS:
            for link in re.findall(r"\]\((?!\w+:)([^)\s]+)\)", FENCE.sub("", doc.read_text())):
                name, _, anchor = link.partition("#")
                target = (doc.parent / name).resolve() if name else doc
                with self.subTest(f"{doc.relative_to(ROOT)}: {link}"):
                    self.assertTrue(target.exists(), f"{doc.relative_to(ROOT)} links to {name}, which isn't there")
                    if anchor and target.suffix == ".md":
                        self.assertIn(anchor, anchors(target),
                                      f"{doc.relative_to(ROOT)} links to {link}, and {target.name} has no such heading")

    def test_what_the_architecture_pages_name_exists(self):
        containers = set(re.findall(r"^    container_name: (\S+)", "".join(
            p.read_text() for p in ROOT.glob("stacks/*/compose.yaml")), re.M))
        for name in ("architecture.md", "requests.md"):
            text = (ROOT / "docs" / name).read_text()
            for path in re.findall(r"`((?:scripts|services|config|stacks|cli|tests)/[\w./-]*)`", text):
                self.assertTrue((ROOT / path).exists(), f"docs/{name} names {path}, which isn't there")
            for container in re.findall(r"^  participant ([a-z][\w-]*)$", text, re.M):
                self.assertIn(container, containers, f"docs/{name} draws {container}, and no compose file has that container")


if __name__ == "__main__":
    unittest.main()
