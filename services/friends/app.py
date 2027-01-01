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
import threading
import time
import urllib.parse
from pathlib import Path

ROLE = os.environ.get("ROLE", "join")
PORT = int(os.environ.get("PORT", "8080"))
DATA = Path(os.environ.get("DATA", "/data"))
TAILNET = os.environ.get("TS_TAILNET", "")
NAME = os.environ.get("FRIENDS_NAME") or "Homeserver"
TEXT = os.environ.get("FRIENDS_TEXT", "").strip()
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
    "invite": "You have an invitation", "invite_text": "Open it to see what's inside.",
    "lead": "You're invited.",
    "user": "Choose a user name", "user_hint": "3 to 20 letters or numbers, no spaces or accents",
    "send": "Ask for access", "bad_user": "That user name can't be used: 3 to 20 letters or numbers, no spaces or accents.",
    "bad_what": "Choose at least one thing.",
    "waiting": "Request sent", "waiting_text": "Keep this link: the steps to get in will be here.",
    "copy_link": "Copy the link",
    "working": "They said yes", "working_text": "Getting your access ready…",
    "no": "This time it's a no", "no_text": "Your request wasn't accepted.",
    "gone": "This access is closed", "gone_text": "Ask the person who invited you if you want to come back.",
    "ready": "You're in", "step1": "Install Tailscale",
    "step1_text": "It's free. Sign in with Google or Apple, for example.",
    "step2": "Accept the invitation", "step2_text": "If Tailscale asks you some questions first, answer them and press Accept again.",
    "step2_all": "Accept the invitations", "step2_text_all": "Accept each one. If Tailscale asks you some questions first, answer them and press Accept again.",
    "step3": "Come in", "step3_text": "With Tailscale on.",
    "other_app": "To read in another app", "no_install": "Nothing to install.", "needs_tailscale": "It needs Tailscale: install it, accept the invitation and leave it on.", "accept": "Accept", "open": "Open", "your_user": "User", "password": "Password", "same": "the same as for films and series",
    "get": "Get Tailscale", "copy_password": "Copy the password", "show": "Show my password", "show_text": "It disappears from here after a week.",
    "expired": "Not shown any more. Ask the person who invited you for a new one.",
    "a_films": "On a phone or TV, use the Jellyfin app with this address.",
    "a_requests": "Choose “Use your Jellyfin account”.",
    "nothing": "There's nothing here", "nothing_text": "Check the link, or ask for a new one.",
    "title_admin": "Friends", "new": "Invite someone", "make": "Make a link", "copy": "Copy", "copied": "Copied", "share": "Send",
    "pending": "Waiting for you", "change": "Change what they have", "admin_text": "Send a link to people you know.",
    "approve": "Approve", "decline": "Decline", "sent": "Links not used yet", "valid": "valid until", "cancel": "Cancel",
    "friends": "Have access", "save": "Save", "remove": "Remove access", "sure": "Their accounts are deleted, with what they had watched and read.", "yes_remove": "Yes, remove",
    "doing": "Being done, about a minute", "failed": "Didn't work", "retry": "Try again", "as": "user",
    "loading": "Opening your invite…", "script": "This page needs JavaScript.", "error": "Something went wrong. Try again.",
    "not_you": "This page isn't yours", "not_you_text": "You're here as {}. If this server is yours, save that name on it with ./homeserver env set FRIENDS_OWNER - and run ./homeserver up.", "nobody": "nobody Tailscale knows",
    "setup": "Before the first friend", "setup_text": "A service is offered once it has its Tailscale invite link, or for the books your own page on the internet (docs/runbook.md, “Friends”). None of these has one:",
}
ES = {
    "films": "Películas y series", "requests": "Pedir títulos nuevos", "books": "Libros y manga",
    "films_app": "Jellyfin", "requests_app": "Seerr", "books_app": "Kavita",
    "requests_hint": "Necesita películas y series: es la misma cuenta",
    "invite": "Tienes una invitación", "invite_text": "Ábrela para ver qué hay dentro.",
    "lead": "Te han invitado.",
    "user": "Elige tu nombre de usuario", "user_hint": "De 3 a 20 letras o números, sin espacios ni acentos",
    "send": "Pedir acceso", "bad_user": "Ese nombre de usuario no vale: de 3 a 20 letras o números, sin espacios ni acentos.",
    "bad_what": "Elige al menos una cosa.",
    "waiting": "Solicitud enviada", "waiting_text": "Guarda este enlace: aquí tendrás los pasos para entrar.",
    "copy_link": "Copiar el enlace",
    "working": "Te han dicho que sí", "working_text": "Preparando tu acceso…",
    "no": "Esta vez no ha podido ser", "no_text": "No se ha aceptado tu solicitud.",
    "gone": "Este acceso está cerrado", "gone_text": "Si quieres volver, díselo a quien te invitó.",
    "ready": "Ya puedes entrar", "step1": "Instala Tailscale",
    "step1_text": "Es gratis. Entra, por ejemplo, con Google o Apple.",
    "step2": "Acepta la invitación", "step2_text": "Si Tailscale te hace antes unas preguntas, respóndelas y vuelve a pulsar Aceptar.",
    "step2_all": "Acepta las invitaciones", "step2_text_all": "Acepta cada una. Si Tailscale te hace antes unas preguntas, respóndelas y vuelve a pulsar Aceptar.",
    "step3": "Entra", "step3_text": "Con Tailscale activado.",
    "other_app": "Para leer en otra aplicación", "no_install": "Sin instalar nada.", "needs_tailscale": "Hace falta Tailscale: instálalo, acepta la invitación y déjalo activado.", "accept": "Aceptar", "open": "Abrir", "your_user": "Usuario", "password": "Contraseña", "same": "la misma que en películas y series",
    "get": "Descargar Tailscale", "copy_password": "Copiar la contraseña", "show": "Ver mi contraseña", "show_text": "Desaparece de aquí en una semana.",
    "expired": "Ya no se muestra. Pide una nueva a quien te invitó.",
    "a_films": "En el móvil o la tele, usa la app de Jellyfin con esta dirección.",
    "a_requests": "Elige «Usa tu cuenta de Jellyfin».",
    "nothing": "Aquí no hay nada", "nothing_text": "Comprueba el enlace o pide uno nuevo.",
    "title_admin": "Amigos", "new": "Invitar a alguien", "make": "Crear enlace", "copy": "Copiar", "copied": "Copiado", "share": "Enviar",
    "pending": "Esperan tu respuesta", "change": "Cambiar lo que tiene", "admin_text": "Envía un enlace a gente que conoces.",
    "approve": "Aprobar", "decline": "Rechazar", "sent": "Enlaces sin usar", "valid": "vale hasta el", "cancel": "Anular",
    "friends": "Tienen acceso", "save": "Guardar", "remove": "Quitar el acceso", "sure": "Se borran sus cuentas, con lo que habían visto y leído.", "yes_remove": "Sí, quitarlo",
    "doing": "En marcha, tarda un minuto", "failed": "No ha funcionado", "retry": "Reintentar", "as": "usuario",
    "loading": "Abriendo tu invitación…", "script": "Esta página necesita JavaScript.", "error": "Algo ha fallado. Prueba otra vez.",
    "not_you": "Esta página no es tuya", "not_you_text": "Has entrado como {}. Si este servidor es tuyo, guarda ese nombre en él con ./homeserver env set FRIENDS_OWNER - y ejecuta ./homeserver up.", "nobody": "alguien que Tailscale no conoce",
    "setup": "Antes del primer amigo", "setup_text": "Un servicio se ofrece cuando tiene su enlace de invitación de Tailscale o, en los libros, tu propia página en internet (docs/runbook.md, «Friends»). Ninguno de estos lo tiene:",
}


