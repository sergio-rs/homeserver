"""Where you hand the server a playlist link from a phone: https://music-share.<tailnet>.

A form, and a web app manifest whose share target puts the page in Android's Share menu once it
is installed: Share on a playlist in YouTube Music, Spotify or Deezer, and the playlist of that
name in your music follows it (scripts/music-sync.py, which reads the inbox; this page only
writes the link there). Anything that isn't a playlist's link is refused.

With MUSIC_SHARE_SETS=yes it also takes a YouTube video's link, a DJ set to name the tracks of, and
leaves it in the same inbox as <name>.set. Nothing of this server reads those: they are for a
program of your own (docs/runbook.md, "Music requests").

/api/requests gives another app of yours the same as JSON, with the better copies being looked for,
and /api/links, /api/followed and /api/better take its orders (docs/runbook.md, "Music requests from another app").
This page still only writes the inbox: scripts/music-sync.py and scripts/music-upgrade.py do the work.
"""
import hashlib
import html
import http.server
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
from pathlib import Path

PORT = int(os.environ.get("PORT", "8080"))
DATA = Path(os.environ.get("DATA", "/data"))
MAX_BODY = 64 << 10
# Orders that can wait at once: the scripts take them in minutes.
MAX_WAITING = 50
ORDERS = threading.Lock()
STATES = ("downloading", "queued", "none", "unsearched", "wrong", "unfiled")
SETS = os.environ.get("MUSIC_SHARE_SETS") == "yes"
SPANISH = os.environ.get("MEDIA_LANGUAGE", "").startswith("es")
NAME = "Compartir música" if SPANISH else "Music share"
TEXT = {
    "intro": ("Pega el enlace de una lista de YouTube Music, Spotify o Deezer, o compártela desde su app con "
              "«Compartir». Lo que añadas a la lista se descarga solo a tu música.") if SPANISH else
             ("Paste the link of a playlist on YouTube Music, Spotify or Deezer, or share it from its app. "
              "What you add to the list downloads to your music by itself."),
    "sets": ("El enlace de un vídeo de YouTube se toma como un set: recibes la lista de sus temas." if SPANISH else
             "A YouTube video's link is taken as a DJ set: you get the list of its tracks."),
    "label": ("Enlace de la lista o del set" if SPANISH else "Playlist or set link") if SETS else
             ("Enlace de la lista" if SPANISH else "Playlist link"),
    "button": "Seguir" if SPANISH else "Follow",
    "sending": "Enviando…" if SPANISH else "Sending…",
    "ok": ("Recibido. El móvil te avisa en cuanto la lista se sigue." if SPANISH else
           "Received. Your phone hears as soon as the list is followed."),
    "set": ("Recibido. El móvil te avisa con los temas del set en unos minutos." if SPANISH else
            "Received. Your phone gets the set's tracks in a few minutes."),
    "bad": ("Eso no es el enlace de una lista. Una lista privada no vale: hazla pública o no listada."
            if SPANISH else
            "That isn't a playlist's link. A private list doesn't work either: make it public or unlisted."),
    "followed": "Listas que sigues" if SPANISH else "Lists you follow",
    "tracks": "temas" if SPANISH else "tracks",
    "coming": "descargando" if SPANISH else "downloading",
}
HERE = Path(__file__).resolve().parent
STATIC = {"/favicon.svg": "image/svg+xml", "/geist.woff2": "font/woff2", "/icon-192.png": "image/png",
          "/icon-512.png": "image/png", "/icon-maskable-192.png": "image/png", "/icon-maskable-512.png": "image/png"}
BACKGROUND = "#0a0a0a"

MANIFEST = json.dumps({
    "name": NAME, "short_name": NAME, "start_url": "/", "display": "standalone",
    "background_color": BACKGROUND, "theme_color": BACKGROUND,
    "icons": [{"src": f"/icon{kind}-{s}.png", "sizes": f"{s}x{s}", "type": "image/png", "purpose": purpose}
              for kind, purpose in (("", "any"), ("-maskable", "maskable")) for s in (192, 512)],
    # Apps put the link in `text` (YouTube Music, Spotify) or in `url`.
    "share_target": {"action": "/share", "method": "POST", "enctype": "application/x-www-form-urlencoded",
                     "params": {"title": "title", "text": "text", "url": "url"}},
}).encode()
WORKER = b"self.addEventListener('fetch', () => {});\n"

