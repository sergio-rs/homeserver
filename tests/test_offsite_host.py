"""scripts/offsite-host.sh and offsite-prune.py: what a prune may keep and take away, and that the
repository's password travels on standard input, never as an argument."""
import datetime
import os
import runpy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts/offsite-host.sh"
# Stands in for ssh: it records the command for the other machine and what it would read there.
RECORD = """#!/bin/sh
printf '%s\\n' "$*" > "$LOG/command"
cat > "$LOG/stdin"
"""
PASSWORD = "correct-horse-battery"
prune = runpy.run_path(str(SCRIPT.with_name("offsite-prune.py")))


class PruneTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        (self.dir / "ssh").write_text(RECORD)
        (self.dir / "ssh").chmod(0o755)

    def run_script(self, *args, ok=True, **env):
        r = subprocess.run(["bash", str(SCRIPT), *args], input=PASSWORD + "\n", capture_output=True, text=True,
                           env={**os.environ, "OFFSITE_SSH": str(self.dir / "ssh"), "LOG": str(self.dir),
                                "XDG_CONFIG_HOME": str(self.dir), **env})
        self.assertEqual(r.returncode == 0, ok, r.stdout + r.stderr)
        return r

    def test_the_password_is_all_the_other_machine_reads(self):
        self.run_script("prune", "pi@backup")
        command = (self.dir / "command").read_text().strip()
        self.assertEqual(command, "pi@backup sudo -n /usr/local/sbin/offsite-prune homeserver")
        self.assertEqual((self.dir / "stdin").read_text(), PASSWORD + "\n")

    def test_the_monthly_run_reads_the_password_from_the_server_and_fails_aloud(self):
        (self.dir / "ssh").write_text('#!/bin/sh\ncase $1 in server) echo from-the-server;; *) cat > "$LOG/stdin"; echo pruned;; esac\n')
        self.assertIn("pruned", self.run_script("monthly", "laptop", "server").stdout)
        self.assertEqual((self.dir / "stdin").read_text(), "from-the-server\n")
        (self.dir / "ssh").write_text("#!/bin/sh\necho no way in >&2; exit 255\n")
        (self.dir / "scripts").mkdir()  # A checkout without .env, so nothing is sent.
        shutil.copy(SCRIPT, self.dir / "scripts")
        r = subprocess.run(["bash", str(self.dir / "scripts/offsite-host.sh"), "monthly", "laptop", "server"], capture_output=True,
                           text=True, env={**os.environ, "OFFSITE_SSH": str(self.dir / "ssh")})
        self.assertEqual((r.returncode, "no way in" in r.stderr), (1, True))

    def test_setup_wants_a_disk_or_a_limit(self):
        for args in ((), ("--limit",), ("--limit", "all"), ("--limit", "0")):
            with self.subTest(args=args):
                self.assertEqual(self.run_script("setup", "pi@backup", *args, ok=False).returncode, 2)
                self.assertFalse((self.dir / "command").exists())
        self.run_script("setup", "pi@backup", "--limit", "800")
        self.assertTrue((self.dir / "command").exists())


    def test_google_drive_takes_a_speed_and_a_login_that_is_never_an_argument(self):
        for args in (("--cloud",), ("--cloud", "fast"), ("--cloud", "0")):
            with self.subTest(args=args):
                self.assertEqual(self.run_script("setup", "pi@backup", *args, ok=False).returncode, 2)
        self.run_script("setup", "pi@backup", "--cloud", "6")
        self.assertIn(" 6 ", (self.dir / "command").read_text())
        serve = next(line for line in (self.dir / "stdin").read_text().splitlines() if "rclone serve restic" in line and "command=" in line)
        for flag in ("--append-only", "--private-repos", "--htpasswd $HTPASSWD", "--addr $ip:$port"):
            self.assertIn(flag, serve)
        login = subprocess.run(["bash", str(SCRIPT), "cloud-login", "pi@backup"], input="an-id.apps\nthe-secret\n", text=True,
                               capture_output=True, env={**os.environ, "OFFSITE_SSH": str(self.dir / "ssh"), "LOG": str(self.dir)})
        self.assertEqual(login.returncode, 0, login.stderr)
        self.assertIn("53682:127.0.0.1:53682", (self.dir / "command").read_text())
        self.assertNotIn("the-secret", (self.dir / "command").read_text())
        script = (self.dir / "stdin").read_text()
        self.assertIn("secret=the-secret", script)
        for step in ("scope = drive.file", "rclone config reconnect cloud:"):
            self.assertIn(step, script)
        for bad in ("an-id\n$(reboot)\n", "\n\n"):  # it becomes part of a script there
            with self.subTest(bad=bad):
                r = subprocess.run(["bash", str(SCRIPT), "cloud-login", "pi@backup"], input=bad, text=True, capture_output=True,
                                   env={**os.environ, "OFFSITE_SSH": str(self.dir / "ssh"), "LOG": str(self.dir)})
                self.assertEqual(r.returncode, 2)