class Words(threading.local):
    """The words in the language of whoever is asking: every request has a thread of its own."""
    words = ES if SPANISH else EN

    def __getitem__(self, key):
        return self.words[key]

    def speak(self, accept):
        """The language a browser asks for first, of the two there are. A chat's preview asks for none: the server's."""
        best = []
        for place, part in enumerate(re.sub(r"\s", "", accept.lower()).split(",")):
            tag, *extra = part.split(";")
            weight = re.fullmatch(r"q=(0(?:\.\d{0,3})?|1(?:\.0{0,3})?)", extra[0]) if extra else None
            q = float(weight[1]) if weight else 0 if extra else 1
            words = {"es": ES, "en": EN}.get(tag.split("-")[0])
            if words and q:
                best.append((-q, place, words is ES))
        self.words = (ES if min(best)[2] else EN) if best else EN if accept.strip() else type(self).words


T = Words()
ADDRESS = {"films": "jellyfin", "requests": "requests", "books": "kavita"}
e = html.escape
# How it looks: look/, and over it, file by file, a folder of your own if one is mounted at /look (docs/runbook.md, "Its look").
LOOK = {p.name: p for folder in (Path(__file__).parent / "look", Path(os.environ.get("LOOK", "/look"))) for p in sorted(folder.glob("*"))}
SCENE = LOOK["scene.svg"].read_text()
PREVIEW = json.loads(LOOK["preview.json"].read_text())     # what the chat's picture shows, for whoever can't see it
# The tab's icon, a phone's, the picture a chat shows under the link, and a font if there is one. They are the same for everybody.
KINDS = {".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".woff2": "font/woff2"}
PICTURES = {f"/{name}": (KINDS[p.suffix], p.read_bytes()) for name, p in LOOK.items() if p.suffix in KINDS and name != "scene.svg"}
ICONS = {"films": "M4 5h16v14H4zM10 9l5 3-5 3z", "requests": "M12 5v14M5 12h14", "books": "M12 7Q8 4 3 5v13q5-1 9 2 4-3 9-2V5q-5-1-9 2zM12 7v13"}

STYLE = """:root{color-scheme:dark;--bg:#0b1622;--fg:#f2ede2;--muted:#a3b3b8;--card:#132431;--field:#0d1a26;--ring:rgb(255 255 255/.11);--sun:#f7bd5b;--red:#ff8a75}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,sans-serif;-webkit-tap-highlight-color:transparent}
main{display:flex;flex-direction:column;gap:1.25rem;max-width:30rem;margin:0 auto;padding:2.5rem 1.25rem}
h1{margin:0;font:600 2rem/1.15 ui-serif,"Iowan Old Style","Palatino Linotype",Palatino,"Noto Serif",Georgia,serif;letter-spacing:-.01em;text-wrap:balance}
h2{margin:.75rem 0 0;font-size:1rem;font-weight:600}
p{margin:0;text-wrap:pretty;overflow-wrap:anywhere}.muted,small{color:var(--muted);font-size:.9375rem}small{font-size:.875rem}
.card,form.card{display:flex;flex-direction:column;gap:.875rem;padding:min(1rem,4.5vw);border-radius:1rem;background:var(--card);box-shadow:inset 0 0 0 1px var(--ring)}
form{display:flex;flex-direction:column;gap:1.25rem;margin:0}
label.field{display:flex;flex-direction:column;gap:.375rem;font-weight:500}label small{font-weight:400}
input[type=text]{height:3rem;padding:0 .875rem;border:0;border-radius:.75rem;background:var(--field);color:var(--fg);font:inherit;font-weight:400;box-shadow:inset 0 0 0 1px rgb(255 255 255/.24);outline:0;width:100%}
label.pick{display:flex;gap:.75rem;align-items:flex-start;min-height:1.75rem}
label.pick span{display:flex;flex-direction:column}
input[type=checkbox]{width:1.25rem;height:1.25rem;margin:.125rem 0 0;accent-color:var(--sun);flex:none}
button,a.button{display:inline-flex;align-items:center;justify-content:center;min-height:3rem;padding:.5rem min(1.125rem,4vw);border:0;border-radius:.75rem;background:var(--sun);color:#1d1508;font:inherit;font-weight:600;text-align:center;text-decoration:none;cursor:pointer;transition:transform .16s cubic-bezier(.23,1,.32,1),background-color .15s ease}
button.plain,a.plain{background:transparent;color:var(--fg);font-weight:500;box-shadow:inset 0 0 0 1px rgb(255 255 255/.24)}
button.danger{background:var(--red);color:#000}
@media (hover:hover) and (pointer:fine){button:hover,a.button:hover{background:#ffcd78}button.plain:hover,a.plain:hover{background:rgb(255 255 255/.06)}button.danger:hover{background:#ff9d8b}}
:focus-visible{outline:2px solid var(--sun);outline-offset:2px}[tabindex="-1"]{outline:0}
.row{display:flex;gap:.625rem;flex-wrap:wrap}.row>*{flex:1}
.bad{color:var(--red)}
summary{cursor:pointer;color:var(--muted);font-size:.875rem}details[open] summary{margin-bottom:.75rem}
dl{display:grid;grid-template-columns:auto 1fr;gap:.25rem .875rem;margin:0}dt{color:var(--muted)}dd{margin:0;overflow-wrap:anywhere;user-select:all}
code{font:inherit;user-select:all;overflow-wrap:anywhere}
.scene{display:block;width:100%;height:100%}
main:has(.hero){padding-top:0}.hero{position:relative;height:clamp(13rem,38svh,21rem);margin:0 calc(50% - 50vw);-webkit-mask:linear-gradient(#000 82%,transparent);mask:linear-gradient(#000 82%,transparent)}
.steps{display:flex;flex-direction:column;gap:1.75rem;margin:.5rem 0 0;padding:0;list-style:none;counter-reset:step}
.steps>li{position:relative;display:flex;flex-direction:column;gap:.75rem;padding-left:min(2.75rem,13vw);counter-increment:step}
.steps>li::before{content:counter(step);position:absolute;left:0;top:-.125rem;width:1.875rem;height:1.875rem;border-radius:50%;background:rgb(247 189 91/.14);color:var(--sun);font-weight:600;line-height:1.875rem;text-align:center}
.steps h2{margin:0;font-size:1.0625rem}
.hero.low{height:11rem}.hero::after{content:"";position:absolute;inset:0;background:#101a22;opacity:0;transition:opacity .8s ease}.night::after{opacity:.6}
.lit{transition:opacity .8s ease}.night .lit{opacity:0}
.enter>:not(.hero){animation:enter .2s ease backwards}@keyframes enter{from{opacity:0}}
.person{display:flex;gap:.75rem;align-items:center}.person>b{flex:none;width:2.75rem;height:2.75rem;border-radius:50%;background:rgb(247 189 91/.14);color:var(--sun);font:600 1.25rem/2.75rem ui-serif,"Noto Serif",Georgia,serif;text-align:center}
.person span{display:flex;flex-direction:column;min-width:0;overflow-wrap:anywhere}
.chips{display:flex;flex-wrap:wrap;gap:.5rem;align-items:center}.chips span{display:inline-flex;gap:.375rem;align-items:center;padding:.25rem .75rem .25rem .5rem;border-radius:2rem;background:rgb(255 255 255/.07);font-size:.875rem}
.chips svg{width:1.125rem;height:1.125rem;fill:none;stroke:var(--sun);stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
section{display:flex;flex-direction:column;gap:.75rem;margin-top:.5rem}section h2{margin:0}
details form,details .muted,details dl,details a.button{margin-bottom:.75rem}details a.button{width:100%}summary{min-height:1.75rem}
@media (min-width:40rem){.hero:not(.low){height:min(44svh,34rem)}}
@media (min-width:60rem),(min-width:35rem) and (orientation:landscape){
main:has(.hero){max-width:none;margin:0;--side:clamp(1.25rem,4.5vw,4rem);padding:3rem var(--side) 3rem calc(50vw + var(--side));min-height:100svh;justify-content:center}main:has(.hero)>*{width:100%;max-width:28rem}
main>.hero,main>.hero.low,main>.hero:not(.low){position:fixed;inset:0 50vw 0 0;width:auto;max-width:none;height:auto;margin:0;-webkit-mask:linear-gradient(90deg,#000 80%,transparent);mask:linear-gradient(90deg,#000 80%,transparent)}}
@media (max-height:30rem) and (min-width:35rem){main:has(.hero){padding-top:1rem;padding-bottom:1rem;gap:.75rem}main>form{gap:.875rem}h1{font-size:1.75rem}}
@media (prefers-reduced-motion:no-preference){
button:active,a.button:active{transform:scale(.97)}
.enter>:not(.hero){animation:rise .28s cubic-bezier(.23,1,.32,1) backwards}.enter>:nth-child(3){animation-delay:.04s}.enter>:nth-child(n+4){animation-delay:.07s}
.hero:not(.night) .lit{animation:lit 7s ease-in-out 1s infinite}.hero:not(.night) .lit.late{animation-delay:3.5s}
.ship{animation:sail 6s ease-in-out infinite}.book{animation:sail 4s ease-in-out infinite}.book.late{animation-delay:-2.5s}
@keyframes rise{from{opacity:0;transform:translateY(8px)}}@keyframes lit{50%{opacity:.72}}@keyframes sail{50%{transform:translateY(-4px)}}}""" + LOOK["look.css"].read_text()
BAR = re.findall(r"--bg:\s*(#\w+)", STYLE)[-1]     # the browser's own bar goes on from the page
SCRIPT = """function wire() {
for (const b of document.querySelectorAll('[data-copy]')) { const label = b.textContent; let back; b.addEventListener('click', async () => {
  const text = b.dataset.copy || location.href;
  try { await navigator.clipboard.writeText(text); b.textContent = b.dataset.done; clearTimeout(back); back = setTimeout(() => { b.textContent = label; }, 2000); } catch { prompt(label, text); } }); }
for (const i of document.querySelectorAll('input[type=text]')) i.addEventListener('change', () => { i.value = i.value.trim(); });
for (const b of document.querySelectorAll('[data-share]')) { b.hidden = !navigator.share;
  b.addEventListener('click', () => navigator.share({url: b.dataset.share}).catch(() => {})); }
for (const f of document.querySelectorAll('input[value=films]')) { const r = f.form.querySelector('input[value=requests]'); if (!r) continue;
  r.addEventListener('change', () => { if (r.checked) f.checked = true; });
  f.addEventListener('change', () => { if (!f.checked) r.checked = false; }); }
}
wire(); document.addEventListener('touchstart', () => {}, {passive: true});  // iOS shows a press only then"""
# The code stays after the #, so it is in no address a proxy sees: this sends it in the body.
JOIN = """
const main = document.querySelector('main'); let shown, timer, last = 0;
async function ask(form) {
  const turn = ++last, body = new URLSearchParams(form ? new FormData(form) : {}); body.set('code', location.hash.slice(1));
  let text = '';
  try { const r = await fetch('/', {method: 'POST', body}); if ([200, 404, 422].includes(r.status)) text = await r.text(); } catch {}
  if (turn !== last) return;  // a newer one is on its way
  const next = document.createElement('div'); next.innerHTML = text; const drawn = next.querySelector('.hero');
  if (!drawn) text = '';  // not this program's answer
  if (!text) { if (!form && main.querySelector('[data-live]')) return again();
    const p = document.createElement('p'); p.className = 'bad'; p.role = 'alert'; p.textContent = main.dataset.error; main.append(p); return; }
  if (text === shown) return again();
  // The drawing stays, so its lights come on and nothing in it jumps. Only a new page comes in moving, not an error or a password.
  const first = !shown, hero = main.querySelector('.hero'), title = main.querySelector('h1').textContent;
  shown = text; hero.className = drawn.className; drawn.remove();
  main.classList.toggle('enter', next.querySelector('h1').textContent !== title);
  while (hero.nextSibling) hero.nextSibling.remove(); main.append(...next.childNodes);
  wire(); for (const f of main.querySelectorAll('form')) f.addEventListener('submit', e => { e.preventDefault(); ask(f); });
  // A screen reader goes on from the new page's title, or from what was wrong.
  const top = main.querySelector('[role=alert]') || main.querySelector('h1'); top.tabIndex = -1; if (!first) top.focus({preventScroll: !form}); again(); }
// While the answer or the accounts are on their way, it looks again by itself.
function again() { clearTimeout(timer); if (main.querySelector('[data-live]')) timer = setTimeout(() => document.hidden ? again() : ask(), 15000); }
if (location.hash.length > 1) { main.querySelector('h1').textContent = main.dataset.loading; main.querySelector('.muted').textContent = '\\u00a0'; ask(); }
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
    # What a chat shows under the link: that it's an invitation, and nothing about whose.
    preview = (f'<meta property="og:type" content="website"><meta property="og:title" content="{T["invite"]}"><meta property="og:description" content="{T["invite_text"]}">'
               f'<meta property="og:image" content="https://join.{TAILNET}/preview.jpg"><meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">'
               f'<meta property="og:image:alt" content="{e(PREVIEW["es" if T.words is ES else "en"])}"><meta name="twitter:card" content="summary_large_image">') if ROLE == "join" else ""
    return f"""<!doctype html><html lang="{'es' if T.words is ES else 'en'}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<meta name="color-scheme" content="dark"><meta name="theme-color" content="{BAR}"><link rel="icon" type="image/svg+xml" href="/icon.svg"><link rel="apple-touch-icon" href="/icon.png">{preview}<title>{e(title)}</title><style nonce="{nonce}">{STYLE}</style></head>
<body><main data-loading="{T['loading']}" data-error="{T['error']}">{body}</main><script nonce="{nonce}">{script}</script></body></html>""".encode()


def missing():
    """The services with no way in, a Tailscale invite link or your page on the internet: they aren't offered."""
    return (trusted(DATA / ("people" if ROLE == "admin" else "results") / "setup.json") or {}).get("missing", [])


def offered():
    """What a friend can ask for. Asking for titles needs films, so it isn't offered without them."""
    there = [s for s in SERVICES if s not in missing()]
    return [s for s in there if s != "requests" or "films" in there]


def chips(services):
    return "".join(f'<span><svg viewBox="0 0 24 24" aria-hidden="true"><path d="{ICONS[s]}"/></svg>{T[s]}</span>' for s in services)


def shut(lacking, has=()):
    """The boxes that can't be ticked: what you don't offer and they don't have, and asking for titles without films."""
    out = [s for s in lacking if s not in has]
    return [*out, "requests"] if "films" in out and "requests" not in out else out


def picks(chosen, disabled=(), shown=SERVICES):
    return "".join(f'<label class="pick"><input type="checkbox" name="service" value="{s}"{" checked" if s in chosen else ""}'
                   f'{" disabled" if s in disabled else ""}><span>{T[s]}<small>{T[s + "_app"]}'
                   f'{". " + T["requests_hint"] if s == "requests" else ""}</small></span></label>' for s in shown)


# The friend's page.
def scene(title, text="", look=""):
    """The top of every page: the drawing and the title."""
    return f'<div class="hero {look}">{SCENE}</div><h1>{e(title)}</h1>' + (f'<p class="muted">{e(text)}</p>' if text else "")


def form(user="", chosen=(), error=""):
    there = offered()
    if len(there) == 1:  # nothing to choose
        # Your own line says what it is; without one, this does.
        what = ("" if TEXT else f'<div class="chips">{chips(there)}</div>') + f'<input type="hidden" name="service" value="{there[0]}">'
    else:
        what = f'<div class="card" role="group" aria-label="{T["bad_what"]}">{picks(chosen, shown=there)}</div>'
    # The rule for a name shows only to whoever breaks it: from the browser first, then from here.
    return f"""{scene(NAME, TEXT or T['lead'])}<form method="post">{what}
<label class="field">{T['user']}<input type="text" name="user" value="{e(user)}" required minlength="3" maxlength="20" pattern="[A-Za-z0-9][A-Za-z0-9._\\-]*"
title="{T['user_hint']}" autocomplete="off" autocapitalize="none" spellcheck="false"></label>{f'<p class="bad" role="alert">{T[error]}</p>' if error else ""}
<button>{T['send']}</button></form>"""


def steps(result, shown, code):
    """front: your own page over the books (FRIENDS_BOOKS_PAGE). It is what they open, with their code after
    the #, so it can know them without asking you again, and Kavita's address and password go below. With a door
    (FRIENDS_BOOKS_DOOR) it is on the internet: it goes first, and Tailscale's steps are for the rest."""
    services, front = result["services"], result.get("front")
    door = result.get("door")
    inside = [s for s in services if s != "books" or not door]
    many = "_all" if len(inside) > 1 or front and not door else ""
    accept = "".join(f'<a class="button plain" href="{e(result["invites"][s])}" rel="noreferrer">{T["accept"]}{": " + T[s + "_app"] if many else ""}</a>'
                     for s in inside if result["invites"][s])
    if front and not door:
        accept = f'<a class="button plain" href="{e(front["invite"])}" rel="noreferrer">{T["accept"]}: {e(front["machine"].capitalize())}</a>' + accept
    show = "" if shown or not result["passwords"] else (
        f'<form method="post"><input type="hidden" name="show" value="1"><button class="plain">{T["show"]}</button><small>{T["show_text"]}</small></form>')
    get = f'<a class="button plain" href="https://tailscale.com/download" rel="noreferrer">{T["get"]}</a>'
    use = first = ""
    for s in services:
        url = f"https://{ADDRESS[s]}.{TAILNET}"
        about = f'<small><code>{e(url)}</code><br>{T["a_" + s]}</small>' if s != "books" else ""
        known = result["passwords"].get(s) if shown and s != "requests" else None
        password = T["same"] if s == "requests" else known or ("••••••••" if s in result["passwords"] else T["expired"])
        copy = f'<button type="button" class="plain" data-copy="{e(known)}" data-done="{T["copied"]}">{T["copy_password"]}</button>' if known else ""
        kavita = (f'<dl><dt>{T[s + "_app"]}</dt><dd>{e(url)}</dd><dt>{T["your_user"]}</dt><dd>{e(result["user"])}</dd>'
                  f'<dt>{T["password"]}</dt><dd>{e(password)}</dd></dl>{copy}{show if len(services) == 1 else ""}')
        if s == "books" and door:
            invite = result["invites"][s]
            other = (f'<details{" open" if known else ""}><summary>{T["other_app"]}</summary><p class="muted">{T["needs_tailscale"]}</p>{get if not inside else ""}'
                     f'<a class="button plain" href="{e(invite)}" rel="noreferrer">{T["accept"]}</a>{kavita}</details>') if invite else ""
            first = (f'<div class="card">{f"<strong>{T[s]}</strong>" if inside else ""}<small>{T["no_install"]}</small>'
                     f'<a class="button" href="{e(door)}/#{code}" rel="noreferrer">{T["open"]}</a>{other}</div>')
            continue
        if s == "books" and front:
            page_url = f'https://{front["machine"]}.{TAILNET}/#{code}'
            use += (f'<div class="card">{f"<strong>{T[s]}</strong>" if len(services) > 1 else ""}'
                    f'<a class="button" href="{e(page_url)}" rel="noreferrer">{T["open"]} {e(front["machine"].capitalize())}</a>'
                    f'<details{" open" if known else ""}><summary>{T["other_app"]}</summary>{kavita}</details></div>')
            continue
        use += (f'<div class="card">{f"<strong>{T[s]}</strong>" if len(services) > 1 else ""}<dl><dt>{T["your_user"]}</dt><dd>{e(result["user"])}</dd>'
                f'<dt>{T["password"]}</dt><dd>{e(password)}</dd></dl>{copy}{show if len(services) == 1 else ""}'
                f'<a class="button" href="{e(url)}" rel="noreferrer">{T["open"]}</a>{about}</div>')
    if not inside:
        return scene(T["ready"]) + first
    return f"""{scene(T['ready'])}{first}<ol class="steps">
<li><h2>{T['step1']}</h2><p class="muted">{T['step1_text']}</p>{get}</li>
<li><h2>{T['step2' + many]}</h2><p class="muted">{T['step2_text' + many]}</p>{accept}</li>
<li><h2>{T['step3']}</h2><p class="muted">{T['step3_text']}</p>{show if len(services) > 1 else ""}{use}</li></ol>"""


def nothing():
    """The drawing with its lights off, and no name: it's what anybody sees without a link."""
    return scene(T["nothing"], T["nothing_text"], look="night")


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
        if not valid(invite, now) or not offered():
            return 404, nothing()
        if "user" not in fields:
            return 200, form()
        user, chosen = fields["user"][0].strip(), [s for s in picked(fields) if s in offered()]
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
        return 200, steps(given, "show" in fields, code)
    live = "<span data-live hidden></span>"  # the page's script looks again by itself
    if state == "waiting":
        return 200, f"""{scene(T['waiting'], T['waiting_text'])}<button type="button" class="plain" data-copy="" data-done="{T['copied']}">{T['copy_link']}</button>{live}"""
    if state == "working":
        return 200, scene(T["working"], T["working_text"]) + live
    state = state if state == "no" else "gone"
    return 200, scene(T[state], T[state + "_text"])


# Your page.
def link(code):
    return f"https://join.{TAILNET}/#{code}"


def button(action, id, text, kind="", extra=""):
    return (f'<form method="post"><input type="hidden" name="id" value="{id}">{extra}'
            f'<button class="{kind}" name="action" value="{action}">{text}</button></form>')


def admin(now=None):
    lacking = missing()
    waiting, friends, unused = [], [], []
    for id in ids("links"):
        invite, person = read("links", id), read("people", id)
        if not invite:
            continue
        label = invite["label"]
        def who(text):
            return f'<div class="person"><b aria-hidden="true">{e(label[:1].upper())}</b><span><strong>{e(label)}</strong><small>{e(text)}</small></span></div>'
        if not person:
            if valid(invite, now):
                url, until = link(invite["code"]), time.strftime("%d/%m/%Y", time.localtime(invite["created"] + INVITE_DAYS * 86400))
                unused.append(f'<div class="card">{who(T["valid"] + " " + until)}<div class="row">'
                              f'<button type="button" data-share="{url}" hidden>{T["share"]}</button>'
                              f'<button type="button" class="plain" data-copy="{url}" data-done="{T["copied"]}">{T["copy"]}</button>'
                              f'{button("cancel", id, T["cancel"], "plain")}</div></div>')
            continue
        name = who(f'{T["as"]} {person["user"]}')
        if any((DATA / "decisions" / f"{id}.{end}").exists() for end in ("json", "work")):
            waiting.append(f'<div class="card">{name}<p class="muted">{T["doing"]}</p></div>')
            continue
        error = f'<p class="bad">{T["failed"]}: {e(person["error"])}</p>' if person.get("error") else ""
        has, state = person["services"], person["state"]
        hidden = f'<input type="hidden" name="id" value="{id}">'
        remove = (f'<details><summary>{T["remove"]}</summary><p class="muted">{T["sure"]}</p>'
                  f'{button("none", id, T["yes_remove"], "danger")}</details>')
        if state == "waiting":
            # What you don't offer shows only if they asked for it before you stopped.
            shown = [s for s in SERVICES if s not in lacking or s in person["asked"]]
            what = (f'<div class="chips">{chips(shown)}</div><input type="hidden" name="service" value="{shown[0]}">'
                    if len(shown) == 1 and shown[0] not in lacking else picks([s for s in person["asked"] if s not in shut(lacking)], shut(lacking), shown))
            waiting.append(f'<form method="post" class="card">{name}{hidden}{what}<div class="row">'
                           f'<button name="action" value="allow">{T["approve"]}</button>'
                           f'<button class="plain" name="action" value="none">{T["decline"]}</button></div></form>')
        elif has or error:
            closed = shut(lacking, has)
            ticked = [s for s in (person.get("wanted", has) if error else has) if s not in closed]
            shown = [s for s in SERVICES if s not in lacking or s in has or s in ticked]
            change = (f'<form method="post">{hidden}{picks(ticked, closed, shown)}'
                      f'<button class="plain" name="action" value="allow">{T["retry"] if error else T["save"]}</button></form>')
            if not error:  # with one service there is nothing to change, only to remove
                change = f'<details><summary>{T["change"]}</summary>{change}</details>' if len(shown) > 1 else ""
            # A removal that failed is tried again as one: no box says it.
            friends.append(f'<div class="card">{name}{error}{f"""<div class="chips">{chips(has)}</div>""" if has and not error else ""}{change if ticked else ""}{remove}</div>')
    def section(title, cards):
        return f'<section><h2>{title}</h2>{"".join(cards)}</section>' if cards else ""
    setup = (f'<div class="card"><strong>{T["setup"]}</strong><p class="muted">{T["setup_text"]} '
             f'{", ".join(T[s + "_app"] for s in lacking)}</p></div>') if len(lacking) == len(SERVICES) else ""
    return f"""{scene(T['title_admin'], "" if waiting or unused or friends else T['admin_text'], "low")}{setup}{section(T['pending'], waiting)}
<section><form method="post" class="card"><label class="field">{T['new']}<input type="text" name="label" required maxlength="40"
autocomplete="off"></label><button name="action" value="invite">{T['make']}</button></form></section>
{section(T['sent'], unused)}{section(T['friends'], friends)}"""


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
                            ("Content-Security-Policy", f"default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; connect-src 'self'; img-src 'self'; font-src 'self'; "
                                                        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"), *headers):
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def picture(self, kind, data):
        self.send_response(200)
        for name, value in (("Content-Type", kind), ("Content-Length", str(len(data))), ("Cache-Control", "public, max-age=86400"),
                            ("X-Content-Type-Options", "nosniff"), ("X-Robots-Tag", "noindex"), ("Content-Security-Policy", "default-src 'none'")):
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def handle_page(self, fields=None):
        path = self.path.split("?")[0]
        if path == "/healthz":
            return self.reply(204)
        if path in PICTURES and fields is None:
            return self.picture(*PICTURES[path])
        if ROLE == "admin":
            # TSDProxy says who Tailscale knows the visitor as, and drops what a visitor claims to be.
            visitor = self.headers.get("x-tsdproxy-username", "").strip()
            if not OWNER or visitor.lower() != OWNER:
                return self.reply(403, T["not_you"], scene(T["not_you"], T["not_you_text"].format(visitor or T["nobody"]), look="night"))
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
            return self.reply(200 if path == "/" else 404, T["invite"], nothing() + f"<noscript><p>{T['script']}</p></noscript>")
        try:
            status, body = join(fields)
        except (KeyError, OSError, TypeError, ValueError):
            status, body = 500, ""
        self.reply(status, part=body)

    def do_GET(self):
        T.speak(",".join(self.headers.get_all("Accept-Language", [])))
        self.handle_page()

    do_HEAD = do_GET

    def do_POST(self):
        T.speak(",".join(self.headers.get_all("Accept-Language", [])))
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