STYLE = """@font-face{font-family:Geist;src:url(/geist.woff2) format("woff2");font-weight:100 900;font-display:swap}
:root{color-scheme:dark;--bg:#0a0a0a;--fg:#ededed;--muted:#a1a1a1;--card:#171717;--ring:rgb(255 255 255/.1);
--mint:#00d492;--red:#ff6467;--ease:cubic-bezier(.23,1,.32,1)}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 Geist,system-ui,sans-serif;
-webkit-font-smoothing:antialiased;-webkit-tap-highlight-color:transparent}
main{display:flex;flex-direction:column;gap:1.25rem;max-width:28rem;min-height:100dvh;margin:0 auto;
padding:calc(env(safe-area-inset-top) + 2.5rem) 1.25rem calc(env(safe-area-inset-bottom) + 1.5rem)}
header{display:flex;align-items:center;gap:.75rem}
h1{margin:0;font-size:1.375rem;font-weight:600;letter-spacing:-.025em}
h2{margin:.5rem 0 0;color:var(--muted);font-size:.875rem;font-weight:500}
.lead{margin:0;color:var(--muted);text-wrap:pretty}
.card{border-radius:.875rem;background:var(--card);box-shadow:inset 0 0 0 1px var(--ring)}
.status{display:flex;gap:.75rem;margin:0;padding:.875rem 1rem;animation:in .2s var(--ease)}
.status svg{flex:none;margin-top:.125rem;color:var(--mint)}
.status.bad svg{color:var(--red)}
form{display:flex;flex-direction:column;gap:.75rem}
label{display:flex;flex-direction:column;gap:.375rem;color:var(--muted);font-size:.875rem}
input{height:3.25rem;padding:0 1rem;border:0;border-radius:.875rem;background:var(--card);color:var(--fg);font:inherit;
box-shadow:inset 0 0 0 1px var(--ring);outline:0;transition:box-shadow .15s}
input:focus-visible{box-shadow:inset 0 0 0 2px var(--fg)}
button{height:3.25rem;border:0;border-radius:.875rem;background:var(--fg);color:var(--bg);font:inherit;font-weight:500;
transition:transform .16s var(--ease),opacity .15s}
button:active{transform:scale(.97)}
button:disabled{opacity:.35}
ul{margin:0;padding:0;list-style:none}
li{display:flex;flex-direction:column;padding:.75rem 1rem}
li+li{box-shadow:inset 0 1px 0 var(--ring)}
li strong{font-weight:500;overflow-wrap:anywhere}
li span{color:var(--muted);font-size:.875rem;font-variant-numeric:tabular-nums}
@keyframes in{from{opacity:0;transform:translateY(-4px)}}
@media (prefers-reduced-motion:reduce){.status{animation:none}button:active{transform:none}}"""

SCRIPT = """const form = document.querySelector('form'), button = form.querySelector('button');
form.addEventListener('submit', () => { button.disabled = true; button.textContent = button.dataset.sending; });
navigator.serviceWorker && navigator.serviceWorker.register('/sw.js');"""

ICON = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{}</svg>'
OK = ICON.format('<circle cx="12" cy="12" r="9"/><path d="m8.5 12 2.5 2.5 4.5-5"/>')
NOTES = {"ok": OK, "set": OK,
         "bad": ICON.format('<circle cx="12" cy="12" r="9"/><path d="M12 8v4.5M12 16h.01"/>')}


def playlist(text):
    """The playlist link in what was shared, as scripts/music-sync.py keeps it (without what the
    app added to tell who shared it), or None."""
    for found in re.findall(r"https://[^\s<>\"']+", text):
        url = urllib.parse.urlsplit(found)
        host = (url.hostname or "").removeprefix("www.")
        if host in ("music.youtube.com", "youtube.com"):
            lists = urllib.parse.parse_qs(url.query).get("list")
            if url.path == "/playlist" and lists and re.fullmatch(r"[\w-]+", lists[0]):
                return f"https://music.youtube.com/playlist?list={lists[0]}"
        elif host in ("open.spotify.com", "deezer.com") and re.fullmatch(r"(/[\w-]+)*/playlist/\w+", url.path):
            return f"https://{url.hostname}{url.path}"
    return None


def video(text):
    """The YouTube video link in what was shared, without what the app added, or None."""
    for found in re.findall(r"https://[^\s<>\"']+", text):
        url = urllib.parse.urlsplit(found)
        host = (url.hostname or "").removeprefix("www.").removeprefix("m.")
        ids = [url.path[1:]] if host == "youtu.be" else urllib.parse.parse_qs(url.query).get("v") if (
            host in ("music.youtube.com", "youtube.com") and url.path == "/watch") else None
        if ids and re.fullmatch(r"[\w-]{6,20}", ids[0]):
            return f"https://www.youtube.com/watch?v={ids[0]}"
    return None


def save(link, data=None, kind="url"):
    """Writes one link into the inbox under a name of its own, whole or not at all."""
    inbox = (data or DATA) / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    name = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
    tmp = inbox / (name + ".part")
    tmp.write_text(link + "\n")
    tmp.rename(inbox / f"{name}.{kind}")
    return name


