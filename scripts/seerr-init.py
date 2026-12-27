#!/usr/bin/env python3
"""Set up Seerr (the request UI) through its API: Jellyfin sign-in, libraries, Radarr and Sonarr.

Idempotent. Run after `make media-init` and `make arr-init`. You log in to Seerr with your Jellyfin
user and password.
"""
import http.cookiejar
import json
import runpy
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
language = runpy.run_path(str(ROOT / "scripts/language.py"))["language"]

PROFILE_ANIME = "Anime - original audio"


def load_env():
    env = {}
    for line in (ROOT / ".env").read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()  # ./homeserver writes '…' around a value with a space
            env[k.strip()] = v[1:-1] if len(v) > 1 and v[0] == v[-1] == "'" else v.strip('"')
    return env


def set_env(key, value):
    path = ROOT / ".env"
    lines = path.read_text().splitlines()
    for i, line in reversed(list(enumerate(lines))):  # the last line for a key is the one that counts
        if line.startswith(f"{key}="):
            lines[i] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n")
    path.chmod(0o600)


def container_ip(name):
    return subprocess.run(
        ["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", name],
        capture_output=True, text=True, check=True).stdout.strip()


opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def call(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with opener.open(req, timeout=120) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {url} -> {e.code}: {e.read().decode(errors='replace')[:300]}") from None
    return json.loads(raw) if raw else None


def arr_profile(base, key, name):
    profiles = call("GET", f"{base}/qualityprofile", headers={"X-Api-Key": key})
    return next(p for p in profiles if p["name"] == name)


def main():
    env = load_env()
    lang = language(env)
    base = f"http://{container_ip('seerr')}:5055/api/v1"
    for _ in range(40):
        try:
            public = call("GET", f"{base}/settings/public")
            break
        except (RuntimeError, urllib.error.URLError, OSError):
            time.sleep(3)
    else:
        sys.exit("Seerr did not become ready")

    login = {"username": env["JELLYFIN_USER"], "password": env["JELLYFIN_PASSWORD"]}
    if not public["initialized"] and public.get("mediaServerType") != 2:
        # First run: this also tells Seerr where Jellyfin is and makes this user the admin.
        login.update({"hostname": "jellyfin", "port": 8096, "useSsl": False, "urlBase": "",
                      "serverType": 2, "email": f"{env['JELLYFIN_USER']}@homeserver.local"})
    call("POST", f"{base}/auth/jellyfin", login)

    # Jellyfin libraries: sync the list and enable all of them.
    for library in call("POST", f"{base}/settings/jellyfin/library/sync"):
        if not library["enabled"]:
            call("PUT", f"{base}/settings/jellyfin/library/{library['id']}", {"enabled": True})
            print(f"  seerr: library {library['name']} enabled")
    # Links in Seerr ("Play on Jellyfin") should open the tailnet address, not the internal one.
    call("POST", f"{base}/settings/jellyfin", {"externalHostname": f"https://jellyfin.{env['TS_TAILNET']}"})

    radarr_api = f"http://{container_ip('radarr')}:7878/api/v3"
    sonarr_api = f"http://{container_ip('sonarr')}:8989/api/v3"
    lib = env["LIBRARY_DIR"]

    if not call("GET", f"{base}/settings/radarr"):
        p = arr_profile(radarr_api, env["RADARR_API_KEY"], lang.profile)
        call("POST", f"{base}/settings/radarr", {
            "name": "Radarr", "hostname": "radarr", "port": 7878, "apiKey": env["RADARR_API_KEY"],
            "useSsl": False, "activeProfileId": p["id"], "activeProfileName": p["name"],
            "activeDirectory": f"{lib}/movies", "is4k": False, "minimumAvailability": "released",
            "isDefault": True, "syncEnabled": True, "preventSearch": False,
            "externalUrl": f"https://radarr.{env['TS_TAILNET']}"})
        print("  seerr: Radarr connected")

    if not call("GET", f"{base}/settings/sonarr"):
        p = arr_profile(sonarr_api, env["SONARR_API_KEY"], lang.profile)
        pa = arr_profile(sonarr_api, env["SONARR_API_KEY"], PROFILE_ANIME)
        call("POST", f"{base}/settings/sonarr", {
            "name": "Sonarr", "hostname": "sonarr", "port": 8989, "apiKey": env["SONARR_API_KEY"],
            "useSsl": False, "activeProfileId": p["id"], "activeProfileName": p["name"],
            "activeDirectory": f"{lib}/series",
            # Anime requests go to their own folder with the original-audio profile.
            "activeAnimeProfileId": pa["id"], "activeAnimeProfileName": pa["name"],
            "activeAnimeDirectory": f"{lib}/anime",
            "enableSeasonFolders": True, "is4k": False, "isDefault": True, "syncEnabled": True,
            # arr-recovery searches new shows instead: a season at a time, so it takes season packs,
            # where Sonarr's own search goes episode by episode (Boruto: 293 searches, 3 hours).
            "preventSearch": True, "externalUrl": f"https://sonarr.{env['TS_TAILNET']}"})
        print("  seerr: Sonarr connected")
    for server in call("GET", f"{base}/settings/sonarr"):
        if not server.get("preventSearch"):
            call("PUT", f"{base}/settings/sonarr/{server['id']}", {**{k: v for k, v in server.items() if k != "id"}, "preventSearch": True})
            print(f"  seerr: {server['name']} leaves the first search to arr-recovery")

    settings = call("POST", f"{base}/settings/main", {"applicationUrl": f"https://requests.{env['TS_TAILNET']}"})
    set_env("SEERR_API_KEY", settings["apiKey"])  # for the Homepage widget
    # Approved requests reach arr-recovery at once, so it searches them without waiting for its next
    # scan. Seerr signs the call with its own API key, which arr-recovery has as SEERR_API_KEY.
    if not call("GET", f"{base}/settings/notifications/webhook").get("enabled"):
        payload = {"notification_type": "{{notification_type}}", "media_type": "{{media_type}}",
                   "tvdbId": "{{media_tvdbid}}"}
        call("POST", f"{base}/settings/notifications/webhook", {
            "enabled": True, "embedPoster": False, "types": 4 | 128,  # approved, automatically approved
            "options": {"webhookUrl": "http://arr-recovery:8282/seerr", "authHeader": settings["apiKey"],
                        "jsonPayload": json.dumps(payload)}})  # Seerr encodes it
        print("  seerr: requests go straight to arr-recovery")
    # The household's language (MEDIA_LANGUAGE) for the UI, and its country for "what's popular / streaming where".
    me = call("GET", f"{base}/auth/me")
    call("POST", f"{base}/user/{me['id']}/settings/main", {"locale": lang.locale, "discoverRegion": lang.country})

    if not public["initialized"]:
        call("POST", f"{base}/settings/initialize")
    # Seerr learns what's already in Jellyfin from a library scan.
    call("POST", f"{base}/settings/jellyfin/sync", {"start": True})
    print("Seerr: configured. Log in with your Jellyfin user.")


if __name__ == "__main__":
    main()
