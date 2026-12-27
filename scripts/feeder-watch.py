#!/usr/bin/env python3
"""Tell the phone when a pet may not have eaten: a feeder's missed meal, error, empty hopper, lost
connection or spent desiccant, each with a "back" message that replaces it, and two days running
with less food than planned. Quietly, each meal it gave, each feed by hand between meals and once a
day the total. All on the pet group's topic (NTFY_PET_TOPIC, empty: homeserver-pet).

    scripts/feeder-watch.py [--dry-run] [--raw]

It reads the feeder from Home Assistant, so any feeder with an integration there works. Nothing is
set: it does nothing. In .env (docs/examples.md, "Pet feeder alerts"):

- PET_FEEDER_HA_TOKEN: a long-lived token of a Home Assistant user. PET_FEEDER_HA_URL only when Home
  Assistant isn't this server's container (http://homeassistant.local:8123).
- PET_FEEDER_DISPENSED: the sensor with what the feeder gave today, back at 0 each midnight.
- PET_FEEDER_MEALS: the plan, as time=amount pairs (08:00=20,14:00=20,20:00=20). A meal counts as
  missed PET_FEEDER_GRACE minutes (empty: 20) after its time when the sensor hasn't gone up since
  ten minutes before it. A meal so late that midnight comes first is never told as missed, since
  the sensor is back at 0 by then: ./homeserver doctor names one (problems()).
- PET_FEEDER_FOOD: a binary sensor that is on when food is low, or a level that is low under
  PET_FEEDER_FOOD_MIN (empty: 1). PET_FEEDER_ERROR: a binary sensor that is on for a problem, or a
  sensor with the problem's words. PET_FEEDER_DESICCANT: the days the desiccant has left.
- PET_FEEDER_PET: how the messages call the pet ("the cat", "Milo"; empty: "the pet").
  PET_FEEDER_EMOJI: the daily total's emoji, as ntfy names it (empty: paw_prints).

A feeder Home Assistant can't read: local/feeder.py takes its place when it exists, with
configured(env), read(env, state, now) returning the same snapshot as home_assistant(), and
CONDITIONS for what can go wrong on the way to the feeder. A server that moves from one source to
the other keeps its state: the first run after it leaves the day's earlier meals alone, and the
last days' totals carry over when each source reads one feeder.

--raw prints what was read. State in $STATE_DIRECTORY; run every five minutes by the timer that
scripts/bootstrap-host.sh installs.
"""
import argparse
import json
import os
import re
import runpy
import subprocess
import sys
import urllib.error
import urllib.request
from collections import namedtuple
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ntfy = runpy.run_path(str(ROOT / "scripts/ntfy.py"))
message, duration, load_env = ntfy["message"], ntfy["duration"], ntfy["load_env"]

GRACE = 20               # minutes after a meal's time before it counts as missed (and the day's summary)
EVERY = 5 * 60           # the timer's interval: the day's last run is at most this long before midnight
EARLY = 10 * 60          # a feeder's clock may run ahead: what it gives this long before a meal is that meal
RECOVER = 10 * 60        # a problem has to stay gone this long before its back message
KEEP_DAYS = 14
LOW_SHARE = 0.75         # a day the feeder gave less than this share of the plan is a low day
DESICCANT_DAYS = 3
ROLES = ("dispensed", "food", "error", "desiccant")
FINE = ("", "off", "ok", "none", "normal", "no_error", "no error", "0", "unknown")

# Each problem the watch can report: active(subject) for a "source" subject (the snapshot) or a
# "feeder" one (a feeder of the snapshot). It is sent once it has been active for hold seconds, and
# its back message once it has been gone for RECOVER. Texts take {pet}, {Pet}, {label}, {lasted},
# {says} and {detail}.
Condition = namedtuple("Condition", "name scope hold priority active problem back")