def read(name, otherwise=None):
    """One of the files the scripts leave."""
    try:
        return json.loads((DATA / name).read_text())
    except (OSError, ValueError):
        return otherwise


def waiting(kind):
    """[(what it says, when)] of the inbox's files of that kind."""
    found = []
    for file in sorted((DATA / "inbox").glob(f"*.{kind}")):
        try:
            found.append((file.read_text().strip(), int(file.stat().st_mtime)))
        except (OSError, ValueError):  # taken meanwhile, or not text
            pass
    return found


def ordered(kind):
    """{song id: what was asked for it} of the orders nobody did yet; of a list, {its url: "unfollow"} and
    {(its url, song id): "search"}."""
    found = {}
    for text, _ in waiting(kind):
        try:
            order = json.loads(text)
            target = order["id"] if kind == "better" else (order["url"], order["id"]) if order["do"] == "search" else order["url"]
            found[target] = order["do"]
        except (ValueError, KeyError, TypeError):  # not one of this page's: the script drops it
            pass
    return found


def missed_id(link, track):
    """The same as in scripts/music-sync.py."""
    return hashlib.sha256(f"{link['url']}|{track['artist']}|{track['title']}|{track.get('duration_s')}".encode()).hexdigest()[:12]


def pending(orders, target):
    return {"pending": orders[target]} if target in orders else {}


def missing(link, orders):
    """The link's tracks that never arrived. Until its playlist is made there is nowhere to put one."""
    return [{"id": missed_id(link, track), "artist": track["artist"], "title": track["title"], "at": track["at"],
             "can": ["search"] if link.get("playlist") else [], **pending(orders, (link["url"], missed_id(link, track)))}
            for track in link.get("missed") or []]


def requests():
    """What /api/requests answers."""
    # The inbox first: a script writes what it did before it takes the order away, so nothing is seen in neither.
    orders, lists, coming = ordered("better"), ordered("followed"), waiting("url")
    links, last, better = read("links.json"), read("pass.json"), read("better.json")
    songs = [{**song, **pending(orders, song["id"])} for song in better["songs"]] if better else []
    return {
        "version": 1,
        "checked": {"followed": last and {"at": last["at"], "ok": last["ok"]},
                    "better": better and {"at": better["at"], "ok": better["ok"]}},
        "followed": links and [{
            "name": link["name"], "url": link["url"], "playlist": link.get("playlist"), "tracks": len(link.get("seen") or []),
            "coming": [{"artist": track["artist"], "title": track["title"], "since": int(track["since"])}
                       for track in link.get("waiting") or [] if "format" not in track],
            "missing": missing(link, lists), "can": ["unfollow"], **pending(lists, link["url"])} for link in links],
        "inbox": {"waiting": [{"url": url, "at": at} for url, at in coming],
                  "refused": last["refused"] if last else []},
        "better": better and {"counts": {state: sum(song["state"] == state for song in songs) for state in STATES},
                              "songs": songs, "swapped": better["swapped"]},
    }


def order(path, body):
    """Takes one order from another app into the inbox: (status, the reason as a code)."""
    if path == "/api/links":
        if not isinstance(body.get("url"), str):
            return 400, "request"
        link = playlist(body["url"])
        if not link:
            return 400, "link"
        if any(link == url for url, _ in waiting("url")) or any(link == other["url"] for other in read("links.json", [])):
            return 409, "followed"
        text, kind = link, "url"
    elif path == "/api/followed":
        url, act, id = body.get("url"), body.get("do"), body.get("id")
        if not isinstance(url, str) or act not in ("unfollow", "search") or (act == "search" and not isinstance(id, str)):
            return 400, "request"
        orders = ordered("followed")
        link = next((link for link in read("links.json", []) if link["url"] == url), None)
        if not link:
            return 404, "list"
        if act == "search":
            song = next((song for song in missing(link, orders) if song["id"] == id), None)
            if not song:
                return 404, "song"
            if not song["can"] or "pending" in song:
                return 409, "busy"
        if url in orders:
            return 409, "busy"
        text, kind = json.dumps({"url": url, "do": act, **({"id": id} if act == "search" else {})}), "followed"
    else:
        id, act = body.get("id"), body.get("do")
        if not isinstance(id, str) or act not in ("forget", "search"):
            return 400, "request"
        song = next((song for song in (read("better.json") or {"songs": []})["songs"] if song["id"] == id), None)
        if not song:
            return 404, "song"
        if act not in song["can"] or "pending" in song or id in ordered("better"):
            return 409, "busy"
        text, kind = json.dumps({"id": id, "do": act}), "better"
    try:
        if sum(1 for _ in (DATA / "inbox").glob("*")) >= MAX_WAITING:
            return 503, "full"
        print("saved", save(text, kind=kind), text, flush=True)
    except OSError as error:
        print(f"the inbox can't be written: {error}", flush=True)
        return 503, "inbox"
    return 204, None


