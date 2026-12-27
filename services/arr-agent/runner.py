#!/usr/bin/env python3
"""Wake the troubleshooting agent when downloads need help, and send its report to the phone.

Triggers: arr-recovery's "searches exhausted" webhook (POST /alert), and a cheap sweep of
`/agent/problems` every SWEEP_SECONDS. The agent CLI (Claude Code or Codex, AGENT_PROVIDER) only
runs when there is a problem it hasn't looked at in the last RECHECK_SECONDS, at most
MAX_RUNS_PER_DAY times, one run at a time.
"""
import json
import os
import re
import subprocess
import threading
import time
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

GATEWAY = os.environ.get("ARR_GATEWAY", "http://arr-recovery:8282")
PROVIDER = os.environ.get("AGENT_PROVIDER", "claude")
# Empty: the provider's default (Claude Code: sonnet here; Codex: its configured default).
MODEL = os.environ.get("AGENT_MODEL", "")
LANGUAGE = os.environ.get("AGENT_REPORT_LANGUAGE", "English")
# "read-only" (the default): the agent only looks and suggests; arr-recovery refuses its actions.
MODE = os.environ.get("AGENT_MODE", "read-only")
SWEEP_SECONDS = int(os.environ.get("AGENT_SWEEP_SECONDS", 7200))
RECHECK_SECONDS = int(os.environ.get("AGENT_RECHECK_SECONDS", 12 * 3600))
MAX_RUNS_PER_DAY = int(os.environ.get("AGENT_MAX_RUNS_PER_DAY", 6))
RUN_TIMEOUT = 30 * 60
STATE_DIR = Path(os.environ.get("AGENT_STATE_DIR", "/state"))
# The household's language (MEDIA_LANGUAGE in .env, English when unset): the playbook's language policy.
MEDIA_LANGUAGE = os.environ.get("MEDIA_LANGUAGE", "").strip().lower() or "en"
# MEDIA_AUDIO=original: the household watches the original audio with subtitles, not dubs.
DUBBED = os.environ.get("MEDIA_AUDIO", "").strip().lower() != "original"
# The playbook as written, and where the agent reads it with the language policy filled in.
PLAYBOOK = Path(__file__).resolve().parent / "workspace"
WORKSPACE = Path(os.environ.get("AGENT_WORKSPACE", "/tmp/workspace"))


def playbook():
    """workspace/AGENTS.md for this household: Spanish has the Castilian rules of scripts/arr-init.py's
    profile, any other language prefers its own audio and refuses nothing, and a household that watches
    the original audio prefers no dub at all."""
    never = dub_refusal = ""
    if not DUBBED:
        policy = ("original audio first; a dub is never better than the original. Then 4K over 1080p.\n"
                  f"  Subtitles in the household's language (the language tag `{MEDIA_LANGUAGE}`) if possible.")
    elif MEDIA_LANGUAGE in ("es", "es-es"):
        policy = ("Castilian Spanish audio first (even over 4K), then 4K within the same\n"
                  "  language. **Latino-only audio is never acceptable.** Original audio (with Spanish subtitles if\n"
                  "  possible) is the fallback when no Spanish release exists. Anime uses original audio.")
        never = "Latino-only audio, "
        # arr-recovery's answer to a grab that its downgrade guard stops (REFUSED_DUB in its app.py).
        dub_refusal = ("| `Would replace files that have a Spanish dub` | The files in the library have the Spanish dub "
                       "and this release lacks it. The server keeps the dub and won't take this release again. | Leave "
                       "the files as they are. `arr grab` only a release with Spanish audio; if there is none, there is "
                       "nothing to fix. |\n")
    else:
        policy = (f"audio in the household's language (the language tag `{MEDIA_LANGUAGE}`) first (even\n"
                  "  over 4K), then 4K within the same language. Original audio (with subtitles in that language\n"
                  "  if possible) is the fallback when no release in it exists. Anime uses original audio.")
    return ((PLAYBOOK / "AGENTS.md").read_text().replace("{{language_policy}}", policy)
            .replace("{{never_grab}}", never).replace("{{dub_refusal}}", dub_refusal))


def write_workspace():
    """The folder both CLIs work in: the playbook for this household, and Claude Code's pointer to it."""
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    (WORKSPACE / "AGENTS.md").write_text(playbook())
    (WORKSPACE / "CLAUDE.md").write_text((PLAYBOOK / "CLAUDE.md").read_text())


class State:
    def __init__(self, path):
        self.path = path
        self.data = json.loads(path.read_text()) if path.exists() else {"seen": {}, "runs": []}

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, sort_keys=True))
        tmp.replace(self.path)


