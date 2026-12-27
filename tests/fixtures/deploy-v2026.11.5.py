#!/usr/bin/env python3
"""Update the server: pull the next version, apply what changed, check it's healthy, roll back if not.

    scripts/deploy.py [--dry-run] [--now] [--json]

What "the next version" is depends on UPDATE_CHANNEL in .env:

- `releases`, or anything but `main` (unset included): the `stable` branch, which moves to
  each release (tag vYEAR.MONTH.N) of a commit CI passed: .github/workflows/release.yml moves it in
  the repository where development happens, scripts/public-export.py in the public one. A release
  is installed only when its tag is signed by a key in config/release-signers of the version that is
  installed now (release_signed); one that isn't is refused with one alert, and nothing runs;
- `main`, only when .env says so: the `deployable` branch, which CI moves to each commit on main
  whose checks all passed (.github/workflows/ci.yml). Nothing signs those commits, so a server on
  this channel trusts whoever can push to the repo it follows.

Every five minutes the timer that scripts/bootstrap-host.sh installs runs this as the repo's owner,
and it does nothing unless AUTO_UPDATE=yes in .env; `./homeserver update` runs it with --now. When the version is ahead
of the checkout, it fast-forwards to it, lets `./homeserver init` add the folders and secrets the new
version needs, and, from the files that changed:

- compose files: `docker compose up -d --remove-orphans` (Compose recreates only the services whose
  config changed, and pulls a newly pinned image);
- a service's build context (services/arr-agent…): `docker compose build` it, then up;
- a file or folder a container mounts from the repo (arr-recovery's code, homepage's config…):
  restart that service, unless it was just recreated;
- an init script, Kuma's checks (make monitoring-init), a scripts/*-timers.sh or
  scripts/bootstrap-host.sh: nothing runs by itself (some aren't safe to re-run, a first run is
  a person's job, and timers need root); the phone's To do group is told what to run.

Then it waits for the containers it touched: running, healthy where they have a health check. One
that isn't after five minutes: back to the previous commit, the same steps again, and an urgent
alert; that commit isn't tried again, the next one is. All fine: a quiet message with the commits.
Nothing to do, or the checkout has local changes or isn't on main: nothing happens (the last with
one alert). State in $STATE_DIRECTORY.
"""
import argparse
import calendar
import fcntl
import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ntfy = runpy.run_path(str(ROOT / "scripts/ntfy.py"))
BRANCH = "deployable"
STABLE = "stable"
SIGNERS = "config/release-signers"  # the keys that may sign a release (ssh-keygen's allowed-signers format)
DEBRID_MOUNT = "/srv/debrid"  # Decypharr's FUSE mount; it dies with the container
WAIT = 300  # for the touched containers to be up and healthy
SETTLE = 30  # a container without a health check must stay up this long


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout.strip()


def compose(*args):
    return subprocess.run(["docker", "compose", *args], cwd=ROOT, capture_output=True, text=True, check=True)


def is_ancestor(old, new):
    return subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", old, new]).returncode == 0


def sources(config):
    """{service: {"mounts": [repo-relative paths], "build": repo-relative path or None}} from
    `docker compose config --format json`."""
    found = {}
    for name, service in config["services"].items():
        mounts = []
        for volume in service.get("volumes") or []:
            source = volume.get("source", "") if volume.get("type") == "bind" else ""
            if source.startswith(str(ROOT) + "/"):
                mounts.append(os.path.relpath(source, ROOT))
        context = (service.get("build") or {}).get("context")
        build = os.path.relpath(context, ROOT) if context and context.startswith(str(ROOT)) else None
        found[name] = {"mounts": mounts, "build": build}
    return found


def under(path, prefix):
    return path == prefix or path.startswith(prefix.rstrip("/") + "/")


def plan(changed, services, make_targets):
    """What to do for these changed paths: {"compose": bool, "build": [services],
    "restart": [services], "manual": [what a person should run]}."""
    steps = {"compose": False, "build": [], "restart": [], "manual": []}
    for path in changed:
        if path in ("compose.yaml", "compose.override.yaml") or (path.startswith("stacks/") and path.endswith("compose.yaml")):
            steps["compose"] = True
        name = Path(path).name
        if path == "scripts/bootstrap-host.sh":
            steps["manual"].append("sudo scripts/bootstrap-host.sh")
        elif path.startswith("scripts/") and name.endswith("-timers.sh"):
            steps["manual"].append(f"sudo scripts/{name}")
        elif path in ("scripts/monitoring-kuma.cjs", "config/monitoring/monitors.json", "local/monitors.json"):
            steps["manual"].append("make monitoring-init")  # Kuma's checks change only when it runs
        elif path.startswith("scripts/") and name.endswith("-init.py"):
            target = name.removesuffix(".py")
            steps["manual"].append(f"make {target}" if target in make_targets else f"scripts/{name}")
        for service, source in services.items():
            if source["build"] and under(path, source["build"]) and service not in steps["build"]:
                steps["build"].append(service)
            elif any(under(path, m) for m in source["mounts"]) and service not in steps["restart"]:
                steps["restart"].append(service)
    steps["restart"] = [s for s in steps["restart"] if s not in steps["build"]]
    steps["manual"] = sorted(set(steps["manual"]))
    return steps