def followed():
    """The lists scripts/music-sync.py follows, as rows of the page."""
    rows = ""
    for link in read("links.json", []):
        coming = sum("format" not in track for track in link.get("waiting") or [])
        count = f"{len(link.get('seen') or [])} {TEXT['tracks']}" + (f" · {coming} {TEXT['coming']}" if coming else "")
        rows += f"<li><strong>{html.escape(str(link.get('name', '')))}</strong><span>{count}</span></li>"
    return f"<h2>{TEXT['followed']}</h2><ul class=\"card\">{rows}</ul>" if rows else ""


def page(note=""):
    status = f'<p class="status card {note}" role="status">{NOTES[note]}<span>{TEXT[note]}</span></p>' if note else ""
    return f"""<!doctype html><html lang="{'es' if SPANISH else 'en'}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"><title>{NAME}</title>
<link rel="manifest" href="/manifest.webmanifest"><link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="preload" href="/geist.woff2" as="font" type="font/woff2" crossorigin>
<meta name="theme-color" content="{BACKGROUND}"><meta name="color-scheme" content="dark"><style>{STYLE}</style></head>
<body><main><header><img src="/favicon.svg" width="40" height="40" alt=""><h1>{NAME}</h1></header>
<p class="lead">{TEXT['intro']}{' ' + TEXT['sets'] if SETS else ''}</p>{status}
<form method="post" action="/share">
<label>{TEXT['label']}<input type="url" name="url" inputmode="url" autocomplete="off" required
placeholder="https://music.youtube.com/playlist?list=…"></label>
<button data-sending="{TEXT['sending']}">{TEXT['button']}</button></form>{followed()}</main>
<script>{SCRIPT}</script></body></html>""".encode()


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def reply(self, status, body=b"", content_type="text/html; charset=utf-8", cache=False, tag=None):
        self.send_response(status)
        if status not in (204, 304):
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
        if cache:
            self.send_header("Cache-Control", "max-age=86400")
        if tag:
            self.send_header("Cache-Control", "no-cache")
            self.send_header("ETag", tag)
        self.end_headers()
        self.wfile.write(body)

    def api(self, path):
        """An order from another app. The origin and the type keep out a page somebody else made."""
        def refuse(status, code):
            self.close_connection = True  # the body may not have been read
            self.reply(status, json.dumps({"error": code}).encode(), "application/json")
        if (urllib.parse.urlsplit(self.headers.get("Origin", "")).netloc != self.headers.get("Host")
                or self.headers.get_content_type() != "application/json"):
            return refuse(403, "origin")
        length = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"[0-9]{1,9}", length):
            return refuse(400, "request")
        if int(length) > MAX_BODY:
            return refuse(413, "request")
        try:
            body = json.loads(self.rfile.read(int(length)))
        except (ValueError, RecursionError):
            body = None
        if not isinstance(body, dict):
            return refuse(400, "request")
        with ORDERS:
            status, code = order(path, body)
        return refuse(status, code) if code else self.reply(status)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            query = self.path.partition("?")[2]
            return self.reply(200, page(query if query in NOTES else ""))
        if path == "/api/requests":
            body = json.dumps(requests()).encode()
            tag = f'"{hashlib.sha256(body).hexdigest()[:20]}"'
            same = self.headers.get("If-None-Match") == tag
            return self.reply(304 if same else 200, b"" if same else body, "application/json", tag=tag)
        if path == "/manifest.webmanifest":
            return self.reply(200, MANIFEST, "application/manifest+json")
        if path == "/sw.js":
            return self.reply(200, WORKER, "text/javascript")
        if path in STATIC:
            return self.reply(200, (HERE / path[1:]).read_bytes(), STATIC[path], cache=True)
        self.reply(404, b"not found", "text/plain")

    def do_POST(self):
        if self.path in ("/api/links", "/api/followed", "/api/better"):
            return self.api(self.path)
        if self.path.split("?")[0] != "/share":
            return self.reply(404, b"not found", "text/plain")
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self.reply(413, b"too big", "text/plain")
        fields = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
        shared = " ".join(value for name in ("url", "text", "title") for value in fields.get(name, []))
        link, kind = playlist(shared), "url"
        if not link and SETS:
            link, kind = video(shared), "set"
        if link:
            print("saved", save(link, kind=kind), link, flush=True)
        self.send_response(303)
        self.send_header("Location", "/?bad" if not link else "/?set" if kind == "set" else "/?ok")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("", PORT), Handler).serve_forever()
