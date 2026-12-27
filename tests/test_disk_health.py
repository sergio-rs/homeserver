"""What scripts/disk-health.py tells the phone, from smartctl's answers for the three kinds of disk
it has met: a SATA SSD, an NVMe SSD, and an NVMe SSD behind a USB bridge that smartctl doesn't know."""
import json
import runpy
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
script = runpy.run_path(str(ROOT / "scripts/disk-health.py"))
disks, read, reading, plan = (script[name] for name in ("disks", "read", "reading", "plan"))

LSBLK = {"blockdevices": [
    {"name": "sda", "tran": "sata", "type": "disk", "model": "Samsung SSD 750 EVO 120GB", "mountpoints": [],
     "children": [{"name": "sda1", "type": "part", "mountpoints": ["/srv/media/library/galego/Dragon Ball", "/srv/galego-ssd"]}]},
    {"name": "sdb", "tran": "usb", "type": "disk", "model": "CT1000X9SSD9", "mountpoints": [],
     "children": [{"name": "sdb1", "type": "part", "mountpoints": ["/srv/backup-drive"]}]},
    {"name": "zram0", "tran": None, "type": "disk", "model": None, "mountpoints": ["[SWAP]"]},
    {"name": "nvme0n1", "tran": "nvme", "type": "disk", "model": "CT1000P3SSD8", "mountpoints": [],
     "children": [{"name": "nvme0n1p1", "type": "part", "mountpoints": ["/boot/efi"]},
                  {"name": "nvme0n1p2", "type": "part", "mountpoints": ["/"]},
                  {"name": "nvme0n1p3", "type": "part", "mountpoints": ["[SWAP]"]}]}]}


def sata(reallocated=12, passed=True):
    return {"device": {"name": "/dev/sda", "type": "sat"}, "serial_number": "S33M", "smart_status": {"passed": passed},
            "ata_smart_attributes": {"table": [
                {"id": 5, "name": "Reallocated_Sector_Ct", "raw": {"value": reallocated}},
                {"id": 9, "name": "Power_On_Hours", "raw": {"value": 12048}},
                {"id": 187, "name": "Uncorrectable_Error_Cnt", "raw": {"value": 0}}]}}


def nvme(warning=0, media_errors=0, device="/dev/nvme0n1", kind="nvme"):
    return {"device": {"name": device, "type": kind}, "serial_number": "2245E", "smart_status": {"passed": not warning},
            "nvme_smart_health_information_log": {"critical_warning": warning, "media_errors": media_errors,
                                                  "num_err_log_entries": 1614}}


def found(data, device="/dev/sda", model="Samsung SSD 750 EVO 120GB", mounts=("/srv/galego-ssd",)):
    return [(device, model, list(mounts), reading(data))]


class DisksTests(unittest.TestCase):
    def test_real_disks_with_where_each_is_mounted_and_no_swap_in_ram(self):
        self.assertEqual(disks(LSBLK), [
            ("/dev/sda", "sata", "Samsung SSD 750 EVO 120GB", ["/srv/galego-ssd"]),
            ("/dev/sdb", "usb", "CT1000X9SSD9", ["/srv/backup-drive"]),
            ("/dev/nvme0n1", "nvme", "CT1000P3SSD8", ["/boot/efi", "/"])])


