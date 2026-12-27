"""Where you hand Sure a bank statement in PDF: https://finance-import.<tailnet>.

Some banks' connections send each card payment as "Outgoing Transfer", with no shop. Their
statement PDF has the shops, so sure-schedule (config/sure/sure-schedule.rb) reads each PDF left in
the inbox, names the payments and runs Sure's rules. This page only takes the file: a form, and a
web app manifest whose share target puts it in Android's Share menu once the page is installed, so
the PDF goes from the bank's app in one tap. Anything that isn't a PDF is refused.
"""
import email.parser
import email.policy
import http.server
import json
import os
import secrets
import time
from pathlib import Path

PORT = int(os.environ.get("PORT", "8080"))
INBOX = Path(os.environ.get("INBOX", "/inbox"))
MAX_BODY = 20 << 20
SPANISH = os.environ.get("MEDIA_LANGUAGE", "").startswith("es")
NAME = "Extractos de Sure" if SPANISH else "Sure statements"
TEXT = {
    "intro": ("Elige el extracto en PDF, o compártelo desde la app de tu banco con «Compartir». En unos "
              "minutos los pagos salen en Sure con el nombre de cada tienda.") if SPANISH else
             ("Pick the statement PDF, or share it from your bank's app. In a few minutes its payments show "
              "in Sure with each shop's name."),
    "pick": "Elige el PDF" if SPANISH else "Choose the PDF",
    "drop": "o arrástralo aquí" if SPANISH else "or drop it here",
    "button": "Subir" if SPANISH else "Upload",
    "sending": "Subiendo…" if SPANISH else "Uploading…",
    "ok": "Recibido. Sure lo tendrá en unos minutos." if SPANISH else "Received. Sure will have it in a few minutes.",
    "bad": "Eso no es un PDF." if SPANISH else "That isn't a PDF.",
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
    "share_target": {"action": "/upload", "method": "POST", "enctype": "multipart/form-data",
                     "params": {"files": [{"name": "file", "accept": ["application/pdf", ".pdf"]}]}},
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
.lead{margin:0;color:var(--muted);text-wrap:pretty}
.card{border-radius:.875rem;background:var(--card);box-shadow:inset 0 0 0 1px var(--ring)}
.status{display:flex;gap:.75rem;margin:0;padding:.875rem 1rem;animation:in .2s var(--ease)}
.status svg{flex:none;margin-top:.125rem;color:var(--mint)}
.status.bad svg{color:var(--red)}
form{display:flex;flex:1;flex-direction:column;gap:.75rem}
.drop{position:relative;display:flex;flex:1;flex-direction:column;align-items:center;justify-content:center;gap:.25rem;
min-height:13rem;padding:2rem 1.5rem;text-align:center;cursor:pointer;transition:background-color .15s,box-shadow .15s}
.drop svg{margin-bottom:.75rem;color:var(--muted);transition:color .15s}
.drop strong{font-weight:500;overflow-wrap:anywhere}
.drop span{color:var(--muted);font-size:.875rem}
.drop input{position:absolute;inset:0;opacity:0;pointer-events:none}
.drop:has(input:focus-visible){box-shadow:inset 0 0 0 2px var(--fg)}
.drop.over,.drop.chosen{background:color-mix(in oklab,var(--mint) 7%,var(--card));box-shadow:inset 0 0 0 1px var(--mint)}
.drop.over svg,.drop.chosen svg{color:var(--mint)}
.drop.chosen span{display:none}
button{height:3.25rem;border:0;border-radius:.875rem;background:var(--fg);color:var(--bg);font:inherit;font-weight:500;
transition:transform .16s var(--ease),opacity .15s}
button:active{transform:scale(.97)}
button:disabled{opacity:.35}
@media (hover:none){.drop span{display:none}}
@media (hover:hover) and (pointer:fine){form{flex:none}.drop{min-height:16rem}}
@keyframes in{from{opacity:0;transform:translateY(-4px)}}
@media (prefers-reduced-motion:reduce){.status{animation:none}button:active{transform:none}}"""

SCRIPT = """const form = document.querySelector('form'), input = form.file, button = form.querySelector('button');
const drop = form.querySelector('.drop'), label = drop.querySelector('strong'), pick = label.textContent;
const show = () => {
  const file = input.files[0];
  button.disabled = !file;
  drop.classList.toggle('chosen', !!file);
  label.textContent = file ? file.name : pick;
};
input.addEventListener('change', show);
show();
for (const type of ['dragenter', 'dragover', 'dragleave', 'drop']) {
  drop.addEventListener(type, event => {
    event.preventDefault();
    drop.classList.toggle('over', type.startsWith('drag') && type !== 'dragleave');
    if (type === 'drop' && event.dataTransfer.files.length) { input.files = event.dataTransfer.files; show(); }
  });
}
form.addEventListener('submit', () => { button.disabled = true; button.textContent = button.dataset.sending; });
navigator.serviceWorker && navigator.serviceWorker.register('/sw.js');"""

ICON = '<svg width="{0}" height="{0}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{1}</svg>'
FILE_ICON = ICON.format(36, '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M12 17v-6M9 14l3-3 3 3"/>')
NOTES = {"ok": ICON.format(20, '<circle cx="12" cy="12" r="9"/><path d="m8.5 12 2.5 2.5 4.5-5"/>'),
         "bad": ICON.format(20, '<circle cx="12" cy="12" r="9"/><path d="M12 8v4.5M12 16h.01"/>')}


def page(note=""):
    status = f'<p class="status card {note}" role="status">{NOTES[note]}<span>{TEXT[note]}</span></p>' if note else ""
    return f"""<!doctype html><html lang="{'es' if SPANISH else 'en'}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"><title>{NAME}</title>
<link rel="manifest" href="/manifest.webmanifest"><link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="preload" href="/geist.woff2" as="font" type="font/woff2" crossorigin>
<meta name="theme-color" content="{BACKGROUND}"><meta name="color-scheme" content="dark"><style>{STYLE}</style></head>
<body><main><header><img src="/favicon.svg" width="40" height="40" alt=""><h1>{NAME}</h1></header>
<p class="lead">{TEXT['intro']}</p>{status}
<form method="post" action="/upload" enctype="multipart/form-data">
<label class="drop card">{FILE_ICON}<strong>{TEXT['pick']}</strong><span>{TEXT['drop']}</span>
<input type="file" name="file" accept="application/pdf,.pdf" required></label>
<button data-sending="{TEXT['sending']}">{TEXT['button']}</button></form></main>
<script>{SCRIPT}</script></body></html>""".encode()


def pdfs(content_type, body):
    """The PDF files in a multipart/form-data body."""
    message = email.parser.BytesParser(policy=email.policy.default).parsebytes(
        b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + body)
    if not message.is_multipart():
        return []
    files = [part.get_payload(decode=True) or b"" for part in message.iter_parts() if part.get_filename()]
    return [data for data in files if data.startswith(b"%PDF-")]


def save(data, inbox=None):
    """Writes one PDF into the inbox under a name of its own, whole or not at all."""
    inbox = inbox or INBOX
    inbox.mkdir(parents=True, exist_ok=True)
    name = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3) + ".pdf"
    tmp = inbox / ("." + name)
    tmp.write_bytes(data)
    tmp.rename(inbox / name)
    return name


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def reply(self, status, body=b"", content_type="text/html; charset=utf-8", cache=False):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if cache:
            self.send_header("Cache-Control", "max-age=86400")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            query = self.path.partition("?")[2]
            return self.reply(200, page(query if query in NOTES else ""))
        if path == "/manifest.webmanifest":
            return self.reply(200, MANIFEST, "application/manifest+json")
        if path == "/sw.js":
            return self.reply(200, WORKER, "text/javascript")
        if path in STATIC:
            return self.reply(200, (HERE / path[1:]).read_bytes(), STATIC[path], cache=True)
        self.reply(404, b"not found", "text/plain")

    def do_POST(self):
        if self.path.split("?")[0] != "/upload":
            return self.reply(404, b"not found", "text/plain")
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self.reply(413, b"too big", "text/plain")
        files = pdfs(self.headers.get("Content-Type", ""), self.rfile.read(length))
        for data in files:
            print("saved", save(data), len(data), "bytes", flush=True)
        self.send_response(303)
        self.send_header("Location", "/?ok" if files else "/?bad")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("", PORT), Handler).serve_forever()
