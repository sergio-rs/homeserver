"""Containers that ran out of memory or hang, for scripts/mount-watch.py's timer (every two minutes).

- **Over its memory limit** (Docker's `oom` event): the server log hears which container, its
  limit and whether Docker restarted it; a second time within a day is a problem for a person
  (the limits are in the stacks' compose files; one that bites in normal use needs raising). One
  message per container per hour at most.
- **Hung**: Docker doesn't restart a container whose health check fails, only one that exits.
  Unhealthy for ten minutes: restarted once, and the phone is told. Still unhealthy ten minutes
  after that: one alert for a person, no more restarts until it's healthy again. Healthy again
  means healthy for RECOVER: one that flickers between pass and fail keeps its clock (otherwise a hung
  WARP stays hung, as every passing check starts the ten minutes over).
- **Restarted every night** (NIGHTLY): containers that grow without end (WARP, TSDProxy), at NIGHTLY_HOUR, when
  nobody is up. Nothing is sent: it's routine.
- **In another's network** (network_mode: service:warp, the warp-exit extra): restarted right after
  the one whose network it shares, which a restart takes away (it's left with no network otherwise).
"""
import calendar
import json
import time
import runpy
import subprocess
from pathlib import Path

ntfy = runpy.run_path(str(Path(__file__).resolve().parent / "ntfy.py"))
message, label, names, duration = ntfy["message"], ntfy["name"], ntfy["names"], ntfy["duration"]

HUNG = 600  # unhealthy this long, or this long after its restart, before acting
RECOVER = 300  # healthy this long (over two runs) before a sick container counts as well again
OOM_QUIET = 3600
OOM_AGAIN = 86400  # a second time within this is a pattern, not bad luck
# warp-svc keeps memory it took for bursts of TorBox API traffic: 339 MB after 5 days on one
# endpoint, 512 MB (its limit, then hung) 2.5 days after a restart on another. A restart
# takes ten seconds, and debrid-proxy and the Torrentio adapter go direct meanwhile.
# TSDProxy's heap grows by days too; near its GOMEMLIMIT (stacks/core) Go collects nearly all the
# time: 3 days after a restart it spent 157% CPU on 0.3 Mbps of traffic and passed Jellyfin at
# 26 Mbps, too little for a 4K film; restarted, 274 Mbps and 104 MB. Its restart takes six
# seconds without the ts.net addresses.
NIGHTLY = ("tsdproxy", "warp")
NIGHTLY_HOUR = 5
NIGHTLY_AGE = 12 * 3600  # Restarted more recently than this (by hand, or hung): left alone tonight.


def events(since, until, run=subprocess.run):
    """Docker's oom and die events between two times, as (time, container, action, exit code)."""
    out = run(["docker", "events", "--since", str(int(since)), "--until", str(int(until)),
               "--filter", "type=container", "--filter", "event=oom", "--filter", "event=die",
               "--format", "{{json .}}"], capture_output=True, text=True, timeout=60, check=True).stdout
    found = []
    for line in out.splitlines():
        e = json.loads(line)
        attrs = e.get("Actor", {}).get("Attributes", {})
        found.append((e.get("time", 0), attrs.get("name", ""), e.get("Action", ""), attrs.get("exitCode")))
    return found


def unhealthy(run=subprocess.run):
    return run(["docker", "ps", "--filter", "health=unhealthy", "--format", "{{.Names}}"], capture_output=True,
               text=True, timeout=60, check=True).stdout.split()


def limits(names, run=subprocess.run):
    """{container: its memory limit in bytes} (0: none)."""
    if not names:
        return {}
    out = run(["docker", "inspect", "-f", "{{.Name}} {{.HostConfig.Memory}}", *names], capture_output=True,
              text=True, timeout=60).stdout
    return {name.lstrip("/"): int(mem) for name, mem in (line.split() for line in out.splitlines())}


def started(names, run=subprocess.run):
    """{container: when it last started, as a Unix time}."""
    out = run(["docker", "inspect", "-f", "{{.Name}} {{.State.StartedAt}}", *names], capture_output=True,
              text=True, timeout=60).stdout
    return {name.lstrip("/"): calendar.timegm(time.strptime(at[:19], "%Y-%m-%dT%H:%M:%S"))
            for name, at in (line.split() for line in out.splitlines())}


