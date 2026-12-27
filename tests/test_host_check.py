"""host-check.sh reads your own checks from local/host-check.sh, and only when nobody but root or you
can change that file (as bootstrap-host.sh does with local/host.sh)."""
import getpass
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST_CHECK = (ROOT / "scripts/host-check.sh").read_text()
BOOTSTRAP = (ROOT / "scripts/bootstrap-host.sh").read_text()
HELPERS = "".join(re.search(rf"^{name}\(\) .*\n", HOST_CHECK, re.M).group(0) for name in ("ok", "warn", "info"))
# From the hook's comment to the end of the script: nothing else runs after your own checks.
HOOK = HOST_CHECK[HOST_CHECK.index("# Your own checks"):]


class OwnChecksTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.repo)])
        (self.repo / "scripts").mkdir()
        (self.repo / "local").mkdir()
        (self.repo / "scripts/host-check.sh").write_text("set -uo pipefail\n" + HELPERS + HOOK)
        self.own = self.repo / "local/host-check.sh"

    def write(self, mode=0o644):
        self.own.write_text('ok "The garden pump answers"\nwarn "No rain sensor"\ninfo "Tank: 80 l"\n'
                            f'touch "{self.repo}/ran"\n')
        self.own.chmod(mode)

    def run_check(self, sudo_user=None):
        env = {k: v for k, v in os.environ.items() if k != "SUDO_USER"}
        if sudo_user:
            env["SUDO_USER"] = sudo_user
        r = subprocess.run(["bash", str(self.repo / "scripts/host-check.sh")], env=env, capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return re.sub(r"\x1b\[\d+m", "", r.stdout), (self.repo / "ran").exists()

    def test_without_the_file_nothing_is_said(self):
        self.assertEqual(self.run_check(), ("", False))

    def test_your_checks_run_and_report_like_the_scripts_own(self):
        self.write()
        self.assertEqual(self.run_check(), ("  ok    The garden pump answers\n  warn  No rain sensor\n"
                                            "        Tank: 80 l\n", True))

    def test_a_file_others_can_write_is_skipped_and_the_fix_is_named(self):
        for mode in (0o664, 0o646):
            with self.subTest(mode=oct(mode)):
                self.write(mode)
                out, ran = self.run_check()
                self.assertFalse(ran)
                self.assertIn(f"warn  Skipped: someone other than {getpass.getuser()} can change it", out)
                self.assertIn(f"chmod go-w {self.own}", out)

    def test_under_sudo_the_file_must_be_the_person_s_or_root_s(self):
        self.write()
        other = "nobody" if getpass.getuser() != "nobody" else "daemon"
        self.assertEqual(self.run_check(sudo_user=other)[1], os.geteuid() == 0)  # root's own file is fine for anyone
        (self.repo / "ran").unlink(missing_ok=True)
        self.assertTrue(self.run_check(sudo_user=getpass.getuser())[1])

    def test_the_check_is_bootstrap_s_and_comes_before_the_only_read(self):
        owner_only = re.search(r"^owner_only\(\) .*\n", BOOTSTRAP, re.M).group(0)
        self.assertIn(owner_only, HOOK)
        self.assertRegex(HOOK, r'if owner_only "\$own"; then\n    # shellcheck source=/dev/null\n    \. "\$own"\n  else')
        self.assertEqual(HOST_CHECK.count('. "$own"'), 1)


class FirewallTests(unittest.TestCase):
    """The firewall lines, with id, systemctl and nft replaced and the rules file in the test's folder."""
    BLOCK = HOST_CHECK[HOST_CHECK.index("# The rules the kernel holds"):HOST_CHECK.index("# sshd uses the first value")]
    RULES = re.search(r"homeserver-firewall\.nft <<'EOF2'\n(.*?)\nEOF2", BOOTSTRAP, re.S).group(1)

    def said(self, uid=1000, unit="active", loaded=None):
        """(how many lines are ok, how many warn, all of it); loaded: what nft lists, None when the table isn't there."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "rules").write_text(self.RULES)
            stubs = (f'id() {{ echo {uid}; }}\nsystemctl() {{ echo {unit}; }}\n'
                     'nft() { [[ $EXPECT == yes ]] && printf "%s\\n" "$LOADED"; }\n')
            script = "set -uo pipefail\n" + HELPERS + stubs + self.BLOCK.replace("/etc/homeserver-firewall.nft", f"{tmp}/rules")
            r = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                               env={**os.environ, "LOADED": loaded or "", "EXPECT": "no" if loaded is None else "yes"})
        out = re.sub(r"\x1b\[\d+m", "", r.stdout)
        self.assertEqual(r.stderr, "")
        return out.count("  ok  "), out.count("  warn  "), out

    def test_root_goes_by_the_loaded_rules_not_by_the_file(self):
        self.assertEqual(self.said(uid=0, loaded=self.RULES)[:2], (4, 0))
        self.assertEqual(self.said(uid=0, loaded=None)[:2], (0, 4), "the unit is active and the file is there, but the kernel has nothing")
        self.assertEqual(self.said(uid=0, loaded='table inet homeserver {\n\ttcp dport 8080 iifname != "lo" drop\n}')[:2], (1, 3))
        for version in ("ip daddr 100.64.0.0/10", "ip6 daddr fd7a:115c:a1e0::/48"):
            rules = "\n".join(line for line in self.RULES.splitlines() if f'"tailscale0" {version}' not in line)
            self.assertIn("  warn  An app that is broken into", self.said(uid=0, loaded=rules)[2], version)

    def test_anyone_else_goes_by_the_unit_and_is_told_how_to_see_the_rules(self):
        ok, warn, out = self.said(unit="active")
        self.assertEqual((ok, warn), (4, 0))
        self.assertIn("run with sudo to read the loaded rules themselves", out)
        self.assertEqual(self.said(unit="failed")[:2], (0, 4), "the file is there, but it didn't load")

    def test_it_names_every_user_the_docker_api_rule_lets_in(self):
        self.assertIn("Only root, you and the apps' user (PUID) reach the Docker API proxy", self.said()[2])


class RebootsByItselfTests(unittest.TestCase):
    """After a crash or a freeze, a machine that doesn't reboot by itself stays off: that is the warning."""
    BLOCK = HOST_CHECK[HOST_CHECK.index("if (( $(cat /proc/sys/kernel/panic"):HOST_CHECK.index("# The rules the kernel holds")]

    def said(self, state=None, panic="10", timeleft=None, counts=False, gone=False):
        with tempfile.TemporaryDirectory() as folder:
            chip = Path(folder) / "watchdog0"
            (Path(folder) / "panic").write_text(panic + "\n")
            if state:
                chip.mkdir()
                (chip / "state").write_text(state + "\n")
            if timeleft:
                (chip / "timeleft").write_text(timeleft + "\n")
            sleep = f'sleep() {{ {f"echo 119 > {chip}/timeleft" if counts else f"rm {chip}/timeleft" if gone else ":"}; }}\n'
            block = self.BLOCK.replace("/sys/class/watchdog", folder).replace("/proc/sys/kernel/panic", f"{folder}/panic")
            return subprocess.run(["bash", "-c", "set -uo pipefail\n" + HELPERS + sleep + block],
                                  capture_output=True, text=True, check=True).stdout

    def test_a_kernel_crash(self):
        self.assertIn("reboots by itself after a kernel crash", self.said(panic="10"))
        self.assertIn("A kernel crash needs someone", self.said(panic="0"))

    def test_a_chip_in_use_unused_and_absent_each_say_so(self):
        self.assertIn("by itself if it freezes whole", self.said("active", timeleft="120", counts=True))
        self.assertIn("freezes whole needs someone to restart it (re-run bootstrap)", self.said("inactive"))
        self.assertIn("No hardware watchdog", self.said(None))

    def test_a_chip_not_seen_counting_is_not_trusted(self):
        for case in ({"timeleft": "120"}, {}, {"timeleft": "120", "gone": True}):
            self.assertIn("counter doesn't move", self.said("active", **case))


class MountedDisksTests(unittest.TestCase):
    def test_a_mount_point_with_a_space_is_found_and_named_as_spelled(self):
        # fstab writes a space as \040.
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(tmp)])
        (tmp / "fstab").write_text("/mnt/a /srv/media/Galego/Dragon\\040Ball none bind,nofail 0 0\n"
                                   "/mnt/b /srv/media/Galego/Dragon\\040Ball\\040Z none bind,nofail 0 0\n")
        block = HOST_CHECK[HOST_CHECK.index("# Disks added"):HOST_CHECK.index("# One line per filesystem")]
        script = (HELPERS + 'mountpoint() { [[ $2 == "/srv/media/Galego/Dragon Ball" ]]; }\ndirs=()\n'
                  + block.replace("/etc/fstab", str(tmp / "fstab")) + 'printf "%s\\n" "${dirs[@]}"\n')
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        self.assertEqual(re.sub(r"\x1b\[\d+m", "", r.stdout),
                         "  warn  /srv/media/Galego/Dragon Ball Z not mounted (disk unplugged?)\n"
                         "/srv/media/Galego/Dragon Ball\n")


