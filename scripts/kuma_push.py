#!/usr/bin/env python3
"""Tell Uptime Kuma's push monitors how the deploy and the debrid mount are doing.

    from kuma_push import push        (scripts/deploy.py and scripts/mount-watch.py load it with runpy)

The monitors "Deploy" and "Debrid mount" (config/monitoring/monitors.json, \"push\": true) are down
until something pushes to them, then follow what is pushed. Their push token is not stored anywhere:
it is the same hash of the monitor's name and KUMA_PASSWORD on both sides (scripts/monitoring-kuma.cjs
makes the monitor with it, token() here finds it), so the scripts need no new secret. They have no
phone alert of their own: deploy.py and mount-watch.py already send theirs.
"""
import hashlib
import subprocess
import urllib.parse
import urllib.request


def token(name, password):
    return hashlib.sha256(f"kuma-push:{name}:{password}".encode()).hexdigest()[:32]


def kuma_url():
    out = subprocess.run(["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}",
                          "uptime-kuma"], capture_output=True, text=True, check=True).stdout.split()
    return f"http://{out[0]}:3001"


def push(name, up, message, env, base=None, opener=urllib.request.urlopen):
    """One heartbeat for the push monitor `name`. Never raises: a Kuma that isn't there (or isn't set up
    yet, or no KUMA_PASSWORD) must not stop a deploy or the mount watch. Returns whether it was sent."""
    if not env.get("KUMA_PASSWORD"):
        return False
    try:
        query = urllib.parse.urlencode({"status": "up" if up else "down", "msg": message[:200]})
        url = f"{base or kuma_url()}/api/push/{token(name, env['KUMA_PASSWORD'])}?{query}"
        with opener(url, timeout=10):
            return True
    except (OSError, IndexError, subprocess.SubprocessError, ValueError) as error:
        print(f"kuma push {name!r} not sent ({error})")
        return False