class ReadTests(unittest.TestCase):
    def smartctl(self, answers):
        """A smartctl that answers by its -d type; the calls it got land in self.asked."""
        self.asked = []

        def run(command, **_):
            kind = command[command.index("-d") + 1] if "-d" in command else ""
            self.asked.append(kind)
            return subprocess.CompletedProcess(command, 0, json.dumps(answers.get(kind, {"smartctl": {"exit_status": 1}})), "")
        return run

    def test_a_virtual_machine_has_no_disk_to_watch_and_that_is_no_failure(self):
        from unittest import mock
        virtual = {"blockdevices": [{"name": "vda", "tran": "virtio", "type": "disk", "model": None, "mountpoints": [],
                                     "children": [{"name": "vda1", "type": "part", "mountpoints": ["/"]}]}]}
        self.assertEqual(disks(virtual), [])
        lsblk = lambda cmd, **_: subprocess.CompletedProcess(cmd, 0, json.dumps(virtual), "")
        with mock.patch.object(script["shutil"], "which", return_value="/usr/sbin/smartctl"), \
                mock.patch.object(script["subprocess"], "run", lsblk), mock.patch("sys.argv", ["disk-health.py"]), \
                mock.patch("builtins.print") as said:
            self.assertIsNone(script["main"]())  # before: SystemExit, and a failed unit every hour
        self.assertIn("virtual machine", said.call_args[0][0])

    def test_a_usb_disk_is_asked_with_each_bridge_type_until_one_answers(self):
        data = read("/dev/sdb", "usb", self.smartctl({"sntasmedia": nvme(device="/dev/sdb", kind="sntasmedia")}))
        self.assertEqual(data["device"]["type"], "sntasmedia")
        self.assertEqual(self.asked, ["", "sat", "sntasmedia"])

    def test_an_internal_disk_is_asked_once(self):
        self.assertIsNone(read("/dev/sda", "sata", self.smartctl({})))
        self.assertEqual(self.asked, [""])

    def test_a_disk_that_never_answers_is_skipped(self):
        self.assertIsNone(read("/dev/sdc", "usb", self.smartctl({})))


class PlanTests(unittest.TestCase):
    def test_the_first_run_notes_old_bad_sectors_without_an_alert(self):
        alerts, state = plan(found(sata(reallocated=12)), {})
        self.assertEqual(alerts, [])
        self.assertEqual(state["S33M"]["counters"]["reallocated sectors"], 12)

    def test_more_bad_sectors_than_last_run_alert_once_with_both_numbers(self):
        _, state = plan(found(sata(reallocated=12)), {})
        alerts, state = plan(found(sata(reallocated=14)), state)
        self.assertEqual([(a["title"], a["priority"]) for a in alerts], [("Disk losing sectors: Samsung SSD 750 EVO 120GB", 4)])
        self.assertIn("reallocated sectors 12 → 14", alerts[0]["message"])
        self.assertIn("/srv/galego-ssd", alerts[0]["message"])
        self.assertEqual(plan(found(sata(reallocated=14)), state)[0], [])

    def test_a_disk_that_fails_its_health_check_alerts_urgently_even_on_the_first_run(self):
        alerts, state = plan(found(sata(passed=False)), {})
        self.assertEqual([(a["title"], a["priority"]) for a in alerts], [("Disk failing: Samsung SSD 750 EVO 120GB", 5)])
        self.assertEqual(plan(found(sata(passed=False)), state)[0], [], "once, not every hour")
        back, _ = plan(found(sata()), state)
        self.assertEqual([a["title"] for a in back], ["Disk passes its health check again: Samsung SSD 750 EVO 120GB"])
        self.assertEqual(back[0]["sequence_id"], alerts[0]["sequence_id"], "it replaces the alert")

    def test_an_nvme_warning_says_what_is_wrong(self):
        alerts, _ = plan(found(nvme(warning=4 | 1), "/dev/nvme0n1", "CT1000P3SSD8", ["/boot/efi", "/"]), {})
        self.assertIn("its spare space is nearly used up and it is no longer reliable", alerts[0]["message"])
        self.assertIn("It holds /boot/efi, /.", alerts[0]["message"])

    def test_nvme_media_errors_count_and_its_harmless_error_log_does_not(self):
        _, state = plan(found(nvme()), {})
        self.assertEqual(state["2245E"]["counters"], {"media errors": 0})
        alerts, _ = plan(found(nvme(media_errors=3)), state)
        self.assertIn("media errors 0 → 3", alerts[0]["message"])

    def test_a_disk_unplugged_for_a_run_keeps_its_numbers(self):
        _, state = plan(found(sata(reallocated=12)), {})
        _, state = plan(found(nvme()), state)
        self.assertEqual(len(plan(found(sata(reallocated=13)), state)[0]), 1)


if __name__ == "__main__":
    unittest.main()
