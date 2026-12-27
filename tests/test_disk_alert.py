import os
import pathlib
import re
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
BOOTSTRAP = (ROOT / "scripts/bootstrap-host.sh").read_text()
# The watcher bootstrap-host.sh installs as /usr/local/sbin/homeserver-netwatch.
NETWATCH = re.search(r"cat >> /usr/local/sbin/homeserver-netwatch <<'EOF2'\n(.*?)\nEOF2\n", BOOTSTRAP, re.S).group(1)
# The rules it installs, which the watcher looks for in what nft lists.
RULES = re.search(r"cat >> /etc/homeserver-firewall\.nft <<'EOF2'\n(.*?)\nEOF2\n", BOOTSTRAP, re.S).group(1)

STUBS = {
    "ip": 'echo "default via 192.168.1.1 dev eth0"',
    "docker": "echo 172.17.0.2",
    # Each alert as "<title>|<priority>", one per line; its message goes to $SENT.body.
    "curl": 'while [ $# -gt 0 ]; do case $1 in -H) case $2 in "Title: "*) t=${2#Title: } ;; "Priority: "*) p=${2#Priority: } ;; esac; shift ;; -d) echo "$2" >> "$SENT.body"; shift ;; esac; shift; done; echo "$t|$p" >> "$SENT"',
    "df": 'echo "Filesystem 1024-blocks Used Available Capacity Mounted on"; cat "$DF"',
    "mountpoint": "exit 1",
    "journalctl": "exit 0",
    "wpa_cli": "exit 0",
    # The kernel's table is the file $RULES; the unit puts $GOOD in it, unless $BROKEN is there.
    "nft": '[ "$*" = "list table inet homeserver" ] && cat "$RULES" 2>/dev/null',
    "systemctl": 'echo "$*" >> "$UNITS"; [ ! -e "$BROKEN" ] && cp "$GOOD" "$RULES"',
}


