#!/usr/bin/env python3
"""One-time setup of Jellyfin and Navidrome through their APIs.

Idempotent: each part is skipped if that service is already set up. Generated credentials are
written to .env (JELLYFIN_*, NAVIDROME_*). Talks to the containers' own addresses on the Docker
network, not their tailnet names: the host may not resolve those (Tailscale with accept-dns=false
and no /etc/hosts entry yet for a newly enabled app).
"""
import getpass
import os
import hashlib
import json
import re
import runpy
import secrets
import string
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
language = runpy.run_path(str(ROOT / "scripts/language.py"))["language"]
container_ip, amd_gpu = (runpy.run_path(str(ROOT / "scripts/arr-init.py"))[k] for k in ("container_ip", "amd_gpu"))


def load_env():
    env = {}
    for line in ENV_FILE.read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()  # ./homeserver writes '…' around a value with a space
            env[k.strip()] = v[1:-1] if len(v) > 1 and v[0] == v[-1] == "'" else v.strip('"')
    return env


def set_env(key, value):
    lines = ENV_FILE.read_text().splitlines()
    for i, line in reversed(list(enumerate(lines))):  # the last line for a key is the one that counts
        if line.startswith(f"{key}="):
            lines[i] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    ENV_FILE.write_text("\n".join(lines) + "\n")
    ENV_FILE.chmod(0o600)


def password(n=24):
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(n))


def request(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=60) as resp:
        raw = resp.read()
        return json.loads(raw) if raw and resp.headers.get_content_type() == "application/json" else None


def wait_healthy(url):
    for _ in range(60):
        try:
            urllib.request.urlopen(url, timeout=5)
            return
        except (urllib.error.URLError, OSError):
            time.sleep(5)
    sys.exit(f"{url} did not become reachable")


# --- Jellyfin -------------------------------------------------------------------------------

def playback_prefs(lang):
    """Playback preferences: audio in the household's language (MEDIA_LANGUAGE), subtitles in it only when
    the audio isn't, and remember per-series track choices (e.g. Japanese audio for anime). With
    MEDIA_AUDIO=original, the file's own default track plays, with those subtitles. Per
    user: also applied to the viewers that scripts/jellyfin-user.py creates."""
    return {
        "AudioLanguagePreference": lang.iso3 if lang.dubbed else "",
        "SubtitleLanguagePreference": lang.iso3,
        "SubtitleMode": "Smart",
        "PlayDefaultAudioTrack": not lang.dubbed,
        "RememberAudioSelections": True,
        "RememberSubtitleSelections": True,
    }


# What vainfo calls each format Jellyfin can leave to the graphics chip, and the switches for its deeper colours.
CODECS = {"h264": "H264High", "hevc": "HEVCMain", "mpeg2video": "MPEG2Main", "vc1": "VC1Advanced",
          "vp8": "VP8Version0_3", "vp9": "VP9Profile0", "av1": "AV1Profile0"}
DEPTHS = {"EnableDecodingColorDepth10Hevc": ("HEVCMain10",), "EnableDecodingColorDepth10Vp9": ("VP9Profile2",),
          "EnableDecodingColorDepth10HevcRext": ("HEVCMain422_10", "HEVCMain444", "HEVCMain444_10"),
          "EnableDecodingColorDepth12HevcRext": ("HEVCMain12", "HEVCMain422_12", "HEVCMain444_12")}
# For a chip that doesn't answer: what nearly every chip since about 2018 decodes.
COMMON = {"HardwareDecodingCodecs": ["h264", "hevc", "vp9"], "EnableDecodingColorDepth10Hevc": True,
          "EnableDecodingColorDepth10Vp9": True, "EnableDecodingColorDepth10HevcRext": False,
          "EnableDecodingColorDepth12HevcRext": False}


