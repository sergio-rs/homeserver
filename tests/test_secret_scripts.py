"""scripts/debrid-key.sh, scripts/agent-token.sh and scripts/backrest-init.sh hand a secret to the commands they
run on standard input or in the environment, never as an argument, which every user of the machine can read
while the command runs."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Stands in for curl and for a command that isn't a shell builtin: it records its arguments and input.
RECORD = """#!/bin/sh
printf '%s\\n' "$0 $*" >> "$LOG/argv"
cat > "$LOG/$(basename "$0").stdin"
[ "$(basename "$0")" != curl ] || printf '%s' "$CURL_ANSWER"
"""


class SecretScriptTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        (self.dir / "scripts").mkdir()
        (self.dir / "bin").mkdir()
        (self.dir / "log").mkdir()
        for name in ("debrid-key.sh", "agent-token.sh", "backrest-init.sh"):
            shutil.copy(ROOT / "scripts" / name, self.dir / "scripts" / name)
        for name in ("homeserver", "compose.yaml"):
            shutil.copy(ROOT / name, self.dir / name)
        for folder in ("cli", "stacks"):  # what ./homeserver env set loads
            shutil.copytree(ROOT / folder, self.dir / folder, ignore=shutil.ignore_patterns("__pycache__"))
        (self.dir / ".env").write_text("TZ=UTC\nREAL_DEBRID_API_KEY=old\n")
        for name in ("curl", "sed", "grep"):
            (self.dir / "bin" / name).write_text(RECORD)
            (self.dir / "bin" / name).chmod(0o755)

    def run_script(self, name, *args, typed, answer="{}"):
        r = subprocess.run(["bash", str(self.dir / "scripts" / name), *args], input=typed + "\n", capture_output=True, text=True,
                           env={**os.environ, "PATH": f"{self.dir / 'bin'}:{os.environ['PATH']}", "LOG": str(self.dir / "log"), "CURL_ANSWER": answer})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(typed, r.stdout + r.stderr)
        argv = self.dir / "log/argv"
        return r.stdout, argv.read_text() if argv.exists() else ""

    def test_the_debrid_key_reaches_curl_and_env_on_standard_input(self):
        key = "A1b2" * 10
        out, argv = self.run_script("debrid-key.sh", typed=key, answer='{"username": "u", "type": "premium", "expiration": "2027-01-01T00:00:00"}')
        self.assertIn("Saved. Account: u", out)
        self.assertNotIn(key, argv)
        self.assertIn("https://api.real-debrid.com/rest/1.0/user", argv)
        self.assertEqual((self.dir / "log/curl.stdin").read_text().strip(), f"Authorization: Bearer {key}")
        self.assertEqual((self.dir / ".env").read_text(), f"TZ=UTC\nREAL_DEBRID_API_KEY={key}\n")

    def test_the_torbox_key_is_added_when_env_has_none(self):
        key = "0a1b2c3d-" * 4 + "ffff"
        out, argv = self.run_script("debrid-key.sh", "torbox", typed=key, answer='{"data": {"plan": 2, "premium_expires_at": "2027-01-01T00:00:00"}}')
        self.assertIn("Saved. TorBox plan: pro", out)
        self.assertNotIn(key, argv)
        self.assertIn(f"TORBOX_API_KEY={key}\n", (self.dir / ".env").read_text())

    def test_the_agent_token_reaches_env_on_standard_input(self):
        token = "sk-ant-oat01-" + "x_Y-" * 8
        _, argv = self.run_script("agent-token.sh", typed=token)
        self.assertNotIn(token, argv)
        self.assertIn(f"CLAUDE_CODE_OAUTH_TOKEN={token}\n", (self.dir / ".env").read_text())

    def backrest_init(self, **env):
        return subprocess.run(["bash", str(self.dir / "scripts/backrest-init.sh")], capture_output=True, text=True, env={
            **os.environ, "PATH": f"{self.dir / 'bin'}:{os.environ['PATH']}", "LOG": str(self.dir / "log"), **env})

    def stub(self, name, body):
        (self.dir / "bin" / name).write_text(f"#!/bin/sh\n{body}\n")
        (self.dir / "bin" / name).chmod(0o755)

    def backrest_env(self):
        """A server that is ready for backrest-init.sh, with the real sed and a docker that only hashes. Returns its .env."""
        shutil.copytree(ROOT / "config/backrest", self.dir / "config/backrest")
        self.stub("sed", f'exec {shutil.which("sed")} "$@"')
        self.stub("docker", "cat > /dev/null; echo 'me:$2y$12$hash'")
        env = self.dir / ".env"
        env.write_text(f"APPDATA_DIR={self.dir}/apps\nBACKUP_DIR={self.dir}/backups\nBACKREST_USER=\nBACKREST_PASSWORD=\nRESTIC_REPO_PASSWORD=\n")
        return env

    def test_backrest_init_refuses_root_before_it_makes_anything(self):
        env = self.backrest_env()
        self.stub("id", f'[ "$1" = -u ] && echo 0 || exec {shutil.which("id")} "$@"')
        before = env.read_text()
        ran = self.backrest_init()
        self.assertEqual(ran.returncode, 1)
        self.assertIn("without sudo", ran.stderr)
        self.assertEqual((env.read_text(), (self.dir / "apps").exists(), (self.dir / "backups").exists()), (before, False, False))

    def test_a_backrest_init_that_is_cut_off_can_be_run_again(self):
        env, config = self.backrest_env(), self.dir / "apps/backrest/config/config.json"
        self.stub("python3", f'case "$*" in *"$CUT_ON"*) exit 1 ;; esac\nexec {shutil.which("python3")} "$@"')
        for step in ("env set BACKREST_PASSWORD", "env set RESTIC_REPO_PASSWORD"):
            self.assertNotEqual(self.backrest_init(CUT_ON=step).returncode, 0)
            self.assertFalse(config.exists(), "Backrest would start with a password nobody has")
        ran = self.backrest_init(CUT_ON="nothing")
        self.assertEqual(ran.returncode, 0, ran.stderr)
        saved = dict(line.split("=", 1) for line in env.read_text().splitlines())
        self.assertEqual(json.loads(config.read_text())["repos"][0]["password"], saved["RESTIC_REPO_PASSWORD"])
        self.assertTrue(saved["BACKREST_PASSWORD"])
        self.assertEqual([p.name for p in config.parent.iterdir()], ["config.json"])

    def test_backrest_s_passwords_reach_its_config_and_env_but_no_command_line(self):
        shutil.copytree(ROOT / "config/backrest", self.dir / "config/backrest")
        for name in ("python3", "sed", "docker"):  # as themselves, but each writes down how it was called
            real = "cat > /dev/null; echo 'me:$2y$12$hash'" if name == "docker" else f'exec {shutil.which(name)} "$@"'
            (self.dir / "bin" / name).write_text(f"#!/bin/sh\nprintf '%s\\n' \"$0 $*\" >> \"$LOG/argv\"\n{real}\n")
            (self.dir / "bin" / name).chmod(0o755)
        for given in ("", "my own/pass&word"):  # made by the script, or the person's
            shutil.rmtree(self.dir / "apps", ignore_errors=True)
            (self.dir / ".env").write_text(f"APPDATA_DIR={self.dir}/apps\nBACKUP_DIR={self.dir}/backups\nBACKREST_USER=me\n"
                                           f"BACKREST_PASSWORD='{given}'\nRESTIC_REPO_PASSWORD=\n")
            ran = self.backrest_init()
            self.assertEqual(ran.returncode, 0, ran.stderr)
            saved = {line.split("=", 1)[0]: line.split("=", 1)[1].strip("'") for line in (self.dir / ".env").read_text().splitlines()}
            config = self.dir / "apps/backrest/config/config.json"
            self.assertEqual(json.loads(config.read_text())["repos"][0]["password"], saved["RESTIC_REPO_PASSWORD"])
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            self.assertEqual(saved["BACKREST_PASSWORD"], given or saved["BACKREST_PASSWORD"])
            argv = (self.dir / "log/argv").read_text()
            self.assertIn("python3", argv)
            for key in ("BACKREST_PASSWORD", "RESTIC_REPO_PASSWORD"):
                self.assertGreater(len(saved[key]), 10)
                self.assertNotIn(saved[key], argv, key)

    def test_a_key_of_the_wrong_shape_is_refused_before_anything_runs(self):
        r = subprocess.run(["bash", str(self.dir / "scripts/debrid-key.sh")], input="short\n", capture_output=True, text=True,
                           env={**os.environ, "PATH": f"{self.dir / 'bin'}:{os.environ['PATH']}", "LOG": str(self.dir / "log")})
        self.assertEqual(r.returncode, 1)
        self.assertFalse((self.dir / "log/argv").exists())


if __name__ == "__main__":
    unittest.main()
