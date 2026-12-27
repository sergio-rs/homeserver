"""bootstrap-host.sh runs as root: a value from .env lands in the scripts it writes as text, whatever it
holds, and local/host.sh runs only when nobody but root or the owner can change it."""
import getpass
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

BOOTSTRAP = (Path(__file__).resolve().parent.parent / "scripts/bootstrap-host.sh").read_text()
HELPERS = "".join(re.search(rf"^{name}\(\) .*\n", BOOTSTRAP, re.M).group(0) for name in ("env_value", "quoted", "owner_only"))
# The lines that read the topics and write the head of /usr/local/sbin/homeserver-netwatch.
NETWATCH_HEAD = re.search(r"^topic=\$\(env_value.*?^EOF2\n", BOOTSTRAP, re.S | re.M).group(0)


class EnvValuesInRootScriptsTests(unittest.TestCase):
    def head(self, env_text):
        """What the written script's head sets, read back by sh: (topic, logtopic, what the folder holds after)."""
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            if env_text is not None:
                (repo / ".env").write_text(env_text)
            script = HELPERS + NETWATCH_HEAD.replace("/usr/local/sbin/homeserver-netwatch", str(repo / "netwatch"))
            # The script's own shell options: with pipefail, a pipe whose first command fails stops it.
            subprocess.run(["bash", "-euo", "pipefail", "-c", script], check=True, cwd=folder, env={**os.environ, "repo": folder})
            with open(repo / "netwatch", "a") as file:
                file.write('printf "%s\\n" "$topic" "$logtopic"\n')
            r = subprocess.run(["sh", str(repo / "netwatch")], capture_output=True, text=True, cwd=folder, check=True)
            return (*r.stdout.split("\n")[:2], sorted(p.name for p in repo.iterdir()))

    def test_plain_and_quoted_values_arrive_as_they_are_read_elsewhere(self):
        self.assertEqual(self.head("NTFY_TOPIC=home\nNTFY_LOG_TOPIC=\"home-log\"\n")[:2], ("home", "home-log"))
        self.assertEqual(self.head("NTFY_TOPIC='single'\n")[:2], ("single", "homeserver-log"))
        self.assertEqual(self.head("TZ=UTC\n")[:2], ("homeserver", "homeserver-log"))

    def test_a_fresh_machine_has_no_env_file_yet_and_gets_the_defaults(self):
        # The README's first step is bootstrap, before ./homeserver init makes .env. A machine
        # without a Wi-Fi card (CI's runner is one) also takes the line that looks for it.
        self.assertEqual(self.head(None), ("homeserver", "homeserver-log", ["netwatch"]))

    def test_a_value_with_shell_syntax_is_text_and_runs_nothing(self):
        for value in ("x; touch pwned", "$(touch pwned)", "`touch pwned`", "it's; touch pwned; echo 'x", "a b\tc & touch pwned"):
            with self.subTest(value=value):
                topic, _, files = self.head(f"NTFY_TOPIC={value}\n")
                self.assertEqual(topic, value)
                self.assertEqual(files, [".env", "netwatch"])


class HostFoldersTests(unittest.TestCase):
    """The step that makes /srv's folders, run on a folder of the test's, with chown and mountpoint replaced."""
    STEP = re.search(r'^step "Host folders"\n(.*?)^\nstep ', BOOTSTRAP, re.S | re.M).group(1)

    def owned_after(self, mounted="", appdata_mode=None):
        """(the folders chowned, /srv/appdata's mode afterwards); appdata_mode: it exists already, with that mode."""
        with tempfile.TemporaryDirectory() as folder:
            if appdata_mode is not None:
                (Path(folder) / "srv/appdata").mkdir(parents=True)
                (Path(folder) / "srv/appdata").chmod(appdata_mode)
            stubs = (f'chown() {{ [[ $1 == -R ]] && shift; shift; printf "%s\\n" "$@" >> "{folder}/chowned"; }}\n'
                     f'mountpoint() {{ [[ $2 == "{folder}/srv/{mounted}" ]]; }}\n')
            subprocess.run(["bash", "-euc", stubs + self.STEP.replace("/srv", f"{folder}/srv")], check=True,
                           env={**os.environ, "user": "you"}, stdout=subprocess.DEVNULL)
            return ({str(Path(line).relative_to(f"{folder}/srv")) for line in (Path(folder) / "chowned").read_text().split()},
                    (Path(folder) / "srv/appdata").stat().st_mode & 0o777)

    def test_every_folder_init_needs_to_keep_its_data_in_srv_is_the_users(self):
        owned, _ = self.owned_after()
        self.assertEqual(owned, {"appdata", "backups", "debrid", "media", "library"})

    def test_other_users_cannot_open_the_apps_data_on_a_new_install_or_a_re_run(self):
        for before in (None, 0o755, 0o777):
            with self.subTest(before=before and oct(before)):
                self.assertEqual(oct(self.owned_after(appdata_mode=before)[1]), "0o700")

    def test_a_disk_mounted_for_the_films_keeps_its_owner(self):
        owned, _ = self.owned_after(mounted="media")
        self.assertNotIn("media", owned)
        self.assertIn("library", owned)

    def test_the_mount_point_of_an_unplugged_disk_does_not_stop_the_step(self):
        self.assertIn('chown "$user:$user" /srv/media 2>/dev/null || true', self.STEP)


class OwnAdditionsTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.file = Path(self.dir.name) / "host.sh"
        self.file.write_text("echo ran\n")
        self.file.chmod(0o644)

    def allowed(self, user):
        return subprocess.run(["bash", "-c", HELPERS + 'owner_only "$1"', "-", str(self.file)], env={**os.environ, "user": user}).returncode == 0

    def test_the_owners_file_runs(self):
        self.assertTrue(self.allowed(getpass.getuser()))

    def test_a_file_others_can_write_does_not(self):
        for mode in (0o664, 0o646, 0o666):
            with self.subTest(mode=oct(mode)):
                self.file.chmod(mode)
                self.assertFalse(self.allowed(getpass.getuser()))

    def test_another_users_file_does_not(self):
        other = "nobody" if getpass.getuser() != "nobody" else "daemon"
        self.assertEqual(self.allowed(other), os.geteuid() == 0)  # root's own file is fine for anyone

    def test_bootstrap_sources_it_only_after_the_check(self):
        self.assertRegex(BOOTSTRAP, r'if owner_only "\$repo/local/host\.sh"; then\n    # shellcheck source=/dev/null\n    \. "\$repo/local/host\.sh"\n  else')
        self.assertEqual(BOOTSTRAP.count('. "$repo/local/host.sh"'), 1)


class CrashSettingsTests(unittest.TestCase):
    STEP = re.search(r"^cat > /etc/sysctl.d/90-homeserver-reboot.conf.*?^sysctl .*?\n", BOOTSTRAP, re.S | re.M).group(0)

    def test_a_kernel_without_the_settings_doesnt_stop_the_script(self):
        # The real sysctl, on names no kernel has, so the test changes nothing.
        with tempfile.TemporaryDirectory() as folder:
            step = self.STEP.replace("/etc/sysctl.d", folder).replace("kernel.", "kernel.homeserver_test_")
            path = {**os.environ, "PATH": os.environ["PATH"] + ":/usr/sbin:/sbin"}
            subprocess.run(["bash", "-euo", "pipefail", "-c", step], check=True, capture_output=True, env=path)


class WatchdogStepTests(unittest.TestCase):
    """systemd takes over the watchdog chip, unless another program already holds it."""
    STEP = re.search(r"^watchdog_on\(\) .*?^fi\n(?=\nstep )", BOOTSTRAP, re.S | re.M).group(0)

    def run_step(self, state, ours=False, after="active", counts=True):
        """The chip's state before the step, and what it is once systemd has read its settings again."""
        with tempfile.TemporaryDirectory() as folder:
            chip, conf = Path(folder) / "watchdog/watchdog0/state", Path(folder) / "conf.d/homeserver-watchdog.conf"
            if state:
                chip.parent.mkdir(parents=True)
                chip.write_text(state + "\n")
            if ours:
                conf.parent.mkdir()
                conf.write_text("old")
            step = (self.STEP.replace("/sys/class/watchdog", f"{folder}/watchdog")
                    .replace("/etc/systemd/system.conf.d", str(conf.parent)))
            stub = f'systemctl() {{ [[ ! -e "{chip}" ]] || {{ echo {after} > "{chip}"; echo 120 > "{chip.parent}/timeleft"; }}; }}\n'
            stub += f'sleep() {{ {f"echo 119 > {chip.parent}/timeleft" if counts else ":"}; }}\n'
            said = subprocess.run(["bash", "-euo", "pipefail", "-c", stub + step], capture_output=True, text=True, check=True).stdout
            return said, conf.read_text() if conf.exists() else None

    def test_a_free_chip_is_taken_and_a_second_run_keeps_it(self):
        for state, ours in (("inactive", False), ("active", True)):
            said, conf = self.run_step(state, ours)
            self.assertEqual(said, "On, with the hardware watchdog.\n")
            self.assertIn("RuntimeWatchdogSec=2min", conf)

    def test_a_chip_another_program_feeds_is_left_to_it(self):
        said, conf = self.run_step("active")
        self.assertIn("Another program", said)
        self.assertIsNone(conf)

    def test_a_chip_that_never_counts_is_not_called_on(self):
        self.assertIn("wasn't seen moving", self.run_step("inactive", counts=False)[0])

    def test_a_machine_without_one_goes_on_and_says_so(self):
        self.assertIn("No hardware watchdog", self.run_step(None)[0])


if __name__ == "__main__":
    unittest.main()
