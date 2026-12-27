#!/usr/bin/env python3
"""Tell the phone when a disk starts failing, from its S.M.A.R.T. data.

    scripts/disk-health.py [--dry-run]

Every hour this asks each disk (SATA, NVMe and USB, from lsblk) for its health with smartctl:

- The disk says it is failing (its health check, or an NVMe critical warning): one urgent alert,
  and one message when it passes again.
- A count of bad sectors or unreadable data grew since the last run: one alert with the old and the
  new number. The first run only notes the numbers, as an old disk can carry a few for years.

A USB enclosure hides the disk behind its bridge chip, and smartctl only knows some of them by
itself, so a USB disk is asked again with each type in TYPES until one answers. A disk that gives
no answer (a pen drive, a card reader) is skipped.

The timer that scripts/bootstrap-host.sh installs runs this as the repo's owner, with the disk group
and the two capabilities smartctl needs. State in $STATE_DIRECTORY. Free space and a disk that isn't
mounted are the network watch's alerts, in the same script.
"""
import argparse
import json
import os
import runpy
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ntfy = runpy.run_path(str(ROOT / "scripts/ntfy.py"))
message = ntfy["message"]

# smartctl's -d for each transport, tried in this order ("" lets smartctl choose).
TYPES = {"usb": ("", "sat", "sntasmedia", "sntjmicron", "sntrealtek")}
# Counts that only grow on a disk that is losing data: ATA attribute numbers, and NVMe's log field.
ATA_COUNTERS = {5: "reallocated sectors", 187: "uncorrectable errors", 197: "sectors waiting to be reallocated",
                198: "unreadable sectors"}
NVME_COUNTERS = {"media_errors": "media errors"}
NVME_WARNINGS = {1: "its spare space is nearly used up", 2: "it is too hot", 4: "it is no longer reliable",
                 8: "it went read-only", 16: "its backup power failed"}


def disks(tree):
    """[(device, transport, model, mount points)] for the real disks in `lsblk -J`'s answer. A virtual
    machine's disks (virtio) are files on another machine and have no health data of their own."""
    def mounts(node):
        found = [m for m in node.get("mountpoints") or [] if m and m.startswith("/")]
        return ([min(found, key=len)] if found else []) + [m for child in node.get("children") or [] for m in mounts(child)]
    return [(f"/dev/{d['name']}", d["tran"], d.get("model") or d["name"], mounts(d))
            for d in tree.get("blockdevices") or [] if d.get("type") == "disk" and d.get("tran") not in (None, "", "virtio")]


def read(device, transport, run=subprocess.run):
    """smartctl's JSON for a disk, None when it gives no health answer with any type."""
    for kind in TYPES.get(transport, ("",)):
        try:
            out = run(["smartctl", "-j", "-H", "-A", "-i", *(["-d", kind] if kind else []), device],
                      capture_output=True, text=True, timeout=60).stdout
            data = json.loads(out)
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
        if "smart_status" in data:
            return data
    return None


def reading(data):
    """{"serial", "failing": [why], "counters": {name: count}} from smartctl's JSON."""
    log = data.get("nvme_smart_health_information_log") or {}
    failing = [why for bit, why in NVME_WARNINGS.items() if (log.get("critical_warning") or 0) & bit]
    if not data["smart_status"].get("passed", True) and not failing:
        failing.append("its own health check failed")
    counters = {name: a["raw"]["value"] for a in (data.get("ata_smart_attributes") or {}).get("table") or []
                for name in [ATA_COUNTERS.get(a["id"])] if name}
    counters.update({name: log[field] for field, name in NVME_COUNTERS.items() if field in log})
    return {"serial": data.get("serial_number") or data["device"]["name"], "failing": failing, "counters": counters}


def plan(found, state):
    """(alerts, new state) from [(device, model, mount points, reading())] and the last run's state
    ({serial: {"failing": [...], "counters": {...}}}). A disk not read this run keeps its state."""
    alerts, state = [], dict(state)
    for device, model, mounts, now in found:
        was = state.get(now["serial"])
        holds = f"It holds {', '.join(mounts)}. " if mounts else ""
        look = f"sudo smartctl -a {device} shows the details."
        grown = [f"{name} {was['counters'][name]} → {count}" for name, count in now["counters"].items()
                 if was and count > was["counters"].get(name, count)]
        sequence = f"disk-health-{now['serial']}"
        if now["failing"] and not (was and was["failing"]):
            alerts.append(message(
                f"Disk failing: {model}", f"{device} reports that {' and '.join(now['failing'])}. {holds}It can stop "
                f"working at any time: check that its backups are recent and replace it. {look}", 5,
                tags=["rotating_light"], sequence=sequence))
        elif grown and not now["failing"]:
            alerts.append(message(
                f"Disk losing sectors: {model}", f"{device} has new damage: {', '.join(grown)}. {holds}One jump can be "
                f"all there is, but a count that keeps growing means the disk is dying: check that its backups are "
                f"recent and plan to replace it. {look}", 4, tags=["warning"], sequence=sequence))
        elif was and was["failing"] and not now["failing"]:
            alerts.append(message(f"Disk passes its health check again: {model}", f"{device} no longer reports a "
                                  "problem.", 2, tags=["white_check_mark"], sequence=sequence))
        state[now["serial"]] = {"failing": now["failing"], "counters": now["counters"]}
    return alerts, state


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="print each disk's reading and the alerts, send and save nothing")
    args = ap.parse_args()
    if not shutil.which("smartctl"):
        raise SystemExit("smartctl is not installed: sudo scripts/bootstrap-host.sh installs it")
    tree = json.loads(subprocess.run(["lsblk", "-J", "-o", "NAME,TRAN,TYPE,MODEL,MOUNTPOINTS"], capture_output=True,
                                     text=True, check=True).stdout)
    found = []
    if not disks(tree):
        print("no disk here has S.M.A.R.T. data (a virtual machine): nothing to watch")
        return
    for device, transport, model, mounts in disks(tree):
        data = read(device, transport)
        if data is None:
            print(f"{device} ({model}): no S.M.A.R.T. answer, skipped")
            continue
        found.append((device, model, mounts, reading(data)))
        print(f"{device} ({model}, -d {data['device']['type']}): {found[-1][3]}")
    if not found:
        raise SystemExit("no disk answered: this needs the disk group and CAP_SYS_RAWIO and CAP_SYS_ADMIN")
    path = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/homeserver-disk-health")) / "state.json"
    alerts, state = plan(found, json.loads(path.read_text()) if path.exists() else {})
    for alert in alerts:
        print(f"alert: {alert['title']}: {alert['message']}")
        if not args.dry_run:
            ntfy["send"](alert)  # raises before the state is saved, so the next run sends it again
    if not args.dry_run:
        path.write_text(json.dumps(state))


if __name__ == "__main__":
    main()