class PrivateFoldersTests(unittest.TestCase):
    """The lines about the folders that hold the apps' files unencrypted, run in a clone of the test's."""
    PRIVATE = re.search(r"^private\(\) \{\n.*?^\}\n", HOST_CHECK, re.S | re.M).group(0)
    BLOCK = re.search(r"^env_value\(\) .*?(?=^# Disks added)", HOST_CHECK, re.S | re.M).group(0)

    def said(self, appdata=None, restores=None, env=""):
        """What the check prints; appdata, restores: the mode of each folder, None when it isn't there.
        env: the .env, with {tmp} for the test's folder. Without one the folders are /srv's."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(tmp)])
        values = hs_env(env.format(tmp=tmp))
        for folder, mode in ((values.get("APPDATA_DIR", f"{tmp}/srv/appdata"), appdata),
                             (values.get("BACKUP_DIR", f"{tmp}/srv/backups") + "/restores", restores)):
            if mode is not None:
                Path(folder).mkdir(parents=True)
                Path(folder).chmod(mode)
        (tmp / "scripts").mkdir()
        (tmp / "scripts/host-check.sh").write_text(HELPERS + self.PRIVATE + self.BLOCK.replace("/srv", f"{tmp}/srv"))
        if env:
            (tmp / ".env").write_text(env.format(tmp=tmp))
        r = subprocess.run(["bash", str(tmp / "scripts/host-check.sh")], capture_output=True, text=True)
        return re.sub(r"\x1b\[\d+m", "", r.stdout + r.stderr).replace(str(tmp), "")

    def test_folders_only_their_owner_can_open_pass(self):
        self.assertEqual(self.said(0o700, 0o700), "  ok    Only you can open the apps' data in /srv/appdata\n"
                                                  "  ok    Only you can open what a backup restores in /srv/backups/restores\n")

    def test_a_folder_anyone_else_can_open_warns_with_the_fix(self):
        for mode in (0o755, 0o750, 0o701, 0o704):
            with self.subTest(mode=oct(mode)):
                self.assertEqual(
                    self.said(mode, mode),
                    "  warn  Other users of this machine can read the apps' data in /srv/appdata, passwords and keys included "
                    "(./homeserver up closes it)\n"
                    "  warn  Other users of this machine can read what a backup restores in /srv/backups/restores, "
                    "the apps' files as they were (./homeserver up closes it)\n")

    def test_the_folders_are_the_ones_env_names(self):
        env = 'APPDATA_DIR="{tmp}/data/my apps"\nBACKUP_DIR={tmp}/copies\n'
        self.assertEqual(self.said(0o755, 0o700, env),
                         "  warn  Other users of this machine can read the apps' data in /data/my apps, passwords and keys included "
                         "(./homeserver up closes it)\n"
                         "  ok    Only you can open what a backup restores in /copies/restores\n")

    def test_a_folder_that_is_not_there_says_nothing(self):
        self.assertEqual(self.said(), "")


def hs_env(text):
    return {k: v.strip('"') for k, _, v in (line.partition("=") for line in text.splitlines())}
