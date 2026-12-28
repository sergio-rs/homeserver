"""How friends ask for access, and how you answer. One program, two containers (stacks/friends):

ROLE=join   https://join.<tailnet>, the only page of this server on the open internet (Tailscale Funnel).
            An invite link opens a form; later the same link tells the friend how it went, with the steps
            and the passwords. Without a valid link there is nothing to see.
ROLE=admin  https://friends.<tailnet>, inside the tailnet and only for FRIENDS_OWNER: make invite links,
            approve all or part of what was asked, change it later or take it away.

Neither holds an app's key or can reach another app: they only leave files in DATA, and scripts/friends.py,
on the host, makes the accounts. An invite's code is known to you, your friend and the host alone. It
travels after the # of the link, which no proxy sees or logs; files are named after its hash, and what the
friend gets is locked with it, so the public container can't read it until the friend opens the link.

    links/<id>.json      admin   the code and who it is for; not in the public container
    invites/<id>.json    admin   that there is one, and since when
    requests/<id>.json   join    what the friend filled in: the host trusts none of it
    decisions/<id>.json  admin   the services you allow (an empty list: none)
    people/<id>.json     host    where each one stands, for the admin page; never a password
    results/<id>.json    host    where it stands, and the locked steps and passwords
    setup.json, in people and results: the services that aren't offered
"""
import hashlib
import hmac
import html
import http.server
import json
import os
import re
import secrets
import stat
import time
import urllib.parse
from pathlib import Path

ROLE = os.environ.get("ROLE", "join")
PORT = int(os.environ.get("PORT", "8080"))
DATA = Path(os.environ.get("DATA", "/data"))
TAILNET = os.environ.get("TS_TAILNET", "")
NAME = os.environ.get("FRIENDS_NAME") or "Homeserver"
SPANISH = os.environ.get("MEDIA_LANGUAGE", "").startswith("es")
OWNER = os.environ.get("FRIENDS_OWNER", "").strip().lower()
MAX_BODY = 4 << 10
MAX_FILE = 64 << 10
INVITE_DAYS = 14
CODE = r"[A-Za-z0-9_-]{22}"
ID = r"[0-9a-f]{32}"
USER = r"[A-Za-z0-9][A-Za-z0-9._-]{2,19}"
SERVICES = ("films", "requests", "books")

