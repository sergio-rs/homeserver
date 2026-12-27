"""ha-mcp-proxy: only POST /api/mcp with the proxy's secret reaches Home Assistant, with HA's token."""
import http.server
import json
import runpy
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

proxy = runpy.run_path(str(Path(__file__).resolve().parents[1] / "services/ha-mcp-proxy/app.py"))
G = proxy["allowed"].__globals__


class FakeHA(http.server.BaseHTTPRequestHandler):
    """Home Assistant: records what reached it and answers like /api/mcp."""
    seen = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        FakeHA.seen.append((self.command, self.path, dict(self.headers), body))
        data = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"tools": []}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST

    def log_message(self, *args):
        pass


def serve(handler):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Quiet(G["Handler"]):
    def log_message(self, *args):
        pass


class ProxyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ha = serve(FakeHA)
        G.update(HA_URL=f"http://127.0.0.1:{cls.ha.server_address[1]}", TOKEN="ha-token", SECRET="proxy-secret")
        cls.proxy = serve(Quiet)
        cls.base = f"http://127.0.0.1:{cls.proxy.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.proxy.shutdown()
        cls.ha.shutdown()

    def setUp(self):
        FakeHA.seen.clear()

    def call(self, method, path, secret="proxy-secret", body=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}'):
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if secret is not None:
            headers["Authorization"] = f"Bearer {secret}"
        request = urllib.request.Request(self.base + path, body if method in ("POST", "PUT") else None, headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_mcp_post_goes_through_with_home_assistants_token(self):
        status, body = self.call("POST", "/api/mcp")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["result"], {"tools": []})
        [(method, path, headers, sent)] = FakeHA.seen
        self.assertEqual((method, path), ("POST", "/api/mcp"))
        self.assertEqual(headers["Authorization"], "Bearer ha-token")
        self.assertEqual(headers["Accept"], "application/json, text/event-stream")
        self.assertIn(b"tools/list", sent)

    def test_a_query_string_is_dropped_before_home_assistant(self):
        self.assertEqual(self.call("POST", "/api/mcp?codemode=false")[0], 200)  # OpenCode adds it
        [(_, path, _, _)] = FakeHA.seen
        self.assertEqual(path, "/api/mcp")

    def test_everything_else_is_forbidden_and_never_reaches_home_assistant(self):
        for method, path in [("POST", "/api/services/persistent_notification/create"), ("POST", "/api/states/input_boolean.x"),
                             ("GET", "/api/states"), ("GET", "/api/"), ("POST", "/api/mcp/assist"), ("POST", "/api/mcp/homeassistant"),
                             ("POST", "/api/mcp/?x=1"), ("POST", "/api/mcp/"), ("GET", "/"), ("POST", "/mcp_server/sse")]:
            with self.subTest(method=method, path=path):
                self.assertEqual(self.call(method, path)[0], 403)
        self.assertEqual(FakeHA.seen, [])

    def test_a_wrong_or_missing_secret_is_forbidden(self):
        for secret in [None, "", "proxy-secre", "proxy-secret-", "ha-token"]:
            with self.subTest(secret=secret):
                self.assertEqual(self.call("POST", "/api/mcp", secret=secret)[0], 403)
        self.assertEqual(FakeHA.seen, [])

    def test_other_methods_on_mcp_are_not_allowed(self):
        for method in ["GET", "DELETE", "PUT"]:
            with self.subTest(method=method):
                self.assertEqual(self.call(method, "/api/mcp")[0], 405)
                self.assertEqual(self.call(method, "/api/mcp", secret="nope")[0], 403)
        self.assertEqual(FakeHA.seen, [])

    def test_without_a_secret_configured_nothing_is_allowed(self):
        self.assertFalse(G["allowed"]("Bearer ", ""))
        self.assertFalse(G["allowed"]("Bearer x", ""))
        self.assertTrue(G["allowed"]("bearer s3", "s3"))

    def test_the_log_names_the_call_but_not_its_arguments(self):
        line = G["describe"](b'{"method":"tools/call","params":{"name":"homeassistant__GetLiveContext","arguments":{"q":"secret"}}}')
        self.assertEqual(line, "tools/call homeassistant__GetLiveContext")
        self.assertEqual(G["describe"](b"not json"), "unparsed")


if __name__ == "__main__":
    unittest.main()