def companions(names, run=subprocess.run):
    """The running containers in the network of one of names, sorted: they lose it when that one restarts."""
    if not names:
        return []
    ids = run(["docker", "inspect", "-f", "{{.Id}}", *names], capture_output=True, text=True, timeout=60).stdout.split()
    running = run(["docker", "ps", "-q"], capture_output=True, text=True, timeout=60).stdout.split()
    if not running:
        return []
    out = run(["docker", "inspect", "-f", "{{.Name}} {{.HostConfig.NetworkMode}}", *running], capture_output=True,
              text=True, timeout=60).stdout
    shared = {f"container:{target}" for target in [*ids, *names]}
    return sorted(name.lstrip("/") for name, mode in (line.split() for line in out.splitlines()) if mode in shared)


def restart_order(names, after):
    """(restart first, restart after it): after (companions()) wait for the ones whose network they share."""
    return sorted(set(names) - set(after)), sorted(set(after))


def nightly(since, now, hour=lambda now: time.localtime(now).tm_hour):
    """Containers of NIGHTLY to restart now: in NIGHTLY_HOUR, once (a restarted one is young)."""
    if hour(now) != NIGHTLY_HOUR:
        return []
    return sorted(name for name, at in since.items() if now - at >= NIGHTLY_AGE)


def size(n):
    return f"{n / 2**30:g} GB" if n >= 2**30 else f"{n // 2**20} MB"


def plan(seen, sick, limit, state, now):
    """(containers to restart, alerts as ntfy message()s, new state).

    seen: events() since the last run; sick: unhealthy() now; limit: limits() of the containers
    in seen's oom events."""
    state = {"oom": dict(state.get("oom", {})), "sick": dict(state.get("sick", {})),
             "oomBefore": dict(state.get("oomBefore", {})),
             "oomTold": dict(state.get("oomTold", {})),
             "restarted": dict(state.get("restarted", {})), "alerted": list(state.get("alerted", [])),
             "well": dict(state.get("well", {}))}
    alerts, restart = [], []
    ooms = {}
    for t, name, action, _code in seen:
        if action == "oom":
            ooms.setdefault(name, t)
    for name, t in sorted(ooms.items()):
        died = any(n == name and a == "die" and code == "137" and when >= t for when, n, a, code in seen)
        if now - state["oom"].get(name, 0) < OOM_QUIET:
            continue
        again = now - state["oom"].get(name, state["oomBefore"].get(name, -OOM_AGAIN)) < OOM_AGAIN
        if name in state["oom"]:
            state["oomBefore"][name] = state["oom"][name]
        state["oom"][name] = now
        what = ("Docker restarted it." if died else "Docker stopped one of its processes; it kept running.")
        cap = f" of {size(limit[name])}" if limit.get(name) else ""
        if again:
            if now - state["oomTold"].get(name, -OOM_AGAIN) < OOM_AGAIN:
                continue  # told today already: once a day is enough to raise a limit
            state["oomTold"][name] = now
            alerts.append(message(f"{label(name)} keeps running out of memory",
                                  f"Twice in a day it went over its memory limit{cap}. {what} Raise its mem_limit "
                                  "(and memswap_limit) in its compose file, or look at what it was doing.", 4,
                                  group="todo", tags=["warning"], sequence=f"oom-{name}"))
        else:
            alerts.append(message(f"{label(name)} ran out of memory", f"It went over its memory limit{cap}. {what} "
                                  "Once is fine; a second time today becomes a problem message.", 3, group="log",
                                  tags=["warning"]))
    for name in list(state["sick"]):
        if name not in sick:  # healthy again, once it stays so for RECOVER
            well = state["well"].setdefault(name, now)
            if now - well < RECOVER:
                continue
            since = state["sick"].pop(name)
            state["well"].pop(name)
            state["restarted"].pop(name, None)
            if name in state["alerted"]:
                state["alerted"].remove(name)
                alerts.append(message(f"{label(name)} works again", f"Healthy again, after {duration(well - since)}.",
                                      2, tags=["white_check_mark"], sequence=f"hung-{name}"))
    for name in sick:
        since = state["sick"].setdefault(name, now)
        state["well"].pop(name, None)
        if name in state["alerted"]:
            continue
        if name in state["restarted"]:
            if now - state["restarted"][name] >= HUNG:
                state["alerted"].append(name)
                alerts.append(message(f"{label(name)} isn't working", "It fails its health check, and still did ten "
                                      f"minutes after being restarted. Check it: docker logs {name}.", 4,
                                      tags=["warning"], sequence=f"hung-{name}"))
        elif now - since >= HUNG:
            restart.append(name)
            state["restarted"][name] = now
    if restart:
        alerts.append(message(f"Restarted {names(restart)}", "It had failed its health check for ten minutes (hung)."
                              " Restarted it; nothing to do unless it happens again.", 2, group="log",
                              tags=["arrows_counterclockwise"]))
    return restart, alerts, state