EN = {
    "films": "Films and series", "requests": "Ask for new titles", "books": "Books and manga",
    "films_app": "Jellyfin", "requests_app": "Seerr", "books_app": "Kavita",
    "requests_hint": "Needs films and series: it's the same account",
    "lead": "Choose what you'd like. Your request is answered by a person, and this same page tells you when.",
    "user": "The user name you want", "user_hint": "3 to 20 letters or numbers, no spaces or accents",
    "what": "What you'd like", "send": "Ask for access", "bad_user": "That user name can't be used: 3 to 20 letters or numbers, no spaces or accents.",
    "bad_what": "Choose at least one thing.",
    "waiting": "Request sent", "waiting_text": "Keep this link. Open it again later: the steps to get in will be here.",
    "working": "Getting your access ready. Reload this page in a minute.",
    "no": "This request wasn't accepted.", "gone": "This access is no longer active.",
    "ready": "You're in", "step1": "Install Tailscale and sign in",
    "step1_text": "It's the private network everything goes through. It's free: create your own account, with Google or Apple for example.",
    "step2": "Accept the invites", "step2_text": "Open each one on a device where you're signed in to Tailscale. If Tailscale asks you some questions first, answer them, come back here and press Accept again.",
    "step3": "Open and sign in", "step3_text": "Tailscale has to be on while you use them.",
    "accept": "Accept", "open": "Open", "your_user": "User", "password": "Password", "same": "the same as for films and series",
    "show": "Show my passwords", "show_text": "Save them: they disappear from here after a week.",
    "expired": "Not shown any more. Ask the person who invited you for a new one.",
    "a_films": "On a phone or TV, use the Jellyfin app with this address.",
    "a_requests": "Choose “Use your Jellyfin account”.", "a_books": "It works in the browser.",
    "nothing": "There's nothing here", "nothing_text": "Check that the link is complete, or ask for a new one.",
    "title_admin": "Friends", "new": "Invite someone", "who": "Who is it for?", "make": "Make a link", "copy": "Copy", "copied": "Copied", "share": "Send",
    "pending": "Waiting for you", "approve": "Approve", "decline": "Decline", "sent": "Links not used yet", "valid": "valid until", "cancel": "Cancel",
    "friends": "Have access", "save": "Save", "remove": "Remove access", "sure": "Their accounts are deleted, with what they had watched and read.", "yes_remove": "Yes, remove",
    "doing": "Being done, about a minute", "failed": "Didn't work", "retry": "Try again", "as": "user", "none": "Nobody yet.",
    "loading": "Opening your invite…", "script": "This page needs JavaScript.", "error": "Something went wrong. Try again.",
    "not_you": "This page isn't yours", "not_you_text": "You're here as {}. If this server is yours, save that name on it with ./homeserver env set FRIENDS_OWNER - and run ./homeserver up.", "nobody": "nobody Tailscale knows",
    "setup": "Before the first friend", "setup_text": "A service is offered once it has its Tailscale invite link (docs/runbook.md, “Friends”). None of these has one:",
}
ES = {
    "films": "Películas y series", "requests": "Pedir títulos nuevos", "books": "Libros y manga",
    "films_app": "Jellyfin", "requests_app": "Seerr", "books_app": "Kavita",
    "requests_hint": "Necesita películas y series: es la misma cuenta",
    "lead": "Elige lo que te interesa. Tu solicitud la responde una persona, y esta misma página te dirá cuándo.",
    "user": "El nombre de usuario que quieres", "user_hint": "De 3 a 20 letras o números, sin espacios ni acentos",
    "what": "Lo que te interesa", "send": "Pedir acceso", "bad_user": "Ese nombre de usuario no vale: de 3 a 20 letras o números, sin espacios ni acentos.",
    "bad_what": "Elige al menos una cosa.",
    "waiting": "Solicitud enviada", "waiting_text": "Guarda este enlace y ábrelo más tarde: aquí tendrás los pasos para entrar.",
    "working": "Preparando tu acceso. Recarga la página en un minuto.",
    "no": "Esta solicitud no se ha aceptado.", "gone": "Este acceso ya no está activo.",
    "ready": "Ya puedes entrar", "step1": "Instala Tailscale e inicia sesión",
    "step1_text": "Es la red privada por la que va todo. Es gratis: crea tu propia cuenta, por ejemplo con Google o Apple.",
    "step2": "Acepta las invitaciones", "step2_text": "Abre cada una en un dispositivo donde hayas iniciado sesión en Tailscale. Si antes te hace unas preguntas, respóndelas, vuelve aquí y pulsa Aceptar otra vez.",
    "step3": "Abre y entra", "step3_text": "Tailscale tiene que estar activado mientras los usas.",
    "accept": "Aceptar", "open": "Abrir", "your_user": "Usuario", "password": "Contraseña", "same": "la misma que en películas y series",
    "show": "Ver mis contraseñas", "show_text": "Guárdalas: desaparecen de aquí en una semana.",
    "expired": "Ya no se muestra. Pide una nueva a quien te invitó.",
    "a_films": "En el móvil o la tele, usa la app de Jellyfin con esta dirección.",
    "a_requests": "Elige «Usa tu cuenta de Jellyfin».", "a_books": "Funciona en el navegador.",
    "nothing": "Aquí no hay nada", "nothing_text": "Comprueba que el enlace está completo o pide uno nuevo.",
    "title_admin": "Amigos", "new": "Invitar a alguien", "who": "¿Para quién es?", "make": "Crear enlace", "copy": "Copiar", "copied": "Copiado", "share": "Enviar",
    "pending": "Esperan tu respuesta", "approve": "Aprobar", "decline": "Rechazar", "sent": "Enlaces sin usar", "valid": "vale hasta el", "cancel": "Anular",
    "friends": "Tienen acceso", "save": "Guardar", "remove": "Quitar el acceso", "sure": "Se borran sus cuentas, con lo que habían visto y leído.", "yes_remove": "Sí, quitarlo",
    "doing": "En marcha, tarda un minuto", "failed": "No ha funcionado", "retry": "Reintentar", "as": "usuario", "none": "Nadie todavía.",
    "loading": "Abriendo tu invitación…", "script": "Esta página necesita JavaScript.", "error": "Algo ha fallado. Prueba otra vez.",
    "not_you": "Esta página no es tuya", "not_you_text": "Has entrado como {}. Si este servidor es tuyo, guarda ese nombre en él con ./homeserver env set FRIENDS_OWNER - y ejecuta ./homeserver up.", "nobody": "alguien que Tailscale no conoce",
    "setup": "Antes del primer amigo", "setup_text": "Un servicio se ofrece cuando tiene su enlace de invitación de Tailscale (docs/runbook.md, «Friends»). Ninguno de estos lo tiene:",
}
T = ES if SPANISH else EN
ADDRESS = {"films": "jellyfin", "requests": "requests", "books": "kavita"}
e = html.escape

