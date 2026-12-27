"""scripts/cli-conformance.py: it catches each break of docs/cli-standard.md, and ./homeserver passes it."""
import json
import os
import runpy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
problems = runpy.run_path(str(ROOT / "scripts/cli-conformance.py"))["problems"]
DOCKER = """#!/bin/sh
case " $* " in
  *" ps "*) echo '[]' ;;
  *" config --format json "*) echo '{"services": {}}' ;;
esac
"""


class ShapeTests(unittest.TestCase):
    def test_a_conforming_answer_passes(self):
        self.assertEqual(problems(0, json.dumps({"ok": True, "next": ["./x up"], "manual": []}, indent=2)), [])
        self.assertEqual(problems(1, '{"ok": false, "problems": []}'), [])
        self.assertEqual(problems(2, '{"ok": false, "error": "unknown flag"}', usage=True), [])

    def test_each_break_is_named(self):
        cases = {
            (0, '{"version": "1"}'): "no boolean `ok`",
            (0, '{"ok": "yes"}'): "no boolean `ok`",
            (1, '{"ok": true}'): "`ok` is true with exit code 1",
            (0, '{"ok": false}'): "`ok` is false with exit code 0",
            (0, '{"ok": true, "next": "./x up"}'): "`next` is not a list of strings",
            (0, '{"ok": true, "manual": "sudo x"}'): "`manual` is not a list",
            (2, '{"ok": false}'): "a usage error has no `error` message",
            (0, '{"ok": true}\n{"ok": true}'): "stdout is not one JSON document",
            (0, "Starting...\n{\"ok\": true}"): "stdout is not one JSON document",
            (0, "[]"): "stdout is a JSON list, not an object",
            (3, '{"ok": false}'): "exit code 3",
        }
        for (code, stdout), expected in cases.items():
            with self.subTest(stdout):
                self.assertTrue(any(p.startswith(expected) for p in problems(code, stdout)), problems(code, stdout))
        self.assertIn("a usage error exits 1, not 2", problems(1, '{"ok": false, "error": "x"}', usage=True))


class HomeserverTests(unittest.TestCase):
    """The real CLI in a throwaway copy, with a docker that answers as an empty server does."""

    def test_homeserver_conforms(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        for path in ROOT.iterdir():  # the CLI finds the repo from its own path: those are copies
            if path.name in ("homeserver", "cli"):
                (shutil.copytree if path.is_dir() else shutil.copy2)(path, root / path.name)
            elif path.name not in ("local", "tests", ".env", ".env.example", ".git"):
                (root / path.name).symlink_to(path)
        (root / ".env.example").write_text((ROOT / ".env.example").read_text().replace("=/srv/", f"={root}/data/"))
        (root / "bin").mkdir()
        (root / "bin/docker").write_text(DOCKER)
        (root / "bin/docker").chmod(0o755)
        env = {**os.environ, "PATH": f"{root / 'bin'}:{os.environ['PATH']}"}
        env.pop("CI", None)
        conformance = lambda *commands: subprocess.run([str(ROOT / "scripts/cli-conformance.py"), str(root / "homeserver"), *commands],
                                                       capture_output=True, text=True, env=env)
        before = conformance("", "modules", "doctor")
        self.assertEqual(before.returncode, 0, "before init: " + before.stdout + before.stderr)
        made = subprocess.run([str(root / "homeserver"), "--json", "init", "--modules", "core", "--no-setup"],
                              capture_output=True, text=True, env=env)
        self.assertEqual(made.returncode, 0, made.stderr + made.stdout)
        ran = conformance("", "modules", "doctor", "status", "urls", "setup --list", "env get", "env get NO_SUCH_KEY",
                          "new mine", "enable finance --dry-run", "up --dry-run", "down --dry-run", "phone",
                          "panel --offline", "env set 'not a name' x")
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        self.assertEqual(ran.stdout.count("✔"), 18, ran.stdout)
        with open(root / ".env", "ab") as f:
            f.write(b"BROKEN=\xff\n")  # a crash before the command runs
        crashed = conformance("modules")
        self.assertEqual(crashed.returncode, 0, crashed.stdout)
        self.assertIn("✔ --json modules  (exit 1)", crashed.stdout, "one JSON answer, ok false, though the CLI crashed")

if __name__ == "__main__":
    unittest.main()