def new_problems(state, problems, now):
    """Problems not handled recently. Keys that disappeared are forgotten so they can recur."""
    current = {p["key"] for p in problems}
    state.data["seen"] = {k: t for k, t in state.data["seen"].items() if k in current}
    return [p for p in problems if state.data["seen"].get(p["key"], 0) < now - RECHECK_SECONDS]


def runs_left(state, now):
    state.data["runs"] = [t for t in state.data["runs"] if t > now - 86400]
    return MAX_RUNS_PER_DAY - len(state.data["runs"])


def parse_report(text):
    """TITLE:/STATUS: header written by the agent (see workspace/AGENTS.md), then the body."""
    title, status, body = "Download check", "needs-you", []
    for line in (text or "").strip().splitlines():
        if line.upper().startswith("TITLE:"):
            title = line.split(":", 1)[1].strip()[:80] or title
        elif line.upper().startswith("STATUS:"):
            status = line.split(":", 1)[1].strip().lower()
        elif line.strip() != "```":
            body.append(line)
    return title, status, "\n".join(body).strip()


# What a problem's reason means, for the phone.
PLAIN = {"importPending": "Downloaded, waiting to import", "importBlocked": "Downloaded, but can't import by itself",
         "importFailed": "Import failed", "failedPending": "Download failed", "failed": "Download failed",
         "warning": "Download has a warning", "error": "Download failed"}
RELEASE_TAIL = re.compile(r"[\s.\[(_-]+(?:\d{3,4}p|2160|4K|UHD|WEB|WEBRip|WEB-DL|BluRay|BDRip|HDTV|REMUX|"
                          r"COMPLETE|MULTi|DUAL|x26[45]|H[ .]?26[45]|HEVC|AVC|NF|AMZN|DSNP|CR)\b.*", re.I)


SITE = re.compile(r"[\s.\[(]*(?:www\.)[\w-]+\.[a-z]{2,4}\b[\])]?", re.I)


def tidy(label):
    """A release name as a title: "[ToonsHub] Cyberpunk Edgerunners S02E01 1080p WEB…" ->
    "Cyberpunk Edgerunners S02E01", "TBBT901720p [www.newpct1.com].mkv" -> "TBBT901720p"
    (arr-recovery's release_title does the same)."""
    title = SITE.sub("", re.sub(r"\.(?:mkv|mp4|avi|m4v)$", "", label, flags=re.I))
    title = re.sub(r"^\s*(\[[^]]*\]\s*)+", "", title)
    if " " not in title.strip():
        title = title.replace(".", " ")
    title = RELEASE_TAIL.sub("", title)
    if title.count("[") > title.count("]"):
        title = title[:title.rfind("[")]
    title = re.sub(r"(\s*\[[^]]*\])+\s*$", "", title)
    return (title.strip(" .-[](,") or label)[:60]


def summary(problems, limit=5):
    """(title, message, app): what needs a person, grouped by what happened, a few titles each;
    app is the one *arr they're all in, for the tap to open its queue (None for both)."""
    groups = {}
    for p in problems:
        if p["kind"] == "health":
            what = f"{p['app'].capitalize()} says"
            name = p["label"]
        elif p["kind"] == "missing":
            what, name = "Nothing usable found after several searches", p["label"]
        else:
            reason = p["reason"]
            what = "Download not moving" if reason.startswith("stuck") else PLAIN.get(reason, reason)
            name = tidy(p["label"])
        names = groups.setdefault(what, [])
        if name not in names:
            names.append(name)
    apps = {p.get("app") for p in problems}
    app = apps.pop() if len(apps) == 1 else None
    lines = []
    for what, names in groups.items():
        lines.append(f"**{what}:**")
        lines += [f"- {name}" for name in names[:limit]]
        if len(names) > limit:
            lines.append(f"- and {len(names) - limit} more")
    lines.append("Tap to open the queue." if app else "Sonarr/Radarr → Activity → Queue.")
    count = sum(len(names) for names in groups.values())
    (what, names), = groups.items() if len(groups) == 1 else ((None, None),)
    if what and count == 1:
        title = f"{names[0]}: {what[0].lower()}{what[1:]}" if not what.endswith("says") else f"{what}: {names[0]}"
    elif what and not what.endswith("says"):
        title = f"{count} downloads: {what[0].lower()}{what[1:]}"
    else:
        title = f"{count} downloads need you"
    return title[:100], "\n".join(lines), app