class RulesTests(unittest.TestCase):
    NOW = datetime.datetime(2027, 1, 20, 12, tzinfo=datetime.timezone.utc)

    def test_the_default_keeps_a_year_whatever_the_dates_of_the_rest(self):
        # A rule that keeps one snapshot per day, week or month lets whoever took over the server
        # replace the real ones: an empty snapshot dated later the same day takes each one's place.
        default = next(line for line in SCRIPT.read_text().splitlines() if line.startswith("KEEP="))
        self.assertEqual(default, 'KEEP="--keep-within 1y"')

    def test_each_plan_has_its_rule_and_the_others_share_one(self):
        keep = prune["rules"]("# mine\n* --keep-within 30d --keep-monthly 6\n\nplan:manga --keep-within 30d  # big\n")
        snapshots = [{"short_id": "a", "time": "2027-01-19T03:00:00.123456789+01:00", "tags": ["plan:manga", "created-by:x"]},
                     {"short_id": "b", "time": "2027-01-18T03:00:00Z", "tags": ["plan:appdata"]},
                     {"short_id": "c", "time": "2027-01-18T03:00:00Z", "tags": ["mine"]}, {"short_id": "d", "time": "2027-01-18T03:00:00Z"}]
        self.assertEqual(prune["plan"](snapshots, keep, self.NOW),
                         [("plan:appdata", ["--keep-within", "30d", "--keep-monthly", "6", "--keep-tag", "plan:manga"]),
                          ("plan:manga", ["--keep-within", "30d", "--keep-tag", "plan:appdata"])])

    def test_it_stops_for_a_backup_to_any_repository_here(self):
        data = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, data)
        for name in ("homeserver", "other"):
            (data / name / "locks").mkdir(parents=True)
            (data / name / "locks/a").touch()
            os.utime(data / name / "locks/a", (1000, 1000))  # From a backup that died long ago.
        ran = []
        prune["stop_if_free"](data, run=lambda *a, **k: ran.append(a), now=lambda: 9000)
        self.assertEqual(len(ran), 1)

        def begins(*args, **kwargs):  # A backup that starts just before the service stops.
            os.utime(data / "other/locks/a", (8999, 8999))
        with self.assertRaises(SystemExit) as stopped:
            prune["stop_if_free"](data, run=begins, now=lambda: 9000)
        self.assertIn("other", str(stopped.exception))
        with self.assertRaises(SystemExit):  # One already running: the service isn't touched.
            prune["stop_if_free"](data, run=lambda *a, **k: self.fail("stopped"), now=lambda: 9000)

    def test_a_snapshot_from_the_future_stops_it(self):
        for time in ("2027-02-20T03:00:00Z", "2027-01-20T12:00:01Z"):
            with self.subTest(time=time), self.assertRaises(SystemExit) as stopped:
                prune["plan"]([{"short_id": "bad1", "time": time, "tags": ["plan:a"]}], {"*": []}, self.NOW)
            self.assertIn("bad1", str(stopped.exception))

    def test_a_flood_of_made_up_plans_stops_it(self):
        with self.assertRaises(SystemExit):
            prune["plan"]([{"short_id": str(n), "time": "2027-01-18T03:00:00Z", "tags": [f"plan:{n}"]} for n in range(101)], {"*": []}, self.NOW)

    def test_a_rule_can_only_keep(self):
        for text in ("", "plan:a --keep-within 1y", "* --keep-within", "* --prune now", "*", "* --repo /etc"):
            with self.subTest(text=text), self.assertRaises(SystemExit):
                prune["rules"](text)


if __name__ == "__main__":
    unittest.main()
