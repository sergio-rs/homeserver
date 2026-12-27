"""scripts/aiostreams-init.py against a local stand-in for an AIOStreams instance: the shipped setup
names no search source, and the person's own come from local/aiostreams-presets.json."""
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = "config/aiostreams/homeserver.json"
SOURCE = {"type": "example", "instanceId": "ex", "enabled": True, "options": {"name": "Example"}}


class Instance(BaseHTTPRequestHandler):
    received = []

    def do_POST(self):
        Instance.received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        body = json.dumps({"data": {"uuid": "u-1", "encryptedPassword": "e-1"}}).encode()
        self.send_response(201)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class AIOStreamsInitTests(unittest.TestCase):
    def setUp(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Instance)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        Instance.received = []
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        for path in ("scripts/aiostreams-init.py", CONFIG):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / path, self.root / path)
        self.env = self.root / ".env"
        self.env.write_text(f"AIOSTREAMS_URL=http://127.0.0.1:{server.server_port}\nTORBOX_API_KEY=tb-key\n")

    def run_script(self):
        return subprocess.run(["python3", str(self.root / "scripts/aiostreams-init.py")],
                              capture_output=True, text=True, timeout=60)

    def test_the_shipped_setup_names_no_search_source(self):
        self.assertEqual(json.loads((ROOT / CONFIG).read_text())["presets"], [])

    def test_with_no_source_of_your_own_it_stops_and_says_where_to_list_them(self):
        before = self.env.read_text()
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("local/aiostreams-presets.json", result.stderr)
        self.assertEqual(Instance.received, [])
        self.assertEqual(self.env.read_text(), before)

    def test_the_instance_gets_the_sources_you_list_in_local(self):
        (self.root / "local").mkdir()
        (self.root / "local/aiostreams-presets.json").write_text(json.dumps([SOURCE]))
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        [sent] = Instance.received
        self.assertEqual(sent["config"]["presets"], [SOURCE])
        self.assertEqual(sent["config"]["services"], [{"id": "torbox", "enabled": True, "credentials": {"apiKey": "tb-key"}}])
        self.assertIn("AIOSTREAMS_UUID=u-1", self.env.read_text())


if __name__ == "__main__":
    unittest.main()
