#!/usr/bin/env python3
"""Update the server: pull the next version, apply what changed, check it's healthy, roll back if not.

    scripts/deploy.py [--dry-run] [--now] [--json]

What "the next version" is depends on UPDATE_CHANNEL in .env:

- `releases`, or anything but `beta` and `main` (unset included): the `stable` branch, which moves
  to each final release (tag v1.0.0, v1.0.1, v1.1.0) of a commit CI passed, and never to a beta or
  a release candidate: .github/workflows/release.yml moves it, and scripts/version.py says which
  releases reach it. A release is installed only when its tag names a final version and is signed by
  a key in config/release-signers of the version that is installed now (release_signed); anything
  else on that branch is refused with one alert, and nothing runs;
- `beta`, only when .env says so: the `beta` branch, which moves to every release, the betas and
  release candidates included, with the same signature check. Where the origin has
  no `beta` branch yet, it follows `stable`;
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
- a file or folder a container mounts from the repo (arr-recovery's code, homepage's config,
  Home Assistant's packages in local/homeassistant/): restart that service, unless it was just recreated;
- before any of that, a service in CHECKS that would be recreated or restarted checks its new
  config (Home Assistant's check_config); one that fails it is rolled back like an unhealthy one,
  with nothing restarted;
- an init script, Kuma's checks (make monitoring-init), a scripts/*-timers.sh or
  scripts/bootstrap-host.sh: nothing runs by itself (some aren't safe to re-run, a first run is
  a person's job, and timers need root); the phone's To do group is told what to run.

Where local/, the person's own folder, is a git repository of its own (their private one, inside the
clone of the public one), it is updated the same way after the server's: fast-forwarded to the branch
its checkout tracks, the same steps for what changed in it, and back to its commit before when a
container isn't healthy. Nothing signs it: it trusts whoever can push to that repository (own).

Then it waits for the containers it touched: running, healthy where they have a health check. One
that isn't after five minutes: back to the previous commit, the same steps again with the containers
the new version made removed first (remove_stale), the same wait for those that were well before the update,
and an alert; that commit isn't tried again, the next one is. When going back doesn't work either, that is a
status of its own (rollback failed) with an urgent alert, as apps may be down. While Docker itself doesn't answer, or a registry
rate-limits a pull, nothing is unhealthy: the update waits and the next run tries it again. A run that is cut off (the unit's
timeout, a reboot) is finished by the next one. All fine: a quiet message with the commits.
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
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ntfy = runpy.run_path(str(ROOT / "scripts/ntfy.py"))
kuma_push = runpy.run_path(str(ROOT / "scripts/kuma_push.py"))["push"]
version = runpy.run_path(str(ROOT / "scripts/version.py"))
BRANCH = "deployable"
STABLE = "stable"
BRANCHES = {"main": BRANCH, "beta": "beta", "releases": STABLE}  # what each UPDATE_CHANNEL follows
OWN = ROOT / "local"  # the person's own folder: a git repository of its own where they keep it in one
SIGNERS = version["SIGNERS"]  # the keys that may sign a release
WAIT = 300  # for the touched containers to be up and healthy
SETTLE = 30  # a container without a health check must stay up this long
TRIES = 3  # how often one version is started when a run ends without an answer from its containers
# A service's own config check, run before anything restarts. check_config exits 0 on most errors (a package
# that fails, an automation it disables), so what it says decides too.
CHECKS = {"homeassistant": ["python3", "-m", "homeassistant", "--script", "check_config", "--config", "/config"]}
CHECK_FAILED = re.compile(r"Failed config|Successful config \(partial\)|^ERROR:", re.M)
# A registry that refuses a pull for now (Docker Hub's 429, as each image store words it), not for good.
RATE_LIMITED = re.compile(r"toomanyrequests|retry-after|rate limit", re.I)


def git(*args, repo=ROOT):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def compose(*args):
    return subprocess.run(["docker", "compose", *args], cwd=ROOT, capture_output=True, text=True, check=True)


def is_ancestor(old, new, repo=ROOT):
    return subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", old, new]).returncode == 0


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
        if path in ("compose.yaml", "compose.override.yaml", "local/compose.override.yaml") or (path.startswith("stacks/") and path.endswith("compose.yaml")):
            steps["compose"] = True
        name = Path(path).name
        if path in ("scripts/bootstrap-host.sh", "local/host.sh"):  # the first sources the second
            steps["manual"].append("sudo scripts/bootstrap-host.sh")
        elif path.startswith(("scripts/", "local/scripts/")) and name.endswith("-timers.sh"):
            steps["manual"].append(f"sudo {path}")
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


def well_now():
    """The project's containers that are fine at this moment, or None when Docker can't say."""
    try:
        states = container_states(list(snapshot()))
    except subprocess.CalledProcessError:
        return None
    return {name for name, state in states.items() if verdict({name: state}, time.time()) == "ok"}


def up(*args):
    """`docker compose up -d`. Recreating Decypharr leaves its dead FUSE mount on the host (DEBRID_MOUNT
    in .env), and nothing that mounts it can start over that: clear it and try once more."""
    try:
        compose("up", "-d", *args)
    except subprocess.CalledProcessError as error:
        if "transport endpoint is not connected" not in (error.stderr or ""):
            raise
        subprocess.run(["fusermount3", "-uz", ntfy["load_env"]().get("DEBRID_MOUNT") or "/srv/debrid"], capture_output=True)
        compose("up", "-d", *args)


def check_configs(steps, services):
    """Each enabled service of CHECKS that the steps would recreate or restart checks its new config, in a
    container of its own made from the new version (its image, mounts and environment), not the running
    one: that one may not mount the files yet, and has no memory to spare. Raises CalledProcessError
    with what the check said, so nothing is applied."""
    for service, cmd in CHECKS.items():
        if service not in services or not (steps["compose"] or service in steps["restart"] + steps["build"]):
            continue
        r = subprocess.run(["docker", "compose", "run", "--rm", "--no-deps", "-T", "--label", "tsdproxy.enable=false",
                            "--entrypoint", cmd[0], service, *cmd[1:]], cwd=ROOT, capture_output=True, text=True)
        text = re.sub(r"\x1b\[[0-9;]*m", "", r.stdout + r.stderr).strip()
        if r.returncode or CHECK_FAILED.search(text):
            raise subprocess.CalledProcessError(r.returncode or 1, [f"{service}'s config check"], text, "")


def remove_stale(services):
    """Remove the containers of these services (None: of every one) that another version made: `up` would
    recreate them, and Compose gives a recreated container the mount its predecessor had at each volume its
    image declares. A bind there from a version that didn't start would come back with it, and the version
    before wouldn't start either. One of another version has a config hash that isn't its service's now."""
    ids = compose("ps", "-aq").stdout.split()
    if not ids:
        return
    hashes = dict(line.split() for line in compose("config", "--hash", "*").stdout.splitlines())
    out = subprocess.run(["docker", "inspect", "-f", '{{.Id}} {{index .Config.Labels "com.docker.compose.service"}} '
                          '{{index .Config.Labels "com.docker.compose.config-hash"}}', *ids],
                         capture_output=True, text=True, check=True).stdout
    stale = [cid for cid, service, made in (line.split() for line in out.splitlines())
             if hashes.get(service) != made and (services is None or service in services)]
    if stale:
        subprocess.run(["docker", "rm", "-f", *stale], capture_output=True, text=True, check=True)