class DiskAlertTests(unittest.TestCase):
    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp())
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        for name, body in STUBS.items():
            (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
            (bin_dir / name).chmod(0o755)
        (self.dir / "fstab").write_text("")
        script = NETWATCH.replace("/run/homeserver-netwatch", str(self.dir / "state"))
        script = script.replace("/var/lib/", str(self.dir) + "/").replace("/etc/fstab", str(self.dir / "fstab"))
        self.script = self.dir / "netwatch"
        self.script.write_text("topic=t\nlogtopic=l\nwifi=\nbackupdir=/srv/backup-drive\n" + script)
        self.env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}",
                    "SENT": str(self.dir / "sent"), "DF": str(self.dir / "df"), "RULES": str(self.dir / "rules"),
                    "BROKEN": str(self.dir / "broken"), "UNITS": str(self.dir / "units"), "GOOD": str(self.dir / "good")}
        for name in ("rules", "good"):
            (self.dir / name).write_text(RULES)

    def run_with(self, percent, gb_free, mount="/", backup=None):
        """One run of the watcher with the fullest disk at this use, and the backup disk at
        backup=(percent, GB free) beside it; returns the space alerts it sent."""
        (self.dir / "df").write_text(f"/dev/nvme0n1p2 950000000 1 {gb_free * 1048576} {percent}% {mount}\n" + (
            f"/dev/sdb1 950000000 1 {backup[1] * 1048576} {backup[0]}% /srv/backup-drive\n" if backup else ""))
        (self.dir / "sent").write_text("")
        (self.dir / "sent.body").write_text("")
        subprocess.run(["sh", str(self.script)], env=self.env, check=True)
        sent = (self.dir / "sent").read_text().splitlines()
        return [line for line in sent if line.startswith(("Disk", "Backup disk", "The server's firewall"))]

    def test_a_disk_past_85_percent_alerts_once_then_louder_under_20_gb(self):
        self.run_with(50, 450)
        self.assertEqual(self.run_with(92, 75), ["Disk 92% full|4"])
        self.assertEqual(self.run_with(95, 45), [])
        self.assertEqual(self.run_with(98, 19), ["Disk almost full: 19 GB left|5"])
        self.assertEqual(self.run_with(99, 10), [])

    def test_the_low_alert_needs_25_gb_back_before_it_can_fire_again(self):
        self.run_with(92, 75)
        self.run_with(98, 19)
        self.assertEqual(self.run_with(97, 22), [])
        self.assertEqual(self.run_with(97, 26), [])
        self.assertEqual(self.run_with(98, 18), ["Disk almost full: 18 GB left|5"])

    def test_the_backup_disk_gets_advice_about_snapshots_not_downloads(self):
        self.assertEqual(self.run_with(86, 127, "/srv/backup-drive"), ["Backup disk 86% full|4"])
        body = (self.dir / "sent.body").read_text()
        self.assertIn("/srv/backup-drive is 86% full. It holds only backups. Backrest shows which plan takes the space", body)
        self.assertNotIn("docker", body.lower())
        self.assertEqual(self.run_with(98, 19, "/srv/backup-drive"), ["Backup disk almost full: 19 GB left|5"])
        self.assertIn("When it fills, new backups fail.", (self.dir / "sent.body").read_text())

    def test_a_fuller_system_disk_does_not_hide_the_backup_disk(self):
        self.assertEqual(self.run_with(92, 75), ["Disk 92% full|4"])
        self.assertEqual(self.run_with(92, 75, backup=(86, 127)), ["Backup disk 86% full|4"])
        self.assertIn("/srv/backup-drive is 86% full. It holds only backups", (self.dir / "sent.body").read_text())
        self.assertEqual(self.run_with(97, 28, backup=(98, 19)), ["Backup disk almost full: 19 GB left|5"])
        self.assertIn("/srv/backup-drive has only 19 GB free.", (self.dir / "sent.body").read_text())
        self.assertEqual(self.run_with(98, 19, backup=(98, 18)), ["Disk almost full: 19 GB left|5"])
        self.assertIn("/ has only 19 GB free.", (self.dir / "sent.body").read_text())

    def test_each_says_it_is_fine_again_for_itself(self):
        self.run_with(92, 75, backup=(86, 127))
        self.assertEqual(self.run_with(70, 280, backup=(86, 127)), ["Disk space is fine again|2"])
        self.assertIn("Every disk but the backup disk is below 80% again.", (self.dir / "sent.body").read_text())
        self.assertEqual(self.run_with(70, 280, backup=(60, 380)), ["Backup disk space is fine again|2"])
        self.assertIn("The backup disk is below 80% again.", (self.dir / "sent.body").read_text())

    def test_a_state_saved_before_the_backup_disk_had_its_own_alert_still_warns_about_it(self):
        (self.dir / "state").write_text("ethernet ok ok full\n")
        self.assertEqual(self.run_with(83, 148, backup=(87, 120)), ["Backup disk 87% full|4"])
        self.assertEqual(self.run_with(83, 148, backup=(87, 120)), [])

    def test_the_system_disk_keeps_its_own_advice(self):
        self.run_with(92, 75)
        self.assertIn("/ is 92% full. aMule pauses below 50 GB free.", (self.dir / "sent.body").read_text())

    def test_below_80_percent_it_says_space_is_fine_again(self):
        self.run_with(98, 19)
        self.assertEqual(self.run_with(70, 280), ["Disk space is fine again|2"])

    def test_firewall_rules_that_are_gone_are_loaded_again_without_a_word(self):
        self.assertEqual(self.run_with(50, 450), [])
        self.assertFalse((self.dir / "units").exists(), "loaded rules are left alone")
        (self.dir / "rules").unlink()
        self.assertEqual(self.run_with(50, 450), [])
        self.assertEqual((self.dir / "units").read_text(), "restart homeserver-firewall.service\n")

    def test_a_table_without_each_of_its_rules_is_not_loaded(self):
        (self.dir / "broken").touch()
        without = [line for line in RULES.splitlines() if "dport" in line or "iifname" in line]
        self.assertEqual(len(without), 7)
        for table in ["table inet homeserver {\n}\n"] + [RULES.replace(line, "") for line in without]:
            with self.subTest(table):
                (self.dir / "state").write_text("ethernet ok ok ok ok ok\n")
                (self.dir / "rules").write_text(table)
                self.assertEqual(self.run_with(50, 450), ["The server's firewall rules aren't loaded|5"])
                self.assertEqual(self.run_with(50, 450), [], "and never that they are loaded again")

    def test_firewall_rules_that_do_not_load_are_one_urgent_alert_until_they_do(self):
        (self.dir / "rules").unlink()
        (self.dir / "broken").touch()
        self.assertEqual(self.run_with(50, 450), ["The server's firewall rules aren't loaded|5"])
        self.assertIn("port 2375", (self.dir / "sent.body").read_text())
        self.assertEqual(self.run_with(50, 450), [])
        (self.dir / "broken").unlink()
        self.assertEqual(self.run_with(50, 450), ["The server's firewall rules are loaded again|2"])
        self.assertEqual(self.run_with(50, 450), [])

    def test_a_state_saved_before_the_firewall_was_watched_says_nothing_new(self):
        (self.dir / "state").write_text("ethernet ok ok ok ok\n")
        self.assertEqual(self.run_with(50, 450), [])


if __name__ == "__main__":
    unittest.main()
