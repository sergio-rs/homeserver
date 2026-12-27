#!/usr/bin/env python3
"""Tell the phone when a website on Cloudflare Pages goes live, or fails to.

    scripts/site-deploy-watch.py [--dry-run]

Reads SITE_DEPLOY_ACCOUNT (the Cloudflare account id), SITE_DEPLOY_PROJECT (the Pages project; empty:
off), SITE_DEPLOY_TOKEN (a Cloudflare API token with Cloudflare Pages: Read) and SITE_DEPLOY_NAME
(what the phone calls the site; default the project's name) from .env. Each production deployment
that finished is one message, oldest first: a success to the server log, a failure to problems, and
the first success after a failure replaces that failure. A tap opens the pull request named in the
commit message, or the commit. The last deployment told is kept in the state, so a restart never tells
one twice, with when Cloudflare ended it ("at"); one still building waits, and a skipped or cancelled
one, or one stuck past STALE, is passed over in silence. Cloudflare not answering for API_GRACE is one problem, replaced once it answers.

SITE_DEPLOY_SMOKE (optional) is a command of yours that checks the newest live deployment: it gets
the deployment's own pages.dev address as its one argument and exits 0 when the site works, 10 when
it doesn't, and anything else when the check itself couldn't run; what it prints is the message's
body. When the networks around the server block that address, it gets WARP's proxy in
SITE_DEPLOY_SMOKE_PROXY. State in $STATE_DIRECTORY; run every five minutes by the timer that
scripts/bootstrap-host.sh installs.
"""
import argparse
import json
import os
import re
import runpy
import signal
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ntfy = runpy.run_path(str(ROOT / "scripts/ntfy.py"))
message, duration, load_env = ntfy["message"], ntfy["duration"], ntfy["load_env"]
block = runpy.run_path(str(ROOT / "scripts/site-block-watch.py"))

API = "https://api.cloudflare.com/client/v4/"
STALE = 3600            # a deployment unfinished this long after it started is stuck
API_GRACE = 3600        # Cloudflare failing this long before the phone hears about it
PASSED_OVER = {"skipped", "canceled"}
FAILED_SEQ, API_SEQ, SMOKE_SEQ = "site-deploy-failed", "site-deploy-api", "site-deploy-smoke"
SMOKE_TIMEOUT = 85


def cloudflare(path, token):
    """GET one Cloudflare API path, its "result"; through WARP when a block keeps the API from
    answering directly. Tests replace this."""
    request = urllib.request.Request(API + path, headers={"Authorization": f"Bearer {token}"})
    with block["fetch"](request) as response:
        body = json.load(response)
    if not body.get("success"):
        raise ValueError(f"Cloudflare said: {body.get('errors')}")
    return body["result"]


def title_and_link(deployment):
    """"Revalidate the model (#23)" → ("Revalidate the model", the pull request's page)."""
    meta = deployment["deployment_trigger"]["metadata"]
    source = deployment.get("source", {}).get("config", {})
    repo = f"https://github.com/{source.get('owner')}/{source.get('repo_name')}"
    subject = (meta.get("commit_message") or "").split("\n", 1)[0].strip()
    if m := re.fullmatch(r"(.*?)\s*\(#(\d+)\)", subject):
        subject, click = m[1], f"{repo}/pull/{m[2]}"
    elif m := re.match(r"Merge pull request #(\d+) from \S+", subject):
        click = f"{repo}/pull/{m[1]}"
        subject = (meta.get("commit_message") or "").split("\n\n", 1)[-1].split("\n", 1)[0].strip() or subject
    else:
        click = f"{repo}/commit/{meta.get('commit_hash')}" if meta.get("commit_hash") and source else None
    return (subject if len(subject) <= 70 else subject[:69] + "…") or "a new version", click


def deploy_message(name, deployment, failed_stage, after_failure, dashboard):
    subject, click = title_and_link(deployment)
    if not failed_stage:
        if after_failure:
            return message(f"{name} deploys again", f"The new version is live: {subject}", 2,
                           tags=["rocket"], click=click, sequence=FAILED_SEQ)
        return message(f"{name} is live: {subject}", "The new version is on the site.", 2, group="log",
                       tags=["rocket"], click=click)
    return message(f"{name} didn't deploy: {subject}",
                   f"The site still shows the version before it. Cloudflare's {failed_stage} step failed."
                   f"\n[Build log]({dashboard}/{deployment['id']})", 4, tags=["warning"], click=click,
                   sequence=FAILED_SEQ)


def pending(deployments, last):
    """The deployments after last, oldest first; only the newest when last is unknown (first run)."""
    ids = [d["id"] for d in deployments]
    return list(reversed(deployments[:ids.index(last)])) if last in ids else deployments[:1]


def finished(deployments, last, now):
    """[(deployment, outcome)] after last, oldest first: outcome "" for live, the failed stage's name,
    or None for one passed over. Ends before the first still building."""
    found = []
    for d in pending(deployments, last):
        stage = d["latest_stage"]
        if stage["status"] == "failure":
            found.append((d, stage["name"]))
        elif stage["status"] in PASSED_OVER or d.get("is_skipped_build"):
            found.append((d, None))
        elif stage["name"] == "deploy" and stage["status"] == "success":
            found.append((d, ""))
        elif now - datetime.fromisoformat(d["created_on"].replace("Z", "+00:00")).timestamp() >= STALE:
            found.append((d, None))
        else:
            break
    return found