STYLE = """:root{color-scheme:dark;--bg:#0a0a0a;--fg:#ededed;--muted:#a1a1a1;--card:#171717;--ring:rgb(255 255 255/.1);--mint:#00d492;--red:#ff6467}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,sans-serif;-webkit-tap-highlight-color:transparent}
main{display:flex;flex-direction:column;gap:1.25rem;max-width:30rem;margin:0 auto;padding:2.5rem 1.25rem}
h1{margin:0;font-size:1.5rem;font-weight:600;letter-spacing:-.02em}
h2{margin:.75rem 0 0;font-size:1rem;font-weight:600}
p{margin:0;text-wrap:pretty;overflow-wrap:anywhere}.muted,small{color:var(--muted);font-size:.875rem}
.card,form.card{display:flex;flex-direction:column;gap:.875rem;padding:1rem;border-radius:.875rem;background:var(--card);box-shadow:inset 0 0 0 1px var(--ring)}
form{display:flex;flex-direction:column;gap:1rem;margin:0}
label.field{display:flex;flex-direction:column;gap:.375rem}
input[type=text]{height:3rem;padding:0 .875rem;border:0;border-radius:.75rem;background:var(--card);color:var(--fg);font:inherit;box-shadow:inset 0 0 0 1px var(--ring);outline:0;width:100%}
.card input[type=text]{background:var(--bg)}
fieldset{display:flex;flex-direction:column;gap:.75rem;margin:0;padding:0;border:0}legend{padding:0;margin:0 0 .375rem}
label.pick{display:flex;gap:.75rem;align-items:flex-start;min-height:1.75rem}
label.pick span{display:flex;flex-direction:column}
input[type=checkbox]{width:1.25rem;height:1.25rem;margin:.125rem 0 0;accent-color:var(--mint);flex:none}
button,a.button{display:inline-flex;align-items:center;justify-content:center;min-height:2.75rem;padding:0 1rem;border:0;border-radius:.75rem;background:var(--fg);color:var(--bg);font:inherit;font-weight:500;text-decoration:none;cursor:pointer}
button.plain,a.plain{background:transparent;color:var(--fg);box-shadow:inset 0 0 0 1px var(--ring)}
button.danger{background:var(--red);color:#000}
:focus-visible{outline:2px solid var(--fg);outline-offset:2px}
.row{display:flex;gap:.625rem;flex-wrap:wrap}.row>*{flex:1}
.ok{color:var(--mint)}.bad{color:var(--red)}
summary{cursor:pointer;color:var(--muted);font-size:.875rem}details[open] summary{margin-bottom:.75rem}
dl{display:grid;grid-template-columns:auto 1fr;gap:.25rem .875rem;margin:0}dt{color:var(--muted)}dd{margin:0;overflow-wrap:anywhere;user-select:all}
code{font:inherit;user-select:all;overflow-wrap:anywhere}"""
SCRIPT = """function wire() {
for (const b of document.querySelectorAll('[data-copy]')) b.addEventListener('click', async () => {
  await navigator.clipboard.writeText(b.dataset.copy); b.textContent = b.dataset.done; });
for (const b of document.querySelectorAll('[data-share]')) { b.hidden = !navigator.share;
  b.addEventListener('click', () => navigator.share({url: b.dataset.share}).catch(() => {})); }
for (const f of document.querySelectorAll('input[value=films]')) { const r = f.form.querySelector('input[value=requests]'); if (!r) continue;
  r.addEventListener('change', () => { if (r.checked) f.checked = true; });
  f.addEventListener('change', () => { if (!f.checked) r.checked = false; }); }
}
wire();"""
# The code stays after the #, so it is in no address a proxy sees: this sends it in the body.
JOIN = """
const main = document.querySelector('main');
async function ask(form) {
  const body = new URLSearchParams(form ? new FormData(form) : {}); body.set('code', location.hash.slice(1));
  try { const r = await fetch('/', {method: 'POST', body}); const text = await r.text(); if (r.status >= 500 || !text) throw r; main.innerHTML = text; }
  catch { const p = document.createElement('p'); p.className = 'bad'; p.textContent = main.dataset.error; main.append(p); return; }
  wire(); for (const f of main.querySelectorAll('form')) f.addEventListener('submit', e => { e.preventDefault(); ask(f); }); }
if (location.hash.length > 1) { main.textContent = main.dataset.loading; ask(); }
addEventListener('hashchange', () => location.reload());"""


