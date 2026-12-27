#!/usr/bin/env python3
"""Free the disk space Docker no longer needs: images no container uses, and build cache.

    scripts/docker-prune.py [--dry-run]

Every update leaves the image it replaced behind, and every build its cache; nothing else removes
them. Once a week the timer that scripts/bootstrap-host.sh installs runs this as the repo's owner.
It removes images that no container uses (running or stopped) and that were made over a week ago,
and build cache not used for a week. Volumes, containers and networks are never touched.

A rollback in scripts/deploy.py starts the previous version's containers again, from the images
this would call unused. So it holds deploy.py's lock while it works, and does nothing while an
update is under way or was cut off (state.json's "updating"): no rollback can run next to it.
After a healthy update nothing rolls back by itself; going back by hand pulls the old image again
by its pinned digest, or from the copies below when it is gone from the internet.

With IMAGE_COPIES=yes in .env it first brings the backup disk's copy of the images up to date
(scripts/image-copies.py). When that fails the rest still runs, and the run ends as failed.
"""
import argparse
import fcntl
import json
import runpy
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGE = "168h"
PRUNES = (["docker", "image", "prune", "--all", "--force", "--filter", f"until={AGE}"],
          ["docker", "builder", "prune", "--force", "--filter", f"until={AGE}"])


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="say whether it would run, remove nothing")
    args = ap.parse_args()
    folder = runpy.run_path(str(ROOT / "scripts/deploy.py"))["state_folder"]()
    lock = open(folder / "lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("An update is running: nothing removed.")
        return 0
    state = folder / "state.json"
    if state.exists() and json.loads(state.read_text()).get("updating"):
        print("An update was cut off and may still roll back: nothing removed.")
        return 0
    env = runpy.run_path(str(ROOT / "scripts/ntfy.py"))["load_env"]()
    copies = env.get("IMAGE_COPIES", "").lower() in ("yes", "on", "true", "1")
    if args.dry_run:
        print("Would run:", *(["scripts/image-copies.py"] if copies else []), *(" ".join(cmd) for cmd in PRUNES), sep="\n  ")
        return 0
    failed = subprocess.run([str(ROOT / "scripts/image-copies.py")]).returncode if copies else 0
    for cmd in PRUNES:
        done = subprocess.run(cmd, capture_output=True, text=True)
        said = (done.stdout + done.stderr).strip().splitlines()
        print(f"{' '.join(cmd[1:3])}: {said[-1] if said else 'nothing said'}")
        failed |= done.returncode
    return failed


if __name__ == "__main__":
    sys.exit(main())