def make_targets():
    return {line.split(":", 1)[0] for line in (ROOT / "Makefile").read_text().splitlines()
            if line and not line[0].isspace() and ":" in line and not line.startswith((".", "#"))}


def snapshot():
    """{container: (id, start time)} for the project's containers."""
    ids = compose("ps", "-aq").stdout.split()
    if not ids:
        return {}
    out = subprocess.run(["docker", "inspect", "-f", "{{.Name}} {{.Id}} {{.State.StartedAt}}", *ids],
                         capture_output=True, text=True, check=True).stdout
    return {name.lstrip("/"): (cid, started) for name, cid, started in (line.split() for line in out.splitlines())}


def touched(before, after):
    """Containers that are new, or were recreated or restarted, between two snapshots."""
    return sorted(name for name, state in after.items() if before.get(name) != state)


def verdict(states, now):
    """"ok", "wait" or "bad" for {container: {"status", "health", "started", "restarts"}} at time now,
    where the values come from docker inspect (health is "" without a health check)."""
    result = "ok"
    for state in states.values():
        if state["status"] in ("exited", "dead"):
            return "bad"
        if state["status"] != "running" or state["health"] in ("starting", "unhealthy"):
            result = "wait"  # restarting, or not healthy yet: it may still be within the wait
        elif not state["health"] and now - state["started"] < SETTLE:
            result = "wait"
    return result


def container_states(names):
    out = subprocess.run(["docker", "inspect", "-f", "{{.Name}} {{.RestartCount}} {{json .State}}", *names],
                         capture_output=True, text=True).stdout
    states = {name: {"status": "missing", "health": "", "started": 0, "restarts": 0} for name in names}
    for line in out.splitlines():
        name, restarts, raw = line.split(" ", 2)
        s = json.loads(raw)
        states[name.lstrip("/")] = {
            "status": s["Status"], "health": (s.get("Health") or {}).get("Status", ""), "restarts": int(restarts),
            "started": calendar.timegm(time.strptime(s["StartedAt"][:19], "%Y-%m-%dT%H:%M:%S"))}
    return states


def wait_healthy(names, timeout=WAIT):
    """Empty when every container is fine, else the names of the ones that aren't."""
    deadline = time.time() + timeout
    while True:
        states = container_states(names)
        result = verdict(states, time.time())
        if result == "ok":
            return []
        if result == "bad" or time.time() > deadline:
            return sorted(n for n, s in states.items() if verdict({n: s}, time.time()) != "ok")
        time.sleep(10)


def up(*args):
    """`docker compose up -d`. Recreating Decypharr leaves its dead FUSE mount on the host, and
    nothing that mounts it can start over that: clear it and try once more."""
    try:
        compose("up", "-d", *args)
    except subprocess.CalledProcessError as error:
        if "transport endpoint is not connected" not in (error.stderr or ""):
            raise
        subprocess.run(["fusermount3", "-uz", DEBRID_MOUNT], capture_output=True)
        compose("up", "-d", *args)


def apply(steps):
    """Run the steps; return the containers they touched."""
    before = snapshot()
    if steps["build"]:
        compose("build", *steps["build"])
    if steps["compose"]:
        up("--remove-orphans")
    elif steps["build"]:
        up(*steps["build"])
    recreated = touched(before, snapshot())
    restart = [s for s in steps["restart"] if s not in recreated]
    if restart:
        compose("restart", *restart)
    return touched(before, snapshot())


