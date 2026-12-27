"""Everything that reads .env reads what ./homeserver wrote there. A data folder on an external disk has a
space in its name ("/media/you/My Passport"), and ./homeserver writes such a value in quotes: a script that
kept the quotes built its folders from the quoted text, and wrote a line back that Compose can't read."""
import ast
import runpy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
hs = runpy.run_path(str(ROOT / "homeserver"))
VALUES = {"APPDATA_DIR": "/media/you/My Passport/appdata", "MOVIES_DIR": "/media/you/Ann's Disk/films",
          "TS_TAILNET": "tail1234.ts.net", "PLAIN_DIR": "/srv/media", "EMPTY": ""}


class EnvReaderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.env = self.root / ".env"
        for key, value in VALUES.items():
            hs["write_env"](self.env, key, value)

    def test_every_script_reads_a_quoted_value_as_the_cli_does(self):
        self.assertEqual(hs["read_env"](self.env), VALUES)
        readers = []
        for script in sorted((ROOT / "scripts").glob("*.py")):
            source = script.read_text()
            for node in ast.parse(source).body:
                text = ast.get_source_segment(source, node) or ""
                if isinstance(node, ast.FunctionDef) and node.name == "load_env" and "run_path" not in text:  # not another script's reader
                    space = {"ROOT": self.root, "ENV_FILE": self.env, "Path": Path, "re": __import__("re")}
                    exec(compile(ast.Module([node], []), str(script), "exec"), space)
                    with self.subTest(script.name):
                        self.assertEqual(space["load_env"](), VALUES)
                    readers.append(script.name)
        self.assertIn("arr-init.py", readers)

    def test_every_setup_step_sets_a_repeated_key_where_the_readers_look(self):
        for name in ("aiostreams-init.py", "arr-init.py", "media-init.py", "seerr-init.py"):
            script = ROOT / "scripts" / name
            source, space = script.read_text(), {"ROOT": self.root, "ENV_FILE": self.env}
            node = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "set_env")
            exec(compile(ast.Module([node], []), name, "exec"), space)
            self.env.write_text("K=first\nK=\n")
            space["set_env"]("K", "new")
            with self.subTest(name):
                self.assertEqual(hs["read_env"](self.env), {"K": "new"})

    def test_agent_notify_reads_the_last_line_of_this_env_before_the_main_checkout_s(self):
        function = next(line for line in (ROOT / "scripts/agent-notify.sh").read_text().splitlines() if line.startswith("env_get()"))
        (self.root / "main").mkdir()
        (self.root / "main/.env").write_text("K=main\nONLY=there\n")
        self.env.write_text("K=first\nK=last\n")
        out = subprocess.run(["bash", "-euo", "pipefail", "-c", f'repo=$1 main=$1/main\n{function}\nenv_get K; env_get ONLY; env_get NONE', "-", str(self.root)],
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(out, "last\nthere\n")

    def test_a_folder_a_setup_step_saves_is_read_whole_by_the_cli_and_by_bash(self):
        steps = runpy.run_path(str(ROOT / "scripts/arr-init.py"))
        for name in ("load_env", "set_env"):
            steps[name].__globals__["ENV_FILE"] = self.env
        for key in ("APPDATA_DIR", "MOVIES_DIR"):
            folder = steps["load_env"]()[key] + "/immich/upload"  # as the photo library's step makes IMMICH_UPLOAD_DIR
            steps["set_env"]("IMMICH_UPLOAD_DIR", folder)
            self.assertEqual(hs["read_env"](self.env)["IMMICH_UPLOAD_DIR"], folder)
            sourced = subprocess.run(["bash", "-c", 'set -e; . "$1"; printf %s "$IMMICH_UPLOAD_DIR"', "-", str(self.env)],
                                     capture_output=True, text=True)  # as the Makefile and backrest-init.sh read it
            self.assertEqual((sourced.returncode, sourced.stdout, sourced.stderr), (0, folder, ""))
        steps["set_env"]("KUMA_PASSWORD", "abc-DEF_123")
        self.assertIn("\nKUMA_PASSWORD=abc-DEF_123\n", self.env.read_text(), "a value without a space is written as before")


if __name__ == "__main__":
    unittest.main()