FEEDER_CONDITIONS = (
    Condition("offline", "feeder", 30 * 60, 4, lambda f: f["offline"],
              ("{label} is offline",
               "It has had no connection for {lasted}, so the server can't tell whether {pet}'s meals come out. "
               "Check that it has power and Wi-Fi."),
              ("{label} is online again", "After {lasted} offline.")),
    Condition("food", "feeder", 0, 4, lambda f: f["food_low"],
              ("{label} is almost out of food", "Fill it up before the next meal."),
              ("{label} has food again", "It was low for {lasted}.")),
    Condition("desiccant", "feeder", 0, 3,
              lambda f: f["desiccant"] is not None and f["desiccant"] <= DESICCANT_DAYS,
              ("{label} needs a new desiccant bag",
               "The one inside runs out within three days, and the food can go soft. Put in a new bag, then reset "
               "its counter in the feeder's app."),
              ("{label} has a new desiccant bag", "Its counter was reset.")),
    Condition("error", "feeder", 0, 4, lambda f: f["error"] is not None,
              ("{label} reports a problem",
               "{Pet}'s next meal may not come out: check it, and feed {pet} by hand if needed.{says}"),
              ("{label} works again", "Its problem cleared, after {lasted}.")),
)

HA_CONDITIONS = (
    Condition("token", "source", 0, 4, lambda s: s["failure"] == "token",
              ("The pet feeder alerts can't sign in to Home Assistant",
               "Home Assistant turned down the token saved on the server, so nothing is watching {pet}'s meals. "
               "Make a new long-lived token and save it as PET_FEEDER_HA_TOKEN."),
              ("The pet feeder alerts work again", "Signed in to Home Assistant, after {lasted}.")),
    # Held: for its first minute a restarted Home Assistant answers without the feeder's entities.
    Condition("missing", "source", 10 * 60, 4, lambda s: s["failure"] == "missing",
              ("The pet feeder alerts can't find the feeder",
               "Home Assistant has no entity {detail}, so nothing is watching {pet}'s meals. Compare the "
               "PET_FEEDER_ settings on the server with the feeder's entities in Home Assistant."),
              ("The pet feeder alerts found the feeder", "It's watched again, after {lasted}.")),
    Condition("unreachable", "source", 30 * 60, 3, lambda s: s["failure"] == "unreachable",
              ("Can't reach Home Assistant",
               "For {lasted} the server couldn't ask Home Assistant about the feeder, so it can't tell whether "
               "{pet}'s meals come out. Check that Home Assistant is running."),
              ("Home Assistant answers again", "The feeder is watched again, after {lasted}.")),
)


def http(url, headers):
    """GET url as parsed JSON. Tests replace this."""
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as response:
        return json.load(response)


def plan(text):
    """PET_FEEDER_MEALS as [(seconds after midnight, amount)], in the day's order."""
    meals = []
    for part in filter(None, re.split(r"[,\s]+", text or "")):
        found = re.fullmatch(r"(\d{1,2}):(\d{2})=(\d+(?:\.\d+)?)", part)
        if not found or int(found[1]) > 23 or int(found[2]) > 59:
            sys.exit(f"PET_FEEDER_MEALS: {part!r} isn't a meal. Write each as time=amount: 08:00=20,14:00=20")
        meals.append((int(found[1]) * 3600 + int(found[2]) * 60, float(found[3])))
    return sorted(meals)


def problems(env):
    """What ./homeserver doctor says about the plan: [(level, message, fix)]. A meal is judged at its
    time plus the grace period, by a run of the same day: later than that, nothing can tell it missed."""
    try:
        meals = plan(env.get("PET_FEEDER_MEALS"))
        last = 86400 - int(env.get("PET_FEEDER_GRACE") or GRACE) * 60 - EVERY
    except (SystemExit, ValueError) as e:
        return [("warn", f"Pet feeder alerts: {e}", "./homeserver env set PET_FEEDER_MEALS 08:00=20,14:00=20")]
    late = [clock(when) for when, _ in meals if when > last]
    if not late:
        return []
    return [("warn", f"Pet feeder alerts: the {' and '.join(late)} meal{'s are' if len(late) > 1 else ' is'} too close to "
             "midnight to be watched, so the phone never hears that it didn't come out",
             f"move it to {clock(max(last, 0))} or earlier, in the feeder's app and in PET_FEEDER_MEALS (the sensor with "
             "what the feeder gave today is back at 0 at midnight, before a missed meal can be told)")]


def number(entity):
    try:
        return float(entity["state"])
    except (KeyError, TypeError, ValueError):
        return None


def tidy(amount):
    """20.0 as 20, 12.5 as 12.5."""
    return f"{amount:g}" if isinstance(amount, float) else str(amount)


def ha_configured(env):
    return bool(env.get("PET_FEEDER_HA_TOKEN")) and any(env.get(f"PET_FEEDER_{r.upper()}") for r in ROLES)