def fetch_target(channel):
    """The commit this channel would deploy, and its name (the release tag on it, or the branch);
    (None, None) before the first release."""
    branch = STABLE if channel == "releases" else BRANCH
    if channel == "releases" and not git("ls-remote", "--heads", "origin", STABLE):
        return None, None
    # --force: a tag that moved on origin replaces ours instead of failing the fetch for good. A
    # tag's name is trusted for nothing; release_signed decides.
    git("fetch", "--quiet", "--tags", "--force", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
    target = git("rev-parse", f"origin/{branch}")
    tags = git("tag", "--points-at", target, "--list", "v*").split()
    return target, tags[0] if tags else branch


def signed(tag, signers):
    """Whether TAG carries an SSH signature by a key in SIGNERS (the text of an allowed-signers file).
    A GPG or X.509 signature never counts: this machine's keyrings say nothing about releases."""
    with tempfile.NamedTemporaryFile("w", suffix=".signers") as file:
        file.write(signers + "\n")
        file.flush()
        return subprocess.run(["git", "-C", str(ROOT), "-c", f"gpg.ssh.allowedSignersFile={file.name}",
                               "-c", "gpg.program=false", "-c", "gpg.openpgp.program=false",
                               "-c", "gpg.x509.program=false", "verify-tag", f"refs/tags/{tag}"], capture_output=True).returncode == 0


def release_signed(head, target):
    """Whether a release tag on TARGET is signed by a key this server trusts. Trust starts at the
    installed checkout's SIGNERS file, never the fetched one, and moves only through signed releases:
    each signed tag between HEAD and TARGET, oldest first, hands over the SIGNERS file of its own
    commit. That is how a new key arrives: in a release the old key signed."""
    file = ROOT / SIGNERS
    signers = file.read_text() if file.exists() else ""
    commits = {tag: git("rev-parse", f"refs/tags/{tag}^{{commit}}")
               for tag in git("tag", "--list", "v*", "--merged", target, "--no-merged", head).split()}
    for tag in sorted(commits, key=lambda t: int(git("rev-list", "--count", f"{head}..{commits[t]}"))):
        if not signed(tag, signers):
            continue
        if commits[tag] == target:
            return True
        try:
            signers = git("show", f"{commits[tag]}:{SIGNERS}")
        except subprocess.CalledProcessError:
            signers = ""
    return False


def prepare():
    """The folders and generated secrets the new version's modules need, before anything starts."""
    if (ROOT / "homeserver").exists():
        subprocess.run([str(ROOT / "homeserver"), "--json", "init", "--no-setup"], cwd=ROOT,
                       capture_output=True, text=True, check=True)


def commit_link(target):
    """The commit on GitHub, from the checkout's origin (None for another host)."""
    url = git("remote", "get-url", "origin")
    match = re.match(r"(?:git@github\.com:|https://github\.com/)([^/]+/[^/]+?)(?:\.git)?$", url)
    return f"https://github.com/{match.group(1)}/commit/{target}" if match else None


def summary(log):
    """"Jellyfin: 3 GB memory…" for one commit, "3 changes" for more (log: "<hash> <subject>" lines)."""
    if len(log) == 1:
        subject = log[0].split(" ", 1)[-1]
        return subject if len(subject) <= 70 else subject[:69] + "…"
    return f"{len(log)} changes"


def deployed_message(log, names, manual, click=None):
    """What the phone hears after a deploy; None when it changed nothing running (docs, tests)."""
    subjects = "\n".join("- " + line.split(" ", 1)[-1] for line in log[:8]) + \
        (f"\n- and {len(log) - 8} more" if len(log) > 8 else "")
    if manual:
        return ntfy["message"](f"Deployed, one step left for you: {summary(log)}",
                               "**Run on the server:**\n" + "\n".join(f"- `{step}`" for step in manual)
                               + "\n\n**Changes:**\n" + subjects
                               + (f"\nRestarted {ntfy['names'](names)}." if names else ""),
                               4, group="todo", tags=["rocket"], click=click)
    if not names:
        return None
    return ntfy["message"](f"Deployed: {summary(log)}", subjects + f"\nRestarted {ntfy['names'](names)}.", 2,
                           group="log", tags=["rocket"], click=click)


def notify(alert):
    if not alert:
        return
    try:
        ntfy["send"](alert)
    except (OSError, subprocess.CalledProcessError, IndexError) as error:
        print(f"ntfy: {alert['title']!r} not sent ({error})")


def state_folder():
    """systemd's StateDirectory for the timer; for a person running ./homeserver update, the same
    folder when they can write it, else their own."""
    if os.environ.get("STATE_DIRECTORY"):
        return Path(os.environ["STATE_DIRECTORY"])
    shared = Path("/var/lib/homeserver-deploy")
    if os.access(shared, os.W_OK):
        return shared
    own = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "homeserver-deploy"
    own.mkdir(parents=True, exist_ok=True)
    return own


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="show what it would do, change nothing")
    ap.add_argument("--now", action="store_true", help="also when AUTO_UPDATE isn't yes (a person asked for it)")
    ap.add_argument("--json", action="store_true", help="print the outcome as one JSON object")
    args = ap.parse_args()
    result = run(args)
    if args.json:
        print(json.dumps(result))
    elif result.get("message"):
        print(f"deploy: {result['message']}")
    # Always 0, as before: the timer's unit never shows as failed for an offline hour. The status says.
    return 0


