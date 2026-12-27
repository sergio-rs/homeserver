"""debrid-proxy: TorBox's API through WARP, directly when WARP fails, everything else directly."""
import runpy
import socket
import socketserver
import threading
import unittest
from pathlib import Path

proxy = runpy.run_path(str(Path(__file__).resolve().parents[1] / "services/debrid-proxy/app.py"))
G = proxy["open_upstream"].__globals__  # the module's own globals: run_path returns a copy


class Echo(socketserver.BaseRequestHandler):
    def handle(self):
        while data := self.request.recv(4096):
            self.request.sendall(data)


class FakeWarp(socketserver.BaseRequestHandler):
    """The warp container's proxy: tunnels to the echo server, or answers `reply` instead."""
    reply = None
    asked = []

    def handle(self):
        head = proxy["read_head"](self.request)
        FakeWarp.asked.append(head.split(b"\r\n", 1)[0].decode())
        if FakeWarp.reply:
            self.request.sendall(FakeWarp.reply)
            return
        with socket.create_connection(("127.0.0.1", ECHO_PORT)) as target:
            self.request.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            proxy["relay"](self.request, target)


def serve(handler):
    server = proxy["Server"](("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


ECHO_PORT = serve(Echo).server_address[1]
WARP_PORT = serve(FakeWarp).server_address[1]
PROXY_PORT = serve(proxy["Handler"]).server_address[1]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class RouteTests(unittest.TestCase):
    """open_upstream's choice, with the WARP and direct ways stubbed."""

    def setUp(self):
        self.clock = Clock()
        self.warp = proxy["Warp"](self.clock)
        self.tried = []

    def via_warp(self, works):
        def connect(host, port):
            self.tried.append("warp")
            if not works:
                raise OSError("proxy said HTTP/1.1 503 Service Unavailable")
            return FakeSock()
        return connect

    def direct(self, address, timeout):
        self.tried.append("direct")
        return FakeSock()

    def route(self, host, warp_works):
        return proxy["open_upstream"](host, 443, self.warp, self.via_warp(warp_works), self.direct)[1]

    def test_torbox_goes_through_warp(self):
        self.assertEqual(self.route("api.torbox.app", True), "warp")
        self.assertEqual(self.tried, ["warp"])

    def test_other_hosts_go_directly(self):
        # The files come from TorBox's CDN, which isn't blocked and is slower through WARP.
        self.assertEqual(self.route("store-031.weur.tb-cdn.io", True), "direct")
        self.assertEqual(self.tried, ["direct"])

    def test_after_a_failure_warp_isnt_waited_on_for_a_minute(self):
        self.route("api.torbox.app", False)
        self.tried.clear()
        self.clock.now += 59
        self.assertEqual(self.route("api.torbox.app", True), "direct")
        self.assertEqual(self.tried, ["direct"])
        self.clock.now += 1
        self.assertEqual(self.route("api.torbox.app", True), "warp")

    def test_one_line_per_outage(self):
        lines = []
        G["print"] = lambda *a, **k: lines.append(a[0])
        try:
            self.route("api.torbox.app", False)
            self.clock.now += 60
            self.route("api.torbox.app", False)
            self.clock.now += 60
            self.route("api.torbox.app", True)
        finally:
            del G["print"]
        self.assertEqual(len(lines), 2)
        self.assertIn("WARP failed", lines[0])
        self.assertEqual(lines[1], "WARP works again")


class FakeSock:
    def settimeout(self, value):
        pass


class TunnelTests(unittest.TestCase):
    """The proxy end to end over local sockets, with api.torbox.app played by an echo server."""

    def setUp(self):
        FakeWarp.reply, FakeWarp.asked = None, []
        self.saved = {k: G[k] for k in ("WARP_PROXY", "WARP_HOSTS", "WARP")}
        G.update(WARP_PROXY=f"127.0.0.1:{WARP_PORT}", WARP_HOSTS={"127.0.0.1"}, WARP=proxy["Warp"]())
        G["print"] = lambda *a, **k: None

    def tearDown(self):
        G.update(self.saved)
        del G["print"]

    def connect(self, target):
        client = socket.create_connection(("127.0.0.1", PROXY_PORT), timeout=5)
        client.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
        return client, proxy["read_head"](client).split(b"\r\n", 1)[0]

    def test_tunnels_through_warp(self):
        client, status = self.connect(f"127.0.0.1:{ECHO_PORT}")
        with client:
            self.assertIn(b" 200 ", status)
            client.sendall(b"hello")
            self.assertEqual(client.recv(5), b"hello")
        self.assertEqual(FakeWarp.asked, [f"CONNECT 127.0.0.1:{ECHO_PORT} HTTP/1.1"])

    def test_warp_answering_503_goes_directly(self):
        FakeWarp.reply = b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n"
        client, status = self.connect(f"127.0.0.1:{ECHO_PORT}")
        with client:
            self.assertIn(b" 200 ", status)
            client.sendall(b"hello")
            self.assertEqual(client.recv(5), b"hello")
        self.assertEqual(len(FakeWarp.asked), 1)

    def test_warp_down_goes_directly(self):
        G["WARP_PROXY"] = f"127.0.0.1:{free_port()}"
        client, status = self.connect(f"127.0.0.1:{ECHO_PORT}")
        with client:
            self.assertIn(b" 200 ", status)
            client.sendall(b"hello")
            self.assertEqual(client.recv(5), b"hello")

    def test_unreachable_target_is_a_502(self):
        G["WARP_HOSTS"] = set()
        client, status = self.connect(f"127.0.0.1:{free_port()}")
        client.close()
        self.assertIn(b" 502 ", status)

    def test_plain_http_is_refused(self):
        client = socket.create_connection(("127.0.0.1", PROXY_PORT), timeout=5)
        with client:
            client.sendall(b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")
            self.assertIn(b" 405 ", proxy["read_head"](client))


if __name__ == "__main__":
    unittest.main()
