#!/usr/bin/env python3
"""Add or update a viewer-only Jellyfin user, for someone you share the jellyfin node with.

    scripts/jellyfin-user.py NAME [--libraries Movies,Series] [--sessions 2] [--reset-password]

The user can watch the chosen libraries and nothing else: not an administrator, can't delete or
download media, can't control other people's sessions, at most --sessions streams at once. They
get the same Spanish playback preferences as you. A new user's password is printed once and not
stored; re-running only refreshes the permissions, unless --reset-password.

Run on the server host: it reaches Jellyfin by its container address with JELLYFIN_API_KEY.
"""
import argparse
import json
import runpy
import secrets
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
media_init = runpy.run_path(str(ROOT / "scripts/media-init.py"))
# No 0/O or 1/l/i, so it can be read out or typed on a TV remote.
PASSWORD_CHARS = "abcdefghjkmnpqrstuvwxyz23456789"  # gitleaks:allow


def load_env():
    env = {}
    for line in (ROOT / ".env").read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()  # ./homeserver writes '…' around a value with a space
            env[k.strip()] = v[1:-1] if len(v) > 1 and v[0] == v[-1] == "'" else v.strip('"')
    return env


def container_ip(name):
    found = subprocess.run(["docker", "inspect", "-f", "{{json .NetworkSettings.Networks}}", name],
                           capture_output=True, text=True, check=True)
    networks = json.loads(found.stdout)            # an app can be on a network of its own too
    return next((n["IPAddress"] for n in (networks.get("proxy", {}), *networks.values()) if n.get("IPAddress")), "")


def password():
    return "-".join("".join(secrets.choice(PASSWORD_CHARS) for _ in range(4)) for _ in range(3))


def viewer_policy(policy, folder_ids, sessions):
    """The fetched policy with everything but watching the given libraries turned off."""
    policy = dict(policy)
    policy.update({
        "IsAdministrator": False,
        "IsDisabled": False,
        "IsHidden": True,
        "EnableAllFolders": False,
        "EnabledFolders": folder_ids,
        "EnableContentDeletion": False,
        "EnableContentDeletionFromFolders": [],
        "EnableContentDownloading": False,
        "EnableRemoteControlOfOtherUsers": False,
        "EnableSharedDeviceControl": False,
        "EnableLiveTvManagement": False,
        "EnableCollectionManagement": False,
        "EnableSubtitleManagement": False,
        "EnableLyricManagement": False,
        "EnablePublicSharing": False,
        "EnableRemoteAccess": True,
        "EnableMediaPlayback": True,
        "EnableVideoPlaybackTranscoding": True,
        "EnableAudioPlaybackTranscoding": True,
        "EnablePlaybackRemuxing": True,
        "MaxActiveSessions": sessions,
        "LoginAttemptsBeforeLockout": 5,
    })
    return policy


class Jellyfin:
    def __init__(self, base, api_key):
        self.base = base
        self.auth = f'MediaBrowser Token="{api_key}"'

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"{self.base}{path}", data=data, method=method,
                                     headers={"Authorization": self.auth, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("name")
    ap.add_argument("--libraries", help="comma-separated library names (default: all)")
    ap.add_argument("--sessions", type=int, default=2, help="streams at once (default 2)")
    ap.add_argument("--reset-password", action="store_true")
    args = ap.parse_args()

    env = load_env()
    jf = Jellyfin(f"http://{container_ip('jellyfin')}:8096", env["JELLYFIN_API_KEY"])
    libraries = {f["Name"]: f["ItemId"] for f in jf.call("GET", "/Library/VirtualFolders")}
    wanted = [n.strip() for n in args.libraries.split(",")] if args.libraries else sorted(libraries)
    unknown = [n for n in wanted if n not in libraries]
    if unknown:
        sys.exit(f"No library named {', '.join(unknown)}. There are: {', '.join(sorted(libraries))}.")

    user = next((u for u in jf.call("GET", "/Users") if u["Name"].lower() == args.name.lower()), None)
    pw = None
    if user is None:
        pw = password()
        user = jf.call("POST", "/Users/New", {"Name": args.name, "Password": pw})
        print(f"Created {args.name}.")
    elif user["Policy"]["IsAdministrator"]:
        sys.exit(f"{user['Name']} is an administrator; this script only manages viewers.")
    elif args.reset_password:
        pw = password()
        jf.call("POST", f"/Users/{user['Id']}/Password", {"ResetPassword": True})
        jf.call("POST", f"/Users/{user['Id']}/Password", {"NewPw": pw})
    user = jf.call("GET", f"/Users/{user['Id']}")

    jf.call("POST", f"/Users/{user['Id']}/Policy",
            viewer_policy(user["Policy"], [libraries[n] for n in wanted], args.sessions))
    cfg = dict(user["Configuration"], **media_init["playback_prefs"](media_init["language"](env)))
    jf.call("POST", f"/Users/Configuration?userId={user['Id']}", cfg)

    print(f"{user['Name']}: watches {', '.join(wanted)}; at most {args.sessions} streams at once.")
    if pw:
        print(f"Password: {pw}  (not stored anywhere: send it to them now)")


if __name__ == "__main__":
    main()
