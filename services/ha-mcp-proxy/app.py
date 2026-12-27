"""An AI assistant's door to Home Assistant's MCP server: POST /api/mcp and nothing else.

Home Assistant has no scoped tokens. A read-only user's token can still call any service that isn't
an admin one and doesn't act on an entity (persistent_notification.create, a pet feeder's
plan) through /api/services, and /api/mcp/assist serves non-admins with every Assist tool, control
included. The history tools are only in the admin-only "Home Assistant" API. So the token, an admin
one, stays here, and the computer gets this proxy's own secret, which opens nothing but /api/mcp.
Home Assistant's MCP Server, set to Read-only, then offers only read-only tools.

A query string is allowed and dropped (OpenCode adds ?codemode=false): Home Assistant gets
/api/mcp alone. Every other path answers 403, and so does a wrong or missing secret. GET and DELETE on /api/mcp
(and PUT, PATCH, OPTIONS) answer 405, as Home Assistant does, so an MCP client knows there is no
event stream to open.
"""
import hmac
import http.server
import json
import os
import urllib.error
import urllib.parse
import urllib.request

PORT = int(os.environ.get("PORT", "8080"))
HA_URL = os.environ.get("HA_URL", "http://homeassistant:8123").rstrip("/")
TOKEN = os.environ.get("HA_MCP_TOKEN", "")
SECRET = os.environ.get("HA_MCP_PROXY_SECRET", "")
PATH = "/api/mcp"
MAX_BODY = 1 << 20
TIMEOUT = 90  # Home Assistant gives a request 60 s
FORWARDED = ("Content-Type", "Accept", "MCP-Protocol-Version")


def allowed(header, secret=None):
    """Whether an Authorization header carries the proxy's secret."""
    secret = SECRET if secret is None else secret
    scheme, _, value = (header or "").partition(" ")
    return bool(secret) and scheme.lower() == "bearer" and hmac.compare_digest(value.strip().encode(), secret.encode())


def describe(body):
    """The JSON-RPC method, and the tool for a call, for the log (never the arguments)."""
    try:
        message = json.loads(body)
        method = message.get("method", "?")
        if method == "tools/call":
            method += " " + str(message.get("params", {}).get("name"))
        return method
    except (ValueError, AttributeError):
        return "unparsed"


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def reply(self, status, body=b"", content_type="text/plain; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def refuse(self):
        """403 unless this is /api/mcp with the secret (then True: carry on)."""
        if urllib.parse.urlsplit(self.path).path != PATH or not allowed(self.headers.get("Authorization")):
            self.close_connection = True
            self.reply(403, b"403: Forbidden")
            return True
        return False

    def do_POST(self):
        if self.refuse():
            return
        if not TOKEN:
            self.reply(503, b"HA_MCP_TOKEN isn't set")
            return
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_BODY:
            self.reply(413 if length else 400, b"one JSON-RPC message, up to 1 MiB")
            return
        body = self.rfile.read(length)
        headers = {h: self.headers[h] for h in FORWARDED if self.headers.get(h)}
        headers["Authorization"] = f"Bearer {TOKEN}"
        request = urllib.request.Request(HA_URL + PATH, body, headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as r:
                status, data, kind = r.status, r.read(), r.headers.get("Content-Type", "application/json")
        except urllib.error.HTTPError as e:
            status, data, kind = e.code, e.read(), e.headers.get("Content-Type", "text/plain")
        except OSError as e:
            status, data, kind = 502, f"Home Assistant didn't answer: {e}".encode(), "text/plain; charset=utf-8"
        self.log_message("%s -> %s", describe(body), status)
        self.reply(status, data, kind)

    def do_GET(self):
        if not self.refuse():
            self.reply(405, b"405: Method Not Allowed")

    do_DELETE = do_PUT = do_PATCH = do_OPTIONS = do_GET

    def log_request(self, code="-", size="-"):
        if code != 200:
            super().log_request(code, size)


if __name__ == "__main__":
    print(f"ha-mcp-proxy on :{PORT} -> {HA_URL}{PATH}", flush=True)
    http.server.ThreadingHTTPServer(("", PORT), Handler).serve_forever()