def decodes(device):
    """Jellyfin's settings for the formats this graphics chip decodes, asked of the chip from Jellyfin's
    container. A format it lacks must be off: Jellyfin doesn't fall back to the CPU by itself, so the video
    fails (AV1 on an Intel older than the 11th generation). Nothing when the chip doesn't answer."""
    if not os.path.exists(device):
        return {}
    asked = subprocess.run(["docker", "exec", "jellyfin", "/usr/lib/jellyfin-ffmpeg/vainfo", "--display", "drm",
                            "--device", device], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    can = set(re.findall(r"VAProfile(\w+)\s*:\s*VAEntrypointVLD", asked.stdout))
    if not can:
        return {}
    return {"HardwareDecodingCodecs": [codec for codec, profile in CODECS.items() if profile in can]} | {
        switch: can.issuperset(profiles) for switch, profiles in DEPTHS.items()}


def transcoding(env, drm="/sys/class/drm"):
    """Jellyfin's hardware transcoding settings for the graphics chip in QSV_DEVICE: Quick Sync on Intel,
    VA-API on AMD, both with HDR tone-mapping. Nothing without the device, so Jellyfin converts on the CPU."""
    device = env.get("QSV_DEVICE", "")
    if not os.path.exists(device):
        return {}
    chip = decodes(device)
    if not chip:
        print("Jellyfin: the graphics chip didn't say which formats it decodes, so only the common ones use it. Check\n"
              f"  docker exec jellyfin /usr/lib/jellyfin-ffmpeg/vainfo --display drm --device {device}", file=sys.stderr)
    shared = {
        "VaapiDevice": device,
        "EnableHardwareEncoding": True,
        "EnableTonemapping": True,
        "EnableThrottling": True,
        "EnableSegmentDeletion": True,
    } | (chip or COMMON)
    if amd_gpu(device, drm):
        return shared | {"HardwareAccelerationType": "vaapi"}
    return shared | {
        "HardwareAccelerationType": "qsv",
        "QsvDevice": device,
        "EnableIntelLowPowerH264HwEncoder": True,
        "EnableIntelLowPowerHevcHwEncoder": True,
    }


def beyond_chip(saved, chip):
    """The saved settings that ask the chip for a format it can't decode, put right; chip is what decodes()
    says. A format the owner turned off stays off."""
    if saved.get("HardwareAccelerationType") not in ("qsv", "vaapi") or not chip:
        return {}
    codecs = saved.get("HardwareDecodingCodecs") or []
    kept = [codec for codec in codecs if codec in chip["HardwareDecodingCodecs"]]
    return ({"HardwareDecodingCodecs": kept} if kept != codecs else {}) | {
        switch: False for switch in DEPTHS if saved.get(switch) and not chip[switch]}


def moved_chip(saved, wanted):
    """Whether Jellyfin's saved transcoding settings are for another machine's graphics chip, as after
    moving to a new server: its render node isn't here, or it is on Quick Sync and this chip is AMD."""
    kind = saved.get("HardwareAccelerationType")
    if not wanted or kind not in ("qsv", "vaapi"):
        return False
    device = saved.get("QsvDevice" if kind == "qsv" else "VaapiDevice")
    return bool(device and not os.path.exists(device)) or (kind, wanted["HardwareAccelerationType"]) == ("qsv", "vaapi")


def follow_chip(base, env):
    """Point a Jellyfin that is already set up at this machine's graphics chip, if it is still on another's,
    and ask that chip only for what it decodes."""
    if not env.get("JELLYFIN_API_KEY"):
        return
    h = {"Authorization": f'MediaBrowser Token="{env["JELLYFIN_API_KEY"]}"'}
    enc = request("GET", f"{base}/System/Configuration/encoding", headers=h)
    wanted = transcoding(env)
    if moved_chip(enc, wanted):
        request("POST", f"{base}/System/Configuration/encoding", enc | wanted, h)
        print(f"Jellyfin: transcoding now uses this machine's graphics chip ({wanted['HardwareAccelerationType']}).")
    elif fixed := beyond_chip(enc, decodes(env.get("QSV_DEVICE", ""))):
        request("POST", f"{base}/System/Configuration/encoding", enc | fixed, h)
        print("Jellyfin: the formats this machine's graphics chip can't decode now convert on the CPU.")


def jellyfin(env):
    base = f"http://{container_ip('jellyfin')}:8096"
    # Not /health: it answers while the rest of the server still says 503.
    wait_healthy(f"{base}/System/Info/Public")
    wizard_done = request("GET", f"{base}/System/Info/Public")["StartupWizardCompleted"]
    # The API key is saved last: with the account in .env but no key, an earlier run was cut off after the wizard.
    if wizard_done and (env.get("JELLYFIN_API_KEY") or not (env.get("JELLYFIN_USER") and env.get("JELLYFIN_PASSWORD"))):
        print("Jellyfin: already set up, skipping.")
        follow_chip(base, env)
        return

    user = env.get("JELLYFIN_USER") or getpass.getuser()
    pw = env.get("JELLYFIN_PASSWORD") or password()
    lang = language(env)
    # Each library reads the media drive and, once Requests is on, the Real-Debrid symlink library.
    rd = env.get("LIBRARY_DIR")
    libraries = [(lang.movies, "movies", "movies"), ("Series", "tvshows", "series"), ("Anime", "tvshows", "anime")]
    if env.get("GALEGO_DIR"):  # mounted by a compose.override.yaml
        libraries.append(("Galego", "tvshows", "galego"))
    # Without Requests nothing made these yet, and Jellyfin refuses a path that isn't there. Made before the
    # wizard, so a folder that can't be made stops it before anything is set up.
    for folder in ("movies", "series", "anime") if rd else ():
        os.makedirs(f"{rd}/{folder}", exist_ok=True)

    if not wizard_done:
        # Saved first: once the wizard is done, a run that was cut off needs them to finish.
        set_env("JELLYFIN_USER", user)
        set_env("JELLYFIN_PASSWORD", pw)
        request("POST", f"{base}/Startup/Configuration", {
            "ServerName": "homeserver",
            "UICulture": "en-US",
            "MetadataCountryCode": lang.country,
            "PreferredMetadataLanguage": lang.metadata,
        })
        request("GET", f"{base}/Startup/User")
        request("POST", f"{base}/Startup/User", {"Name": user, "Password": pw})
        request("POST", f"{base}/Startup/RemoteAccess", {"EnableRemoteAccess": True})
        request("POST", f"{base}/Startup/Complete")

    client = 'MediaBrowser Client="homeserver-init", Device="script", DeviceId="homeserver-init", Version="1"'
    auth = request("POST", f"{base}/Users/AuthenticateByName", {"Username": user, "Pw": pw},
                   {"Authorization": client})
    h = {"Authorization": f'{client}, Token="{auth["AccessToken"]}"'}
    user_id = auth["User"]["Id"]

    enc = request("GET", f"{base}/System/Configuration/encoding", headers=h)
    enc.update(transcoding(env))
    request("POST", f"{base}/System/Configuration/encoding", enc, h)

    # Libraries (read-only media from the drive).
    options = {
        "PreferredMetadataLanguage": lang.metadata,
        "MetadataCountryCode": lang.country,
        "EnableRealtimeMonitor": True,
        "SubtitleDownloadLanguages": [lang.iso3],
        "SkipSubtitlesIfAudioTrackMatches": True,
    }
    made = {v["Name"] for v in request("GET", f"{base}/Library/VirtualFolders", headers=h)} if wizard_done else set()
    for name, kind, folder in libraries:
        if name in made:
            continue
        # Galego only holds downloaded files (scripts/archive-import.py), never Real-Debrid links.
        paths = [f"/media/{folder}"]
        if rd and folder != "galego":
            paths.append(f"{rd}/{folder}")
        q = urllib.parse.urlencode({"name": name, "collectionType": kind, "paths": paths,
                                    "refreshLibrary": "false"}, doseq=True)
        request("POST", f"{base}/Library/VirtualFolders?{q}", {"LibraryOptions": options}, h)

    ucfg = request("GET", f"{base}/Users/{user_id}", headers=h)["Configuration"]
    ucfg.update(playback_prefs(lang))
    request("POST", f"{base}/Users/Configuration?userId={user_id}", ucfg, h)

    # API key for the Homepage widget.
    request("POST", f"{base}/Auth/Keys?app=homepage", headers=h)
    keys = request("GET", f"{base}/Auth/Keys", headers=h)["Items"]
    set_env("JELLYFIN_API_KEY", next(k["AccessToken"] for k in keys if k["AppName"] == "homepage"))

    request("POST", f"{base}/Library/Refresh", headers=h)
    print(f"Jellyfin: set up (user {user}), library scan started.")


# --- Navidrome ------------------------------------------------------------------------------

def navidrome(env):
    base = f"http://{container_ip('navidrome')}:4533"
    wait_healthy(f"{base}/ping")
    user = env.get("NAVIDROME_USER") or getpass.getuser()
    pw = env.get("NAVIDROME_PASSWORD") or password()
    try:
        request("POST", f"{base}/auth/createAdmin", {"username": user, "password": pw})
    except urllib.error.HTTPError as e:
        # Refused once an admin exists.
        print(f"Navidrome: admin already exists ({e.code}), skipping.")
        return
    salt = secrets.token_hex(8)
    set_env("NAVIDROME_USER", user)
    set_env("NAVIDROME_PASSWORD", pw)
    # Subsonic token auth for the Homepage widget: md5(password + salt).
    set_env("NAVIDROME_SALT", salt)
    set_env("NAVIDROME_TOKEN", hashlib.md5((pw + salt).encode()).hexdigest())
    print(f"Navidrome: admin {user} created.")


# --- Soulbeet -------------------------------------------------------------------------------

def soulbeet(env):
    """Soulbeet starts with an admin whose password is "admin": give it one of its own. People sign in
    with their Navidrome account; this one is for Soulbeet's settings.

    Then have Soulbeet make Navidrome's library for each person's folder. Until its admin asks for
    that, a request is downloaded and filed under /music/<user>, and Navidrome never lists it."""
    base = f"http://{container_ip('soulbeet')}:9765"
    wait_healthy(f"{base}/healthz")

    def post(path, body, cookie=""):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.headers.get("Set-Cookie", "").partition(";")[0], json.loads(r.read() or b"{}")

    pw = env.get("SOULBEET_ADMIN_PASSWORD")
    try:
        cookie, who = post("/api/auth/login", {"username": "admin", "password": "admin"})
    except urllib.error.HTTPError:
        print("Soulbeet: its admin already has a password of its own.")
    else:
        if not who.get("password_change_required"):
            raise SystemExit("Soulbeet: an account named admin has the password admin. Change it in Soulbeet, Settings > Users.")
        pw = password()
        post("/api/users/password", {"current_password": "admin", "password": pw}, cookie)
        set_env("SOULBEET_ADMIN_PASSWORD", pw)
        print("Soulbeet: its admin has a password of its own now (SOULBEET_ADMIN_PASSWORD).")

    user, user_pw = env.get("NAVIDROME_USER"), env.get("NAVIDROME_PASSWORD")
    if not (pw and user and user_pw):
        print("Soulbeet: Navidrome's libraries were not made: that takes SOULBEET_ADMIN_PASSWORD and your "
              "music account (make music-init) in .env.")
        return
    try:
        # A person's folder is made at their first sign-in, and yours tells Soulbeet who Navidrome's admin is.
        post("/api/auth/login", {"username": user, "password": user_pw})
        cookie, _ = post("/api/auth/login", {"username": "admin", "password": pw})
        _, synced = post("/api/admin/navidrome/sync-libraries", {}, cookie)
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Soulbeet: Navidrome's libraries could not be made ({e.code} {e.read()[:200].decode(errors='replace')})")
    print("Soulbeet: Navidrome has a library for " + ", ".join(entry["username"] for entry in synced.get("entries") or []) + ".")


if __name__ == "__main__":
    # make media-init sets up Jellyfin, make music-init (media-init.py navidrome) Navidrome,
    # make music-requests-init (media-init.py soulbeet) Soulbeet.
    {"jellyfin": jellyfin, "navidrome": navidrome, "soulbeet": soulbeet}[sys.argv[1] if len(sys.argv) > 1 else "jellyfin"](load_env())