def apply(steps, rollback=False):
    """Run the steps; return the containers they touched. For a rollback, the containers that `up` would
    recreate are made new instead (remove_stale)."""
    before = snapshot()
    if steps["build"]:
        compose("build", *steps["build"])
    if rollback and (steps["compose"] or steps["build"]):
        remove_stale(None if steps["compose"] else steps["build"])
    if steps["compose"]:
        up("--remove-orphans")
    elif steps["build"]:
        up(*steps["build"])
    recreated = touched(before, snapshot())
    restart = [s for s in steps["restart"] if s not in recreated]
    if restart:
        compose("restart", *restart)
    return touched(before, snapshot())


def docker_answers():
    """Whether the Docker daemon answers. While it doesn't (it is restarting, or stopped), nothing
    can be started, checked or rolled back, so a failure then says nothing about the new version."""
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def fetch_target(channel):
    """The commit this channel would deploy, and its name (the release tag on it, or what git describes
    it as: v1.0.1-3-g1a2b3c4); (None, None) before the first release."""
    branch = BRANCHES[channel]
    if channel != "main":
        there = {line.split("refs/heads/", 1)[1] for line in
                 git("ls-remote", "--heads", "origin", "refs/heads/" + STABLE, "refs/heads/" + branch).splitlines()}
        if STABLE not in there:
            return None, None
        if branch not in there:  # no release since the beta channel began
            branch = STABLE
    # --force: a tag that moved on origin replaces ours instead of failing the fetch for good. A
    # tag's name is trusted for nothing; release_signed decides.
    git("fetch", "--quiet", "--tags", "--force", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
    target = git("rev-parse", f"refs/remotes/origin/{branch}")  # in full: a tag named origin/stable would win over the short name
    tags = git("tag", "--points-at", target, "--list", "v*").split()
    return target, version["newest"](tags) or git("describe", "--tags", "--always", target)


def release_signed(head, target, branch):
    """Whether TARGET is a release for BRANCH (a final version, for `stable`) that a key this server trusts
    signed, whatever the branch and the tags on origin say. Trust starts at the installed checkout's
    SIGNERS file, never the fetched one (scripts/version.py keys_at)."""
    file = ROOT / SIGNERS
    signers = version["keys_at"](head, target, file.read_text() if file.exists() else "")
    return any(branch in version["channels"](tag) and version["signed"](tag, signers)
               for tag in git("tag", "--points-at", target, "--list", "v*").split())


def prepare():
    """The folders and generated secrets the new version's modules need, before anything starts."""
    if (ROOT / "homeserver").exists():
        subprocess.run([str(ROOT / "homeserver"), "--json", "init", "--no-setup"], cwd=ROOT,
                       capture_output=True, text=True, check=True)


def said(error):
    """Why a command failed, in its own words: what it wrote to stderr, or the error ./homeserver
    --json prints on stdout as {"ok": false, "error": ...}."""
    text = (error.stderr or "").strip()
    if text:
        return text
    try:
        return json.loads(error.stdout)["error"]
    except (TypeError, ValueError, KeyError):
        return (error.stdout or "").strip()


def commit_link(target, repo=ROOT):
    """The commit on GitHub, from the checkout's origin (None for another host)."""
    url = git("remote", "get-url", "origin", repo=repo)
    match = re.match(r"(?:git@github\.com:|https://github\.com/)([^/]+/[^/]+?)(?:\.git)?$", url)
    return f"https://github.com/{match.group(1)}/commit/{target}" if match else None


def summary(log):
    """"Jellyfin: 3 GB memory…" for one commit, "3 changes" for more (log: "<hash> <subject>" lines)."""
    if len(log) == 1:
        subject = log[0].split(" ", 1)[-1]
        return subject if len(subject) <= 70 else subject[:69] + "…"
    return f"{len(log)} changes"


def deployed_message(log, names, manual, click=None, notes=None):
    """What the phone hears after a deploy; None when it changed nothing running (docs, tests). It
    lists NOTES, what the commits change (changes), or without them the commits' subjects."""
    lines = notes or [line.split(" ", 1)[-1] for line in log]
    subjects = "\n".join("- " + line for line in lines[:8]) + (f"\n- and {len(lines) - 8} more" if len(lines) > 8 else "")
    if manual:
        return ntfy["message"](f"Deployed, one step left for you: {summary(log)}",
                               "**Run on the server:**\n" + "\n".join(f"- `{step}`" for step in manual)
                               + "\n\n**Changes:**\n" + subjects
                               + (f"\nRestarted {ntfy['names'](names)}." if names else ""),
                               3, group="todo", tags=["rocket"], click=click)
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


def kuma_light(result):
    """What Kuma's "Deploy" monitor shows for a run: (up, message). Every run says something, as the
    monitor goes down when a run misses its window. Behind is up, as the server works; only a failed
    version is down."""
    status = result.get("status")
    if status in ("rolled back", "rollback failed") or result.get("bad"):
        return False, "failed: " + (result.get("message") or status)
    if status == "waiting" and result.get("commits"):
        return True, f"behind {len(result['commits'])}"
    if status in ("updated", "up to date"):
        return True, "deployed"
    return True, {"off": "updates off", "offline": "offline", "unverified": "update refused: no signed release"}.get(status, "waiting")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="show what it would do, change nothing")
    ap.add_argument("--now", action="store_true", help="also when AUTO_UPDATE isn't yes (a person asked for it)")
    ap.add_argument("--json", action="store_true", help="print the outcome as one JSON object")
    args = ap.parse_args()
    result = run(args)
    if not args.dry_run:
        kuma_push("Deploy", *kuma_light(result), ntfy["load_env"]())
    if args.json:
        print(json.dumps(result))
    elif result.get("message"):
        print(f"deploy: {result['message']}")
    # Always 0, as before: the timer's unit never shows as failed for an offline hour. The status says.
    return 0