def ha_entities(env, http=http):
    """{role: the entity's state object} for each PET_FEEDER_ entity that is set."""
    base = (env.get("PET_FEEDER_HA_URL") or f"http://{ntfy['container_ip']('homeassistant')}:8123").rstrip("/")
    headers = {"Authorization": f"Bearer {env['PET_FEEDER_HA_TOKEN']}"}
    seen = {}
    for role in ROLES:
        if entity := env.get(f"PET_FEEDER_{role.upper()}"):
            try:
                seen[role] = http(f"{base}/api/states/{entity}", headers)
            except urllib.error.HTTPError as e:
                e.entity = entity
                raise
    return seen


def ha_meals(env, today, now, counter):
    """Today's planned meals, each with what the dispensed sensor rose by around its time. today is
    this day's part of the state: the sensor's reading before each meal and the meals already told."""
    elapsed = now.hour * 3600 + now.minute * 60 + now.second
    planned = [(f"{when // 3600:02d}{when % 3600 // 60:02d}", when, amount) for when, amount in plan(env.get("PET_FEEDER_MEALS"))]
    if "base" not in today:  # the first run ever: the meals before it were never watched, nor what the sensor shows
        today.update(base={key: counter or 0 for key, _, _ in planned},
                     skipped=[key for key, when, _ in planned if elapsed >= when])
    base, given, skipped = today["base"], today.setdefault("given", {}), today.setdefault("skipped", [])
    grace, last = int(env.get("PET_FEEDER_GRACE") or GRACE) * 60, today.get("at", elapsed)
    if counter is not None:
        if last is None or elapsed - last > grace:  # the watch didn't run for a while (the server was off)
            # Two meals or more came due meanwhile: what the sensor rose by can't be told apart, so none is watched
            due = [key for key, when, _ in planned if key not in given and key not in skipped
                   and elapsed >= when - EARLY and (last is None or when + grace > last)]
            skipped += due if len(due) > 1 else []
        today["at"] = elapsed
    for key, when, _ in reversed(planned):  # a rise is the latest meal it can be: an earlier one stays missed
        if counter is None or key in given:
            continue
        if elapsed < when - EARLY or counter < base.get(key, 0):
            base[key] = counter
        elif counter > base.get(key, 0) and key not in skipped:
            given[key] = counter - base.get(key, 0)
            base.update({other: counter for other, _, _ in planned if other != key})  # one rise is one meal
    return [{"id": key, "time": when, "amount": amount, "given": given.get(key), "skipped": key in skipped}
            for key, when, amount in planned]


def home_assistant(env, state, now, http=http):
    """The snapshot the checks read: {"failure": None or the source condition's name, "detail",
    "feeders": {id: {"label", "offline", "food_low", "error" (None, or its words), "desiccant" (days
    or None), "unit", "meals": [{"id", "time", "amount", "given" (None until it came out),
    "skipped", "empty"}], "planned", "given", "unread" (the dispensed sensor reads no number)}}}."""
    try:
        seen = ha_entities(env, http)
    except urllib.error.HTTPError as e:
        print(f"Home Assistant answered {e.code} for {e.entity}", file=sys.stderr)
        failure = "token" if e.code in (401, 403) else "missing" if e.code == 404 else "unreachable"
        return {"failure": failure, "detail": e.entity, "feeders": {}}
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        print(f"Home Assistant unreachable: {e!r}", file=sys.stderr)
        return {"failure": "unreachable", "feeders": {}}
    words = lambda role: str(seen.get(role, {}).get("state", "")).strip()
    offline = any(e.get("state") == "unavailable" for e in seen.values())
    level, counter = number(seen.get("food")), number(seen.get("dispensed"))
    food_low = words("food") == "on" or (level is not None and level < float(env.get("PET_FEEDER_FOOD_MIN") or 1))
    error = None if words("error").lower() in FINE + ("unavailable",) else "" if words("error") == "on" else words("error")
    day = now.strftime("%Y%m%d")
    today = state.setdefault("readings", {})
    if today.get("day") != day:
        first = not today
        today.clear()
        today.update({"day": day} if first else {"day": day, "base": {}, "at": None})  # at: this day's last run
    meals = [] if "dispensed" not in seen else ha_meals(env, today, now, counter)
    for meal in meals:
        meal["empty"] = food_low
    return {"failure": None, "feeders": {"feeder": {
        "label": "The feeder", "offline": offline, "food_low": food_low, "error": error,
        "desiccant": number(seen.get("desiccant")),
        "unit": (seen.get("dispensed", {}).get("attributes") or {}).get("unit_of_measurement") or "g",
        "meals": meals, "planned": sum(m["amount"] for m in meals), "unread": "dispensed" in seen and counter is None,
        # the sensor's own total, with a feed by hand; never less than the meals seen, for one that starts again late
        "given": max(counter or 0, sum(m["given"] or 0 for m in meals))}}}