def smoke_route(url):
    """WARP's proxy when no address of url's host answers directly but WARP reaches it (a block,
    which visitors on the public domain may not have), else None: the check goes direct."""
    proxy = block["warp_proxy"]()
    seen = block["observe"](block["targets"](urllib.parse.urlparse(url).hostname), proxy)
    return f"http://{proxy[0]}:{proxy[1]}" if block["severity"](seen) == "full" else None


def smoke_check(command, url, route=smoke_route):
    """(True, False or None when the check couldn't run; what the command printed)."""
    if not isinstance(url, str) or not re.fullmatch(r"https://[a-z0-9.-]+\.pages\.dev/?", url):
        return None, "Cloudflare didn't provide a Pages deployment URL."
    proxy = route(url)
    if proxy:
        print(f"{url} is blocked here: checking it through WARP", file=sys.stderr)
    try:
        with subprocess.Popen([command, url], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              env={**os.environ, "SITE_DEPLOY_SMOKE_PROXY": proxy} if proxy else None,
                              start_new_session=True) as process:
            try:
                output, _ = process.communicate(timeout=SMOKE_TIMEOUT)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                return None, "The check went over its time limit."
    except OSError as error:
        return None, str(error)
    detail = output.decode(errors="replace").strip()[-600:]
    if process.returncode == 0:
        return True, detail
    if process.returncode == 10:
        return False, detail or "The check said the site doesn't work."
    return None, detail or f"The check's command exited with status {process.returncode}."


def report_smoke(name, deployment, command, state, emit, probe):
    url = deployment.get("url")
    healthy, detail = probe(command, url)
    if healthy is True:
        if state.get("smoke_problem"):
            emit(message(f"{name} passes its check again", "The new deployment passed it.", 2,
                         click=url, sequence=SMOKE_SEQ))
        state.pop("smoke_problem", None)
    else:
        title = f"{name} didn't pass its check" if healthy is False else f"Couldn't check {name}"
        emit(message(title, detail, 4 if healthy is False else 3, tags=["warning"], click=url,
                     sequence=SMOKE_SEQ))
        state["smoke_problem"] = True


def watch(env, state, now, emit, api=cloudflare, *, smoke=smoke_check):
    account, project = env["SITE_DEPLOY_ACCOUNT"], env["SITE_DEPLOY_PROJECT"]
    name = env.get("SITE_DEPLOY_NAME") or project
    dashboard = f"https://dash.cloudflare.com/{account}/pages/view/{project}"
    try:
        deployments = api(f"accounts/{account}/pages/projects/{project}/deployments?env=production&per_page=25",
                          env.get("SITE_DEPLOY_TOKEN"))
        found = finished(deployments, state.get("last"), now)
    except (OSError, ValueError, KeyError, TypeError) as error:
        since = state.setdefault("api_down_since", now)
        print(f"Cloudflare: {error}", file=sys.stderr)
        if now - since >= API_GRACE and not state.get("api_alerted"):
            emit(message(f"Can't check {name}'s deploys",
                         f"For {duration(now - since)} Cloudflare hasn't answered the server, so a failed deploy of "
                         f"{name} wouldn't reach you. If it lasts, check SITE_DEPLOY_TOKEN in .env "
                         f"(it may have expired).\n{error}", 3, sequence=API_SEQ))
            state["api_alerted"] = True
        return
    if state.get("api_alerted"):
        emit(message(f"{name}'s deploys are watched again",
                     f"Cloudflare answers again, after {duration(now - state['api_down_since'])}.", 2,
                     sequence=API_SEQ))
        del state["api_alerted"]
    state.pop("api_down_since", None)
    smoke_command = env.get("SITE_DEPLOY_SMOKE")
    newest_live = next((d for d, outcome in reversed(found) if outcome == ""), None)
    for deployment, outcome in found:
        if smoke_command and deployment is newest_live:
            report_smoke(name, deployment, smoke_command, state, emit, smoke)
        if outcome is not None:
            emit(deploy_message(name, deployment, outcome, state.get("failed"), dashboard))
            state["failed"] = bool(outcome)
            state["at"] = deployment["latest_stage"].get("ended_on")
        state["last"] = deployment["id"]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="print instead of notifying, keep the state")
    args = ap.parse_args()

    env = load_env()
    if not env.get("SITE_DEPLOY_PROJECT"):
        return
    path = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/homeserver-site-deploy-watch")) / "state.json"
    state = json.loads(path.read_text()) if path.exists() else {}

    def save():
        if not args.dry_run:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state))
            tmp.replace(path)

    def emit(m):
        if args.dry_run:
            print(f"{m['title']}: {m['message']}")
            return
        ntfy["send"](m, env)

    try:
        watch(env if not args.dry_run else {**env, "SITE_DEPLOY_SMOKE": ""}, state, time.time(), emit)
    finally:
        save()


if __name__ == "__main__":
    main()