def run(args):
    """One update, of the server's checkout and then of the person's own folder. Returns the outcome
    of the first (update) with the second's in it (both)."""
    env = ntfy["load_env"]()
    if env.get("AUTO_UPDATE", "").lower() not in ("yes", "on", "true", "1") and not (args.now or args.dry_run):
        return {"status": "off", "message": "automatic updates are off (AUTO_UPDATE isn't yes in .env)"}
    folder = state_folder()
    lock = open(folder / "lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX)  # one deploy at a time
    result = update(args, env, folder)
    # Only beside a server's checkout that is where it should be: one that waits, or just went back, has its say first.
    return both(result, own(args, folder)) if result["status"] in ("up to date", "available", "updated") else result


def own(args, folder):
    """The same update for the person's own folder, where it is a git repository: None where it isn't,
    else an outcome as update gives. Its state is own.json, beside the server's."""
    if not (OWN / ".git").exists():
        return None
    path = folder / "own.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    head = git("rev-parse", "HEAD", repo=OWN)
    started = state.get("updating") or {}
    if started.get("to") == head != started.get("from"):  # cut off after the checkout moved, as in update
        return install(args, path, state, started["from"], head, f"local/ {head[:7]}", OWN)
    try:
        git("fetch", "--quiet", "origin", repo=OWN)
        target = git("rev-parse", "@{upstream}", repo=OWN)
    except subprocess.CalledProcessError as error:
        return {"status": "offline", "message": f"can't fetch local/, your own folder ({error.stderr.strip()})"}
    if head == target or not is_ancestor(head, target, OWN):
        return {"status": "up to date"}
    name = f"local/ {target[:7]}"
    if target == state.get("bad"):
        return {"status": "up to date", "bad": True,
                "message": f"{name} failed its health check before; waiting for the next one"}
    if git("status", "--porcelain", "--untracked-files=no", repo=OWN):
        log = git("log", "--format=%h %s", f"{head}..{target}", repo=OWN).splitlines()
        if state.get("blocked") != target and not args.dry_run:
            notify(ntfy["message"](f"Deploy waiting: {summary(log)}", "local/ on the server has changes that "
                                   "aren't committed, so its new version isn't deployed. Clean it up (git status "
                                   "in local/) or deploy by hand.", 4, group="todo", tags=["warning"]))
            path.write_text(json.dumps({**state, "blocked": target}))
        return {"status": "waiting", "commits": log, "message": "local/ has changes that aren't committed"}
    return install(args, path, state, head, target, name, OWN)


def both(result, mine):
    """One outcome for the server's update (RESULT: up to date, available or updated) and the own
    folder's (MINE, or None). With nothing new for the server, the own folder's outcome is the answer.
    With both, the lists add up, and an own folder that didn't make it says so and counts as failed."""
    if mine is None or (mine["status"] == "up to date" and not mine.get("bad")):
        return result
    if result["status"] == "up to date":
        return mine
    if mine["status"] == result["status"]:
        return {**result, **{key: result.get(key, []) + mine.get(key, []) for key in ("commits", "notes", "manual", "changed")
                             if key in result or key in mine}}
    return {**result, "message": mine.get("message") or f"local/ is {mine['status']}",
            **({"status": mine["status"]} if mine["status"] == "rollback failed" else {}),
            **({"bad": True} if mine["status"] == "rolled back" or mine.get("bad") else {})}


def update(args, env, folder):
    """The server's checkout. Returns {"status", "message"?, "version"?, "commits"?, "notes"?, "manual"?}; status is off,
    offline, up to date, unverified, waiting, available (a dry run), updated, rolled back or rollback
    failed. While one is under way, state.json holds {"updating": {"from", "to", "tries"}}, which is how the next run
    finishes one that was cut off."""
    channel = env.get("UPDATE_CHANNEL") if env.get("UPDATE_CHANNEL") in ("main", "beta") else "releases"
    path = folder / "state.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    head = git("rev-parse", "HEAD")
    started = state.get("updating") or {}
    if started.get("to") == head != started.get("from"):
        # The run that started this update was cut off after the checkout moved (the unit's timeout,
        # a reboot, Ctrl-C): the files are the new version's, the containers maybe not. Finish it.
        tags = git("tag", "--points-at", head, "--list", "v*").split()
        return install(args, path, state, started["from"], head, version["newest"](tags) or head[:7])

    try:
        target, name = fetch_target(channel)
    except subprocess.CalledProcessError as error:
        # Offline, or CI hasn't made the branch yet.
        return {"status": "offline", "message": f"can't fetch the {channel} channel ({error.stderr.strip()})"}
    if target is None:
        return {"status": "up to date", "message": "no release yet"}
    if head == target or not is_ancestor(head, target):
        if state.pop("unverified", None) and not args.dry_run:
            path.write_text(json.dumps(state))
        # Ahead of the channel (deployed by hand): the version is the checkout's, not the channel's.
        return {"status": "up to date", "version": name if head == target else git("describe", "--tags", "--always", head)}
    if channel != "main" and not release_signed(head, target, BRANCHES[channel]):
        kind = "final version" if channel == "releases" else "version"
        if state.get("unverified") != target and not args.dry_run:
            notify(ntfy["message"](f"Update refused: {name} isn't a signed {kind}",
                                   f"The {channel} channel offers {target[:7]}, but no tag on it is a {kind} signed "
                                   f"by a key this server trusts ({SIGNERS} of the installed version). Nothing was "
                                   "installed and the server runs as before. Someone may have pushed there without "
                                   "the maintainer's key: wait for the next release, and check the project's page.",
                                   4, tags=["rotating_light"]))
            path.write_text(json.dumps({**state, "unverified": target}))
        return {"status": "unverified", "version": name, "message":
                f"{name} ({target[:7]}) isn't a {kind} signed by a key in {SIGNERS} of the installed version, so it isn't installed"}
    state.pop("unverified", None)
    if target == state.get("bad"):
        return {"status": "up to date", "bad": True,
                "message": f"{name} failed its health check before; waiting for the next one"}
    problem = ("isn't on main" if git("rev-parse", "--abbrev-ref", "HEAD") != "main"
               else "has local changes" if git("status", "--porcelain", "--untracked-files=no") else None)
    log = git("log", "--format=%h %s", f"{head}..{target}").splitlines()
    if problem:
        if state.get("blocked") != target and not args.dry_run:
            notify(ntfy["message"](f"Deploy waiting: {summary(log)}", f"It passed CI, but the server's checkout "
                                   f"{problem}, so it isn't deployed. Clean it up (git status in its folder) or "
                                   "deploy by hand.", 4, group="todo", tags=["warning"]))
            path.write_text(json.dumps({**state, "blocked": target}))
        return {"status": "waiting", "commits": log, "message": f"the checkout {problem}"}
    return install(args, path, state, head, target, name)


def changes(head, target, repo=ROOT):
    """The commits from HEAD to TARGET as "<hash> <subject>" lines, and their subjects alone."""
    log = git("log", "--format=%h %s", f"{head}..{target}", repo=repo).splitlines()
    return log, [line.partition(" ")[2] for line in log]  # a commit can have no subject


def install(args, path, state, head, target, name, repo=ROOT):
    """Take the server from HEAD to TARGET: move the checkout (unless a run that was cut off already
    did), apply what changed, check the containers, and go back to HEAD if they aren't healthy.
    REPO is the checkout that moves: the server's, or the person's own folder inside it (own)."""
    inside = "" if repo == ROOT else f"{repo.relative_to(ROOT)}/"
    changed = [inside + file for file in git("diff", "--name-only", head, target, repo=repo).splitlines()]
    log, notes = changes(head, target, repo)
    if args.dry_run:  # it reads the services from the checkout as it is, not as they'd be
        return {"status": "available", "version": name, "from": head[:7], "to": target[:7], "commits": log, "notes": notes, "changed": changed,
                **plan(changed, sources(json.loads(compose("config", "--format", "json").stdout)), make_targets())}
    if git("rev-parse", "HEAD", repo=repo) == head and not docker_answers():  # nothing is touched, so it waits for as long as Docker is away
        return {"status": "waiting", "version": name,
                "message": f"Docker isn't answering, so {name} isn't installed yet; the next run tries again"}
    started = state.get("updating") or {}
    tries = started.get("tries", 0) + 1 if (started.get("from"), started.get("to")) == (head, target) else 1
    # What was fine before the update, to tell what a rollback didn't bring back from what was broken anyway.
    # None when an earlier run already started this update: what runs now may be its doing.
    well = well_now() if tries == 1 and git("rev-parse", "HEAD", repo=repo) == head else None
    path.write_text(json.dumps({**state, "updating": {"from": head, "to": target, "tries": tries}}))
    applied = True
    if tries > TRIES:
        failing = [f"the update was started {TRIES} times and never finished"]
    else:
        git("merge", "--ff-only", "--quiet", target, repo=repo)
        applied = False
        try:
            prepare()  # first: it also drops a module folder deleted by hand from what Compose reads
            services = sources(json.loads(compose("config", "--format", "json").stdout))
            steps = plan(changed, services, make_targets())
            check_configs(steps, services)
            applied = True
            names = apply(steps)
            failing = wait_healthy(names) if names else []
        except subprocess.CalledProcessError as error:
            failing = [f"{' '.join(error.cmd[:4])}: {said(error)[-300:]}"]
    if failing:
        git("reset", "--hard", "--quiet", head, repo=repo)
        if RATE_LIMITED.search(failing[0]):
            # Compose pulls every image before it recreates anything, so nothing changed, and nothing said
            # anything about this version. A limit can last hours: such a run isn't one of its TRIES starts.
            path.write_text(json.dumps({**state, "updating": {"from": head, "to": target, "tries": tries - 1}}))
            return {"status": "waiting", "version": name, "commits": log,
                    "message": f"a registry rate-limited a pull during the update to {name}, so the server is back on "
                               f"{head[:7]}; the next run tries again"}
        if tries < TRIES and not docker_answers():
            # Docker went away under the update, so no container said anything about this version.
            # It is started again, TRIES times in all: a version that takes Docker down each time
            # still ends as a bad one.
            return {"status": "waiting", "version": name, "commits": log,
                    "message": f"Docker stopped answering during the update to {name}, so the server is back on "
                               f"{head[:7]}; the next run tries again"}
        down, names = "", []  # what doesn't run on the version before either, and what going back touched
        try:
            if applied:  # a refused config changed nothing that runs
                names = apply(plan(changed, sources(json.loads(compose("config", "--format", "json").stdout)),
                                   make_targets()), rollback=True)
        except subprocess.CalledProcessError as error:
            down = said(error)[-200:] or f"{' '.join(error.cmd[:4])} failed"
        path.write_text(json.dumps({"bad": target}))  # before the wait: a run cut off in it mustn't install this again
        watched = names if well is None else [name for name in names if name in well]
        unwell = ", ".join(wait_healthy(watched)) if watched else ""
        if well is not None:
            down = down or unwell
        why = "not healthy after it: " + ", ".join(failing)[:600]
        if down:
            notify(ntfy["message"]("Apps may be down: an update failed, and so did going back",
                                   f"The update to {name} didn't start well. The server's files are back on the version before it "
                                   f"({head[:7]}), but this isn't well there either: {down[:300]}.\nThe update was {why}.\n"
                                   "Nothing tries again by itself. **On the server:**\n"
                                   "- `./homeserver status` shows what is down\n- `./homeserver up` starts it again",
                                   5, tags=["rotating_light"], click=commit_link(target, repo)))
            return {"status": "rollback failed", "version": name, "commits": log,
                    "message": f"{why}; and the rollback failed too: {down}"}
        notify(ntfy["message"](f"Deploy rolled back: {summary(log)}",
                               f"The server is back on the version before it ({head[:7]})"
                               + (f". Not well there now, and maybe not before the update either: {unwell[:300]}. "
                                  if unwell else " and works as before. ")
                               + "Not healthy after it: " + ", ".join(failing)[:600] + ".\nThis version won't be tried "
                               "again; the next one will.", 4, tags=["rotating_light"], click=commit_link(target, repo)))
        return {"status": "rolled back", "version": name, "commits": log, "message": why}
    path.write_text(json.dumps({"deployed": target}))
    notify(deployed_message(log, names, steps["manual"], commit_link(target, repo), notes))
    return {"status": "updated", "version": name, "commits": log, "notes": notes, "manual": steps["manual"]}


if __name__ == "__main__":
    sys.exit(main())