HOME_ASSISTANT = {"NAME": "home-assistant", "configured": ha_configured, "read": home_assistant,
                  "CONDITIONS": HA_CONDITIONS}
HISTORY = ("conditions", "meals", "totals", "low_days")  # what the watch itself keeps; the rest is a source's own


def track(tracked, key, active, hold, now):
    """Move one condition along: "problem" or "back" when its message is due, else None."""
    entry = tracked.get(key)
    if active:
        entry = tracked.setdefault(key, {"since": now, "sent": False})
        entry.pop("clear", None)
        if not entry["sent"] and now - entry["since"] >= hold:
            entry["sent"] = True
            return "problem"
    elif entry and not entry["sent"]:
        del tracked[key]
    elif entry:
        clear = entry.setdefault("clear", now)
        if now - clear >= RECOVER:
            del tracked[key]
            return "back" if entry["sent"] else None
    return None


def check_conditions(conditions, state, snapshot, now, emit, pet):
    tracked = state.setdefault("conditions", {})
    subjects = {"account": ("source", snapshot)} | {f: ("feeder", s) for f, s in snapshot["feeders"].items()}
    for subject, (scope, data) in subjects.items():
        for c in (c for c in conditions if c.scope == scope):
            key = f"{subject}-{c.name}"
            entry = dict(tracked.get(key) or {})
            due = track(tracked, key, c.active(data), c.hold, now)
            if not due:
                continue
            lasted = duration((entry.get("clear", now) if due == "back" else now) - entry.get("since", now))
            title, body = c.problem if due == "problem" else c.back
            fields = {"label": data.get("label", ""), "lasted": lasted, "pet": pet, "Pet": pet[0].upper() + pet[1:],
                      "says": f" The feeder says: {data['error']}." if data.get("error") else "",
                      "detail": data.get("detail", "")}
            emit(message(title.format(**fields), body.format(**fields), c.priority if due == "problem" else 2,
                         group="pet", tags=["warning"] if due == "problem" else ["white_check_mark"],
                         sequence=f"feeder-{key}"))


def clock(seconds):
    """"8 am", "2:30 pm": the 12-hour clock the phone reads."""
    hour, minute = seconds // 3600 % 24, seconds % 3600 // 60
    return f"{hour % 12 or 12}{f':{minute:02d}' if minute else ''} {'am' if hour < 12 else 'pm'}"


def check_meals(state, snapshot, now, emit, pet, grace):
    """A quiet line per given meal; a problem per missed one, replaced if it is reported given after all."""
    day = now.strftime("%Y%m%d")
    elapsed = now.hour * 3600 + now.minute * 60 + now.second
    for device, feeder in snapshot["feeders"].items():
        if feeder["offline"]:  # its meals are known once it's back
            continue
        days = state.setdefault("meals", {}).setdefault(device, {})
        for old in sorted(days)[:-KEEP_DAYS]:
            del days[old]
        outcomes = days.setdefault(day, {})
        unit = feeder["unit"]
        for meal in feeder["meals"]:
            when, meal_id, seen, given = meal["time"], str(meal["id"]), outcomes.get(str(meal["id"])), meal["given"]
            where = "" if feeder["label"] == "The feeder" else f" ({feeder['label']})"
            planned = tidy(meal["amount"])
            sequence = f"feeder-{device}-meal-{day}-{meal_id}"
            title = f"{pet[0].upper()}{pet[1:]}'s {clock(when)} meal"
            if seen is None and elapsed >= when + grace and not meal["skipped"] and given is None:
                outcomes[meal_id] = {"outcome": "missed", "item": meal}
                if meal["empty"]:
                    title, body = (f"{title} didn't come out: no food left",
                                   f"The feeder{where} is empty, so it couldn't give the {planned} {unit} "
                                   f"planned. Fill it up, and feed {pet} by hand.")
                else:
                    title, body = (f"{title} didn't come out",
                                   f"The feeder{where} hasn't given the {planned} {unit} planned. Check "
                                   f"that no food is stuck in the outlet, and feed {pet} by hand if the bowl is empty.")
                emit(message(title, body, 4, group="pet", tags=["warning"], sequence=sequence))
            elif seen is None and given is not None:
                outcomes[meal_id] = {"outcome": "given", "item": meal}
                emit(message(f"{title}: {tidy(given)} {unit}",
                             f"The feeder{where} gave {tidy(given)} {unit} of the {planned} {unit} planned.", 2,
                             group="pet", tags=["bowl_with_spoon"]))
            elif seen and seen["outcome"] == "missed" and given is not None:
                outcomes[meal_id] = {"outcome": "late", "item": seen["item"], "then": meal}
                emit(message(f"{title} came out after all", f"The feeder{where} now reports it as given.", 2,
                             group="pet", tags=["white_check_mark"], sequence=sequence))