def id_of(code):
    """The name of an invite's files: from it nobody gets back to the code."""
    return hashlib.sha256(b"friends-id:" + code.encode()).hexdigest()[:32] if re.fullmatch(CODE, code) else ""


def keys(code, nonce):
    return [hashlib.sha256(purpose + code.encode() + nonce).digest() for purpose in (b"friends-lock:", b"friends-seal:")]


def seal(code, value):
    """value, locked with an invite's code (128 random bits): SHAKE-256 as the key stream, and an HMAC over
    it. The standard library has no cipher, and the server installs nothing."""
    nonce, data = secrets.token_bytes(16), json.dumps(value).encode()
    lock, sign = keys(code, nonce)
    box = bytes(a ^ b for a, b in zip(data, hashlib.shake_256(lock).digest(len(data))))
    return (nonce + hmac.digest(sign, box, "sha256") + box).hex()


def unseal(code, text):
    raw = bytes.fromhex(text)
    nonce, mark, box = raw[:16], raw[16:48], raw[48:]
    lock, sign = keys(code, nonce)
    if not hmac.compare_digest(mark, hmac.digest(sign, box, "sha256")):
        raise ValueError("not locked with this code")
    return json.loads(bytes(a ^ b for a, b in zip(box, hashlib.shake_256(lock).digest(len(box)))))