def run(args):
    """One update. Returns {"status", "message"?, "version"?, "commits"?, "manual"?}; status is off,
    offline, up to date, unverified, waiting, available (a dry run), updated or rolled back."""
    env = ntfy["load_env"]()
    if env.get("AUTO_UPDATE", "").lower() not in ("yes", "on", "true", "1") and not (args.now or args.dry_run):
        return {"status": "off", "message": "automatic updates are off (AUTO_UPDATE isn't yes in .env)"}
    channel = "main" if env.get("UPDATE_CHANNEL") == "main" else "releases"
    folder = state_folder()
    lock = open(folder / "lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX)  # one deploy at a time
    path = folder / "state.json"
    state = json.loads(path.read_text()) if path.exists() else {}

    try:
        target, name = fetch_target(channel)
    except subprocess.CalledProcessError as error:
        # Offline, or CI hasn't made the branch yet.
        return {"status": "offline", "message": f"can't fetch the {channel} channel ({error.stderr.strip()})"}
    head = git("rev-parse", "HEAD")
    if target is None:
        return {"status": "up to date", "message": "no release yet"}
    if head == target or not is_ancestor(head, target):
        if state.pop("unverified", None) and not args.dry_run:
            path.write_text(json.dumps(state))
        return {"status": "up to date", "version": name}  # or the checkout is ahead (deployed by hand)
    if channel == "releases" and not release_signed(head, target):
        if state.get("unverified") != target and not args.dry_run:
            notify(ntfy["message"](f"Update refused: {name} isn't signed",
                                   f"The releases channel offers {target[:7]}, but no release tag on it is signed "
                                   f"by a key this server trusts ({SIGNERS} of the installed version). Nothing was "
                                   "installed and the server runs as before. Someone may have pushed there without "
                                   "the maintainer's key: wait for the next release, and check the project's page.",
                                   4, tags=["rotating_light"]))
            path.write_text(json.dumps({**state, "unverified": target}))
        return {"status": "unverified", "version": name, "message":
                f"{name} ({target[:7]}) isn't signed by a key in {SIGNERS} of the installed version, so it isn't installed"}
    state.pop("unverified", None)
    if target == state.get("bad"):
        return {"status": "up to date", "message": f"{name} failed its health check before; waiting for the next one"}
    problem = ("isn't on main" if git("rev-parse", "--abbrev-ref", "HEAD") != "main"
               else "has local changes" if git("status", "--porcelain", "--untracked-files=no") else None)
    changed = git("diff", "--name-only", head, target).splitlines()
    log = git("log", "--format=%h %s", f"{head}..{target}").splitlines()
    if problem:
        if state.get("blocked") != target and not args.dry_run:
            notify(ntfy["message"](f"Deploy waiting: {summary(log)}", f"It passed CI, but the server's checkout "
                                   f"{problem}, so it isn't deployed. Clean it up (git status in its folder) or "
                                   "deploy by hand.", 4, group="todo", tags=["warning"]))
            path.write_text(json.dumps({**state, "blocked": target}))
        return {"status": "waiting", "message": f"the checkout {problem}"}

    if not args.dry_run:
        git("merge", "--ff-only", "--quiet", target)
    if args.dry_run:  # it reads the services from the checkout as it is, not as they'd be
        return {"status": "available", "version": name, "from": head[:7], "to": target[:7], "commits": log, "changed": changed,
                **plan(changed, sources(json.loads(compose("config", "--format", "json").stdout)), make_targets())}
    try:
        prepare()  # first: it also drops a module folder deleted by hand from what Compose reads
        steps = plan(changed, sources(json.loads(compose("config", "--format", "json").stdout)), make_targets())
        names = apply(steps)
        failing = wait_healthy(names) if names else []
    except subprocess.CalledProcessError as error:
        failing = [f"{' '.join(error.cmd[:4])}: {(error.stderr or '').strip()[-300:]}"]
    if failing:
        git("reset", "--hard", "--quiet", head)
        try:
            apply(plan(changed, sources(json.loads(compose("config", "--format", "json").stdout)),
                       make_targets()))
        except subprocess.CalledProcessError as error:
            failing.append(f"and the rollback failed too: {(error.stderr or '').strip()[-200:]}")
        path.write_text(json.dumps({"bad": target}))
        notify(ntfy["message"](f"Deploy rolled back: {summary(log)}",
                               f"The server is back on the version before it ({head[:7]}) and works as before. "
                               "Not healthy after it: " + ", ".join(failing)[:600] + ".\nThis version won't be tried "
                               "again; the next one will.", 4, tags=["rotating_light"], click=commit_link(target)))
        return {"status": "rolled back", "version": name, "commits": log, "message": "not healthy after it: "
                + ", ".join(failing)[:600]}
    path.write_text(json.dumps({"deployed": target}))
    notify(deployed_message(log, names, steps["manual"], commit_link(target)))
    return {"status": "updated", "version": name, "commits": log, "manual": steps["manual"]}


if __name__ == "__main__":
    sys.exit(main())