def check_hand(state, snapshot, now, emit, pet, grace):
    """A quiet line when the feeder gives food that is no planned meal's, a feed by hand: the day's total
    beyond what its meals gave, told as it grows. What it grew by on a day's first run (the sensor may
    still show the day before), after the watch didn't run for a while, or around a meal's time can't be
    told apart from meals, so it only counts in the day's total."""
    day = now.strftime("%Y%m%d")
    elapsed = now.hour * 3600 + now.minute * 60 + now.second
    for device, feeder in snapshot["feeders"].items():
        if feeder["offline"] or feeder.get("unread"):  # an unreadable sensor is no food taken back
            continue
        extra = max(0, feeder["given"] - sum(m["given"] or 0 for m in feeder["meals"]))
        seen = state.setdefault("hand", {}).get(device)
        unclear = (seen is None or seen["day"] != day or now.timestamp() - seen["at"] > grace
                   or any(m["time"] - EARLY <= elapsed < m["time"] + grace for m in feeder["meals"]))
        told = extra if unclear else min(seen["told"], extra)  # less: the sensor started again
        state["hand"][device] = {"day": day, "told": extra, "at": now.timestamp()}
        if extra > told:
            where = "" if feeder["label"] == "The feeder" else f" ({feeder['label']})"
            emit(message(f"{pet[0].upper()}{pet[1:]} got {tidy(extra - told)} {feeder['unit']} by hand",
                         f"The feeder{where} gave it by {clock(elapsed)}, besides the planned meals.", 2,
                         group="pet", tags=["raised_hand"]))


def check_summary(state, snapshot, now, emit, emoji, grace):
    """The day's total once, after its last meal, beside the average of the days before."""
    day = now.strftime("%Y%m%d")
    elapsed = now.hour * 3600 + now.minute * 60 + now.second
    for device, feeder in snapshot["feeders"].items():
        times = [m["time"] for m in feeder["meals"]]
        totals = state.setdefault("totals", {}).setdefault(device, {})
        if not times or elapsed < max(times) + grace or feeder["offline"] or day in totals:
            continue
        unit, given = feeder["unit"], feeder["given"]
        before = [totals[d] for d in sorted(totals) if d < day][-7:]
        totals[day] = given
        for old in sorted(totals)[:-KEEP_DAYS]:
            del totals[old]
        body = f"{tidy(given)} {unit} of the {tidy(feeder['planned'])} {unit} planned."
        if before:
            body += f" On average {round(sum(before) / len(before))} {unit} a day over the {len(before)} days before."
        emit(message(f"{feeder['label']} gave {tidy(given)} {unit} today", body, 2, group="pet", tags=[emoji]))


