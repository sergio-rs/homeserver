"""Decypharr's HTTPS proxy: TorBox's API through Cloudflare WARP, directly when WARP fails.

Some networks can't always reach Cloudflare-hosted addresses, api.torbox.app among them, so
Decypharr asks TorBox through the warp container: its API calls (the per-debrid proxy arr-init sets)
and the start of every stream (HTTPS_PROXY). Everything else goes straight out.

WARP itself fails now and then (its DNS refusing every lookup for minutes, say), and then no
TorBox title opens although TorBox is reachable directly. So a CONNECT for a WARP host that the
warp proxy can't open goes directly instead, and for RETRY_AFTER seconds after that every one does,
without waiting on WARP first. When the address is unreachable the direct way fails too: no worse than WARP alone.

Only CONNECT (HTTPS): Go's clients use it for every https:// address through an http:// proxy.
"""
import os
import select
import socket
import socketserver
import threading
import time

PORT = int(os.environ.get("PORT", "1080"))
WARP_PROXY = os.environ.get("WARP_PROXY", "warp:1080")
WARP_HOSTS = {h.strip().lower() for h in os.environ.get("WARP_HOSTS", "api.torbox.app").split(",") if h.strip()}
# The warp proxy waits up to 30 s on a dial (GOST_ARGS); through a lossy tunnel a connect took 8.
WARP_TIMEOUT = float(os.environ.get("WARP_TIMEOUT", "15"))
CONNECT_TIMEOUT = 15
RETRY_AFTER = 60
IDLE = 300  # an open tunnel with no traffic either way for this long is closed


class Warp:
    """Whether to ask WARP now: not for RETRY_AFTER seconds after it failed."""

    def __init__(self, clock=time.monotonic):
        self.clock, self.failed_at, self.lock = clock, None, threading.Lock()

    def worth_trying(self):
        with self.lock:
            return self.failed_at is None or self.clock() - self.failed_at >= RETRY_AFTER

    def failed(self, why):
        with self.lock:
            first = self.failed_at is None
            self.failed_at = self.clock()
        if first:
            print(f"WARP failed ({why}); TorBox directly for now", flush=True)

    def worked(self):
        with self.lock:
            was_down, self.failed_at = self.failed_at is not None, None
        if was_down:
            print("WARP works again", flush=True)


WARP = Warp()


def read_head(sock):
    """The bytes up to the blank line ending an HTTP head (b"" if the peer closed first)."""
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            return b""
        data += chunk
        if len(data) > 65536:
            raise ValueError("head too long")
    return data


def through_warp(host, port, proxy=None, timeout=None):
    """A socket tunnelled to host:port by the warp proxy, or an exception saying why not."""
    proxy_host, _, proxy_port = (proxy or WARP_PROXY).rpartition(":")
    sock = socket.create_connection((proxy_host, int(proxy_port)), timeout=timeout or WARP_TIMEOUT)
    try:
        sock.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
        head = read_head(sock)
        line = head.split(b"\r\n", 1)[0].decode(errors="replace")
        if line.split()[1:2] != ["200"]:
            raise OSError(f"proxy said {line or 'nothing'}")
        if head.index(b"\r\n\r\n") + 4 != len(head):
            raise OSError("proxy sent data before the tunnel")
        sock.settimeout(None)
        return sock
    except BaseException:
        sock.close()
        raise


def open_upstream(host, port, warp=WARP, via_warp=through_warp, direct=socket.create_connection):
    """(socket to host:port, "warp" or "direct"): WARP hosts through WARP while it works."""
    if host.lower() in WARP_HOSTS and warp.worth_trying():
        try:
            sock = via_warp(host, port)
            warp.worked()
            return sock, "warp"
        except (OSError, ValueError) as error:
            warp.failed(str(error) or type(error).__name__)
    sock = direct((host, port), timeout=CONNECT_TIMEOUT)
    sock.settimeout(None)
    return sock, "direct"


def relay(a, b):
    """Copy both ways until either side closes or the tunnel sits idle for IDLE seconds."""
    socks = [a, b]
    while True:
        ready, _, _ = select.select(socks, [], [], IDLE)
        if not ready:
            return
        for sock in ready:
            data = sock.recv(65536)
            if not data:
                return
            (b if sock is a else a).sendall(data)


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        client = self.request
        client.settimeout(30)
        try:
            head = read_head(client)
        except (OSError, ValueError):
            return
        if not head:
            return
        parts = head.split(b"\r\n", 1)[0].decode(errors="replace").split()
        if len(parts) != 3 or parts[0] != "CONNECT":
            client.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n")
            return
        host, _, port = parts[1].rpartition(":")
        if not host or not port.isdigit():
            client.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
            return
        try:
            upstream, _ = open_upstream(host.strip("[]"), int(port))
        except OSError as error:
            print(f"{host}:{port} unreachable ({error})", flush=True)
            client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return
        with upstream:
            client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            client.settimeout(None)
            try:
                relay(client, upstream)
            except OSError:
                pass


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


if __name__ == "__main__":
    print(f"debrid-proxy on :{PORT}; {', '.join(sorted(WARP_HOSTS))} through {WARP_PROXY}", flush=True)
    Server(("", PORT), Handler).serve_forever()