def announce(state, problems, now, note="", remind=86400):
    """The message for problems nobody was told about yet, else a reminder of the open ones at most
    once a day (remind); None when there's nothing to say. Problems that went away are forgotten."""
    current = {p["key"] for p in problems}
    told = state.data["announced"] = {k: t for k, t in state.data.get("announced", {}).items() if k in current}
    new = [p for p in problems if p["key"] not in told]
    if new:
        for p in new:
            told[p["key"]] = now
        title, message, app = summary(new)
    elif problems and now - state.data.get("remindedAt", 0) >= remind and min(told.values()) <= now - remind:
        title, message, app = summary(problems)
        title = "Still waiting: " + title
    else:
        return None
    state.data["remindedAt"] = now
    return title, message + note, app


def report_group(status, mode=None):
    """Where a run's report goes: the agents topic while it's read-only (suggestions from a trial);
    once it acts, To do when you're needed and the server log when it fixed everything."""
    if (mode or MODE) != "act":
        return "agents"
    return "log" if status == "fixed" else "todo"


def notify(title, message, status="needs-you", app=None, group="todo", suggestions_since=None):
    tags = {"fixed": ["white_check_mark"], "partial": ["construction"]}.get(status, ["warning"])
    quiet = status == "fixed" or group == "agents"
    payload = {"title": title, "message": message[:3900] or title,
               "priority": 3 if quiet else 4, "tags": tags, "group": group}
    if app:
        payload["link"] = [app, "/activity/queue"]
    if suggestions_since is not None:
        # arr-recovery adds a button for each suggestion the read-only agent made since then.
        payload["suggestions_since"] = suggestions_since
    # Through arr-recovery: this container's network reaches nothing else.
    request = urllib.request.Request(GATEWAY + "/agent/notify", data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(request, timeout=15).close()
    except OSError as error:
        print(f"notify failed ({type(error).__name__}): {title}", flush=True)


def fetch_problems():
    with urllib.request.urlopen(GATEWAY + "/agent/problems", timeout=120) as response:
        return json.load(response)


def agent_command(provider, model, prompt, report_file):
    """argv for one unattended run. Both CLIs work in WORKSPACE (AGENTS.md is the playbook)."""
    if provider == "claude":
        # Defence in depth: Claude Code can be held to the `arr` tool alone.
        return ["claude", "-p", prompt, "--model", model or "sonnet", "--output-format", "json",
                "--permission-mode", "dontAsk", "--allowedTools", "Bash(arr *)",
                "--no-session-persistence"]
    if provider == "codex":
        # Codex can't be limited to one command, and its own sandbox needs kernel features
        # containers lack. The container is the sandbox: read-only, no keys, and a network that
        # reaches only arr-recovery and the provider's API.
        return ["codex", "exec", prompt, *(["-m", model] if model else []),
                "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check",
                "--ephemeral", "--color", "never", "-C", str(WORKSPACE), "-o", str(report_file)]
    raise ValueError(f"AGENT_PROVIDER must be claude or codex, not {provider!r}")


def logged_in(provider, home=None):
    home = Path(home or os.environ.get("HOME", "/state/home"))
    if provider == "claude":
        return bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"))
    return (home / ".codex/auth.json").exists() or bool(os.environ.get("OPENAI_API_KEY"))


def codex_api_key_login():
    """With OPENAI_API_KEY set and no ChatGPT login, store the key the way Codex expects."""
    auth = Path(os.environ.get("HOME", "/state/home")) / ".codex/auth.json"
    key = os.environ.get("OPENAI_API_KEY")
    if PROVIDER == "codex" and key and not auth.exists():
        subprocess.run(["codex", "login", "--with-api-key"], input=key, text=True,
                       capture_output=True, timeout=60)


def make_prompt(problems, fresh, mode=None):
    task = ("Fix what you safely can, following AGENTS.md, then write the report." if (mode or MODE) == "act" else
            "You are in read-only mode (AGENTS.md, \"Read-only mode\"): investigate as usual and run the one "
            "step you would take for each problem; the server saves it as a suggestion for the owner instead "
            "of doing it. Then write the report.")
    return (f"Write the final report in {LANGUAGE}.\n"
            f"New problems since the last check: {', '.join(p['label'] for p in fresh)}\n"
            f"Current `arr problems` output:\n{json.dumps(problems, ensure_ascii=False, indent=1)}\n" + task)


def run_agent(problems, fresh):
    prompt = make_prompt(problems, fresh)
    report_file = Path("/tmp/agent-report.md")
    report_file.unlink(missing_ok=True)
    result = subprocess.run(agent_command(PROVIDER, MODEL, prompt, report_file),
                            cwd=WORKSPACE, capture_output=True, text=True, timeout=RUN_TIMEOUT)
    failure = (result.stderr or result.stdout or "no output").strip()[-500:]
    if PROVIDER == "claude":
        try:
            return json.loads(result.stdout)
        except ValueError:
            return {"is_error": True, "result": failure}
    if result.returncode or not report_file.exists():
        return {"is_error": True, "result": failure}
    return {"is_error": False, "result": report_file.read_text()}


def report_file_text(stamp, problems, out, seconds):
    """The run's record in /state/reports: the problems it was given and the agent's report."""
    cost = f", cost ${out['total_cost_usd']:.2f}" if "total_cost_usd" in out else ""
    return (f"# {stamp}\n\nProblems:\n```json\n{json.dumps(problems, ensure_ascii=False, indent=1)}\n```\n\n"
            f"Result ({PROVIDER} {MODEL or 'default model'}, {'error' if out.get('is_error') else 'ok'}, "
            f"{seconds:.0f}s{cost}):\n\n{out.get('result') or ''}\n")


class Runner:
    def __init__(self, state):
        self.state = state
        self.wake = threading.Event()
        self.lock = threading.Lock()

    def check(self):
        now = time.time()
        problems = fetch_problems()
        with self.lock:
            fresh = new_problems(self.state, problems, now)
            if not logged_in(PROVIDER) or runs_left(self.state, now) <= 0:
                # No agent to fix them: tell the phone once per problem, and remind once a day.
                note = "" if not logged_in(PROVIDER) else "\n(The agent's runs for today are used up.)"
                said = announce(self.state, problems, now, note)
                self.state.save()
                if said:
                    title, message, app = said
                    notify(title, message, app=app)
                return
            if not fresh:
                self.state.save()
                return
            self.state.data["runs"].append(now)
            for p in fresh:
                self.state.data["seen"][p["key"]] = now
            self.state.save()
        print(f"agent run: {len(fresh)} new of {len(problems)} problems", flush=True)
        started = time.time()
        try:
            out = run_agent(problems, fresh)
        except subprocess.TimeoutExpired:
            out = {"is_error": True, "result": "The agent run timed out after 30 minutes."}
        report = out.get("result") or ""
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
        reports = STATE_DIR / "reports"
        reports.mkdir(exist_ok=True)
        (reports / f"{stamp}.md").write_text(report_file_text(stamp, problems, out, time.time() - started))
        if out.get("is_error"):
            title, message, app = summary(fresh)
            notify(title, message + "\n\nThe agent couldn't run: " + report[:300], app=app)
        else:
            title, status, body = parse_report(report)
            notify(title, body, status, group=report_group(status), suggestions_since=started)
        print(f"agent run: done in {time.time() - started:.0f}s", flush=True)

    def loop(self):
        time.sleep(60)  # Let arr-recovery start.
        while True:
            try:
                self.check()
            except Exception as error:
                print(f"agent check failed ({type(error).__name__}); retrying later", flush=True)
            self.wake.wait(SWEEP_SECONDS)
            self.wake.clear()


def handler(runner):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            # Digits only: a negative length would make read() wait until the client hangs up.
            length = self.headers.get("Content-Length") or "0"
            if not (length.isascii() and length.isdigit()):
                self.close_connection = True
                self.send_response(400); self.end_headers(); return
            self.rfile.read(min(int(length), 1 << 20))
            if self.path != "/alert":
                self.send_response(404); self.end_headers(); return
            runner.wake.set()  # Acknowledge now; the check runs in the background.
            self.send_response(204); self.end_headers()

        def do_GET(self):
            ok = self.path == "/health"
            self.send_response(200 if ok else 404); self.end_headers()
            if ok:
                self.wfile.write(b"ok")

        def log_message(self, fmt, *args):
            pass

    return Handler


if __name__ == "__main__":
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    write_workspace()
    agent_command(PROVIDER, MODEL, "", "")  # Fail at start on a bad AGENT_PROVIDER.
    codex_api_key_login()
    runner = Runner(State(STATE_DIR / "agent.json"))
    threading.Thread(target=runner.loop, daemon=True).start()
    print(f"arr-agent: {PROVIDER} ({MODEL or 'default model'}), sweep every {SWEEP_SECONDS}s, "
          f"max {MAX_RUNS_PER_DAY} runs/day, logged in: {logged_in(PROVIDER)}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8080), handler(runner)).serve_forever()