def check_low_days(state, snapshot, now, emit, pet):
    """Once a day after its summary: a message when the feeder gave less than LOW_SHARE of the plan two
    days running or more, replaced by a back message on the first full day after."""
    day = now.strftime("%Y%m%d")
    for device, feeder in snapshot["feeders"].items():
        totals = (state.get("totals") or {}).get(device) or {}
        judged = state.setdefault("low_days", {})
        if day not in totals or judged.get(device) == day:
            continue
        judged[device] = day
        unit, limit = feeder["unit"], LOW_SHARE * feeder["planned"]

        def streak(date):
            """How many days in a row up to date the feeder gave less than the limit."""
            count = 0
            while (key := date.strftime("%Y%m%d")) in totals and totals[key] < limit:
                count, date = count + 1, date - timedelta(days=1)
            return count

        low, before = streak(now), streak(now - timedelta(days=1))
        sequence = f"feeder-{device}-low-days"
        if low >= 2:
            emit(message(f"{pet[0].upper()}{pet[1:]} got less food {low} days running",
                         f"{feeder['label']} gave {tidy(totals[day])} {unit} today, of the {tidy(feeder['planned'])} "
                         f"{unit} planned. Check that it has food and nothing is stuck, and make up for it by hand. "
                         f"If {pet} is eating less, tell the vet.", 3, group="pet", tags=["warning"], sequence=sequence))
        elif before >= 2:
            emit(message(f"{pet[0].upper()}{pet[1:]} got a full day's food again",
                         f"{feeder['label']} gave {tidy(totals[day])} {unit} today, after {before} days with less.", 2,
                         group="pet", tags=["white_check_mark"], sequence=sequence))


def take_over(state, feeders, conditions):
    """The history another source left, for the feeder this one reads: one feeder then and one now
    are the same feeder under another id, so its days' totals, what was told about each day and its
    open problems carry over. Problems only the other source could have go."""
    del state["moved"]
    old = {d for part in HISTORY[1:] for d in state.get(part, {})} - set(feeders)
    tracked = state.setdefault("conditions", {})
    if len(old) == 1 and len(feeders) == 1:
        was, new = old.pop(), next(iter(feeders))
        for day, outcomes in state.get("meals", {}).pop(was, {}).items():
            mine = state["meals"].setdefault(new, {})
            mine[day] = {**outcomes, **mine.get(day, {})}
        for day, total in state.get("totals", {}).pop(was, {}).items():
            state["totals"].setdefault(new, {}).setdefault(day, total)
        if was in state.get("low_days", {}):
            state["low_days"][new] = max(state["low_days"].pop(was), state["low_days"].get(new, ""))
        for key in [k for k in tracked if k.startswith(f"{was}-")]:
            tracked.setdefault(new + key[len(was):], tracked.pop(key))
    for key in set(tracked) - {f"{subject}-{c.name}" for subject in ("account", *feeders) for c in conditions}:
        del tracked[key]


def watch(source, env, state, now, emit=print):
    """One run: read the feeder, then emit() each due message, the state already updated for it."""
    name = source.get("NAME", "local/feeder.py")
    if state and state.get("source") != name:  # another source wrote this state: only the history stays
        for key in set(state) - set(HISTORY):
            del state[key]
        state["moved"] = True
    state["source"] = name
    snapshot = source["read"](env, state, now)
    if state.get("moved") and snapshot["feeders"]:
        take_over(state, snapshot["feeders"], tuple(source["CONDITIONS"]) + FEEDER_CONDITIONS)
    pet = env.get("PET_FEEDER_PET") or "the pet"
    grace = int(env.get("PET_FEEDER_GRACE") or GRACE) * 60
    check_conditions(tuple(source["CONDITIONS"]) + FEEDER_CONDITIONS, state, snapshot, now.timestamp(), emit, pet)
    check_meals(state, snapshot, now, emit, pet, grace)
    check_hand(state, snapshot, now, emit, pet, grace)
    check_summary(state, snapshot, now, emit, env.get("PET_FEEDER_EMOJI") or "paw_prints", grace)
    check_low_days(state, snapshot, now, emit, pet)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="print instead of notifying, keep the state")
    ap.add_argument("--raw", action="store_true", help="print what was read from the feeder and stop")
    args = ap.parse_args()

    local = ROOT / "local/feeder.py"
    source = runpy.run_path(str(local), {"Condition": Condition}) if local.exists() else HOME_ASSISTANT
    env = load_env()
    if not source["configured"](env):
        return
    path = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/homeserver-feeder-watch")) / "state.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    now = datetime.now().astimezone()

    def save():
        if not args.dry_run:
            tmp = path.with_suffix(".tmp")
            tmp.touch(mode=0o600)  # a source may keep its session here
            tmp.write_text(json.dumps(state))
            tmp.replace(path)

    def emit(m):
        if args.dry_run:
            print(f"{m['title']}: {m['message']}")
            return
        ntfy["send"](m, env)
        save()

    if args.raw:
        print(json.dumps(source["read"](env, state, now), indent=1, ensure_ascii=False))
        return
    watch(source, env, state, now, emit=emit)
    save()


if __name__ == "__main__":
    main()