def load(path):
    """A small JSON object from a real file, or None: a link, a pipe, something huge or odd is nothing."""
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return None
            raw = file.read(MAX_FILE + 1)
        value = json.loads(raw) if len(raw) <= MAX_FILE else None
    except (OSError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def trusted(path):
    """A file only you or the host write, or None if there is none. One that can't be read is an error, never
    an absence: taking it for one would forget a friend's accounts."""
    try:
        value = json.loads(Path(path).read_text())
    except FileNotFoundError:
        return None
    if not isinstance(value, dict):
        raise ValueError(f"{path} isn't what was written there")
    return value


def asked(value):
    """A friend's request, only if it is exactly one: {"user", "services"}."""
    if not value or not isinstance(value.get("user"), str) or not re.fullmatch(USER, value["user"]) or not isinstance(value.get("services"), list):
        return None
    services = [s for s in SERVICES if s in value["services"]]
    return {"user": value["user"], "services": services} if services and ("requests" not in services or "films" in services) else None


def read(folder, id):
    """One of the files, or None. An id that isn't one never becomes a path."""
    return (load if folder == "requests" else trusted)(DATA / folder / f"{id}.json") if re.fullmatch(ID, id) else None


def write(folder, id, value, new=False):
    """Writes the file whole or not at all. new: fails if there is one already."""
    path, part = DATA / folder / f"{id}.json", DATA / folder / f".{id}.{secrets.token_hex(4)}"
    part.write_text(json.dumps(value))
    try:
        if new:
            os.link(part, path)
        else:
            os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


def ids(folder):
    return sorted(p.stem for p in (DATA / folder).glob("*.json") if re.fullmatch(ID, p.stem))


def picked(fields):
    """The services ticked, in order. Asking for titles is done with the films account, so it needs it."""
    chosen = [s for s in SERVICES if s in fields.get("service", [])]
    return [s for s in chosen if s != "requests" or "films" in chosen]


def valid(invite, now=None):
    return bool(invite) and invite["created"] + INVITE_DAYS * 86400 > (now or time.time())


def page(title, body, nonce):
    script = SCRIPT + (JOIN if ROLE == "join" else "")
    return f"""<!doctype html><html lang="{'es' if SPANISH else 'en'}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<meta name="color-scheme" content="dark"><title>{e(title)}</title><style nonce="{nonce}">{STYLE}</style></head>
<body><main data-loading="{T['loading']}" data-error="{T['error']}">{body}</main><script nonce="{nonce}">{script}</script></body></html>""".encode()


def missing():
    """The services with no Tailscale invite link: they aren't offered."""
    return (trusted(DATA / ("people" if ROLE == "admin" else "results") / "setup.json") or {}).get("missing", [])


def picks(chosen, disabled=(), offered=SERVICES):
    return "".join(f'<label class="pick"><input type="checkbox" name="service" value="{s}"{" checked" if s in chosen else ""}'
                   f'{" disabled" if s in disabled else ""}><span>{T[s]}<small>{T[s + "_app"]}'
                   f'{". " + T["requests_hint"] if s == "requests" else ""}</small></span></label>' for s in offered)


# The friend's page.
def form(user="", chosen=(), error=""):
    wrong = f'<p class="bad" role="alert">{T[error]}</p>' if error else ""
    return f"""<h1>{e(NAME)}</h1><p class="muted">{T['lead']}</p>{wrong}<form method="post">
<label class="field">{T['user']}<input type="text" name="user" value="{e(user)}" required minlength="3" maxlength="20"
autocomplete="off" autocapitalize="none" spellcheck="false"><small>{T['user_hint']}</small></label>
<fieldset><legend>{T['what']}</legend><div class="card">{picks(chosen, offered=[s for s in SERVICES if s not in missing()])}</div></fieldset><button>{T['send']}</button></form>"""


def steps(result, shown):
    accept = "".join(f'<a class="button plain" href="{e(result["invites"][s])}" rel="noreferrer">{T["accept"]}: {T[s + "_app"]}</a>'
                     for s in result["services"])
    use = ""
    for s in result["services"]:
        url = f"https://{ADDRESS[s]}.{TAILNET}"
        password = T["same"] if s == "requests" else (
            result["passwords"].get(s) or T["expired"]) if shown else "••••••••"
        use += (f'<div class="card"><strong>{T[s]}</strong><p class="muted">{T["a_" + s]}</p><dl><dt>{T["your_user"]}</dt><dd>{e(result["user"])}</dd>'
                f'<dt>{T["password"]}</dt><dd>{e(password)}</dd></dl><p class="muted"><code>{e(url)}</code></p><a class="button plain" href="{e(url)}" rel="noreferrer">{T["open"]}</a></div>')
    show = "" if shown or not result["passwords"] else (
        f'<form method="post"><input type="hidden" name="show" value="1"><button>{T["show"]}</button><small>{T["show_text"]}</small></form>')
    return f"""<h1>{T['ready']}</h1><h2>1. {T['step1']}</h2><p class="muted">{T['step1_text']}</p>
<a class="button plain" href="https://tailscale.com/download" rel="noreferrer">Tailscale</a>
<h2>2. {T['step2']}</h2><p class="muted">{T['step2_text']}</p>{accept}
<h2>3. {T['step3']}</h2><p class="muted">{T['step3_text']}</p>{show}{use}"""


def nothing():
    return f"<h1>{T['nothing']}</h1><p class=\"muted\">{T['nothing_text']}</p>"


def join(fields, now=None):
    """(status, body) of the friend's page, for the code that was posted."""
    now = now or time.time()
    code = fields.get("code", [""])[0]
    id = id_of(code)
    invite, result = read("invites", id), read("results", id)
    if not invite:
        return 404, nothing()
    state = (result or {}).get("state") or ("waiting" if asked(read("requests", id)) else "")
    if not state:
        if not valid(invite, now):
            return 404, nothing()
        if "user" not in fields:
            return 200, form()
        user, chosen = fields["user"][0].strip(), [s for s in picked(fields) if s not in missing()]
        error = "bad_user" if not re.fullmatch(USER, user) else "" if chosen else "bad_what"
        if error:
            return 422, form(user[:20], chosen, error)
        try:
            write("requests", id, {"user": user, "services": chosen}, new=True)
        except FileExistsError:
            pass  # sent twice: the first one counts
        state = "waiting"
    if state == "ready":
        given = unseal(code, result["box"])
        given["passwords"] = {s: p for s, p in given["passwords"].items() if given["until"][s] > now}
        return 200, steps(given, "show" in fields)
    if state == "waiting":
        return 200, f"<h1>{T['waiting']}</h1><p class=\"muted\">{T['waiting_text']}</p>"
    return 200, f"<h1>{e(NAME)}</h1><p>{T[{'working': 'working', 'no': 'no'}.get(state, 'gone')]}</p>"


# Your page.
def link(code):
    return f"https://join.{TAILNET}/#{code}"


def button(action, id, text, kind="", extra=""):
    return (f'<form method="post"><input type="hidden" name="id" value="{id}">{extra}'
            f'<button class="{kind}" name="action" value="{action}">{text}</button></form>')


def admin(now=None):
    lacking = missing()
    waiting, friends, unused = "", "", ""
    for id in ids("links"):
        invite, person = read("links", id), read("people", id)
        if not invite:
            continue
        who = f"<strong>{e(invite['label'])}</strong>"
        if not person:
            if valid(invite, now):
                url, until = link(invite["code"]), time.strftime("%d/%m/%Y", time.localtime(invite["created"] + INVITE_DAYS * 86400))
                unused += (f'<div class="card">{who}<code class="muted">{url}</code><small>{T["valid"]} {until}</small><div class="row">'
                           f'<button type="button" data-copy="{url}" data-done="{T["copied"]}">{T["copy"]}</button>'
                           f'<button type="button" data-share="{url}" hidden>{T["share"]}</button>'
                           f'{button("cancel", id, T["cancel"], "plain")}</div></div>')
            continue
        who += f'<span class="muted">{T["as"]} {e(person["user"])}</span>'
        if any((DATA / "decisions" / f"{id}.{end}").exists() for end in ("json", "work")):
            waiting += f'<div class="card">{who}<p class="muted">{T["doing"]}</p></div>'
            continue
        error = f'<p class="bad">{T["failed"]}: {e(person["error"])}</p>' if person.get("error") else ""
        has, state = person["services"], person["state"]
        hidden = f'<input type="hidden" name="id" value="{id}">'
        remove = (f'<details><summary>{T["remove"]}</summary><p class="muted">{T["sure"]}</p><br>'
                  f'{button("none", id, T["yes_remove"], "danger")}</details>')
        if state == "waiting":
            waiting += (f'<form method="post" class="card">{who}{hidden}{picks([s for s in person["asked"] if s not in lacking], lacking)}<div class="row">'
                        f'<button name="action" value="allow">{T["approve"]}</button>'
                        f'<button class="plain" name="action" value="none">{T["decline"]}</button></div></form>')
        elif has or error:
            ticked = person.get("wanted", has) if error else has
            change = (f'<form method="post">{hidden}{picks(ticked, [s for s in lacking if s not in has])}'
                      f'<button class="plain" name="action" value="allow">{T["retry"] if error else T["save"]}</button></form>')
            # A removal that failed is tried again as one: no box says it.
            friends += f'<div class="card">{who}{error}{change if ticked else ""}{remove}</div>'
    setup = (f'<div class="card"><strong>{T["setup"]}</strong><p class="muted">{T["setup_text"]} '
             f'{", ".join(T[s + "_app"] for s in lacking)}</p></div>') if len(lacking) == len(SERVICES) else ""
    return f"""<h1>{T['title_admin']}</h1>{setup}
{f"<h2>{T['pending']}</h2>{waiting}" if waiting else ""}
<h2>{T['new']}</h2><form method="post" class="card"><label class="field">{T['who']}<input type="text" name="label" required maxlength="40"
autocomplete="off"></label><button name="action" value="invite">{T['make']}</button></form>
{f"<h2>{T['sent']}</h2>{unused}" if unused else ""}
<h2>{T['friends']}</h2>{friends or f'<p class="muted">{T["none"]}</p>'}"""


def act(fields, now=None):
    """What a button of your page does. True if it was one."""
    action, id = fields.get("action", [""])[0], fields.get("id", [""])[0]
    if action == "invite":
        label = " ".join(fields.get("label", [""])[0].split())[:40]
        if label:
            code, created = secrets.token_urlsafe(16), int(now or time.time())
            write("links", id_of(code), {"code": code, "label": label, "created": created}, new=True)
            write("invites", id_of(code), {"created": created}, new=True)
        return bool(label)
    if not read("links", id):
        return False
    if not read("people", id):
        if action == "cancel":
            for folder in ("invites", "links"):
                (DATA / folder / f"{id}.json").unlink(missing_ok=True)
        return action == "cancel"
    services = picked(fields) if action == "allow" else []
    if action not in ("allow", "none") or action == "allow" and not services:
        return False  # nothing ticked: to take all away there is a button of its own
    write("decisions", id, {"services": services})
    return True


class Handler(http.server.BaseHTTPRequestHandler):
    server_version, sys_version = "homeserver", ""
    timeout = 10

    def reply(self, status, title="", body="", headers=(), part=""):
        nonce = secrets.token_urlsafe(12)
        data = page(title, body, nonce) if body else part.encode()
        self.send_response(status)
        for name, value in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(data))), ("Cache-Control", "no-store"),
                            ("Referrer-Policy", "same-origin" if ROLE == "admin" else "no-referrer"), ("X-Content-Type-Options", "nosniff"), ("X-Robots-Tag", "noindex"),
                            ("Content-Security-Policy", f"default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; connect-src 'self'; "
                                                        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"), *headers):
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def handle_page(self, fields=None):
        path = self.path.split("?")[0]
        if path == "/healthz":
            return self.reply(204)
        if ROLE == "admin":
            # TSDProxy says who Tailscale knows the visitor as, and drops what a visitor claims to be.
            visitor = self.headers.get("x-tsdproxy-username", "").strip()
            if not OWNER or visitor.lower() != OWNER:
                return self.reply(403, T["not_you"], f"<h1>{T['not_you']}</h1><p class=\"muted\">{e(T['not_you_text'].format(visitor or T['nobody']))}</p>")
            if path != "/":
                return self.reply(404, T["nothing"], nothing())
            if fields is None:
                return self.reply(200, T["title_admin"], admin())
            # Only this page's own buttons: another site open in your browser can't press them.
            if self.headers.get("Origin") != f"https://{self.headers.get('Host')}":
                return self.reply(403, T["failed"], T["failed"])
            act(fields)
            return self.reply(303, headers=[("Location", "/")])
        if path != "/" or fields is None:  # the same for everybody: what the link holds comes in the body
            return self.reply(200 if path == "/" else 404, T["nothing"], nothing() + f"<noscript><p>{T['script']}</p></noscript>")
        try:
            status, body = join(fields)
        except (KeyError, OSError, TypeError, ValueError):
            status, body = 500, ""
        self.reply(status, part=body)

    def do_GET(self):
        self.handle_page()

    do_HEAD = do_GET

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            return self.reply(413, T["failed"], T["failed"])
        self.handle_page(urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8", "replace")))

    def log_message(self, *args):
        pass  # an address holds an invite code


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("", PORT), Handler).serve_forever()
