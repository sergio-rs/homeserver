"""sure-statements: the page and manifest a phone installs, and only PDFs reaching the inbox."""
import json
import runpy
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import http.server
from pathlib import Path

app = runpy.run_path(str(Path(__file__).resolve().parents[1] / "services/sure-statements/app.py"))
G = app["save"].__globals__


def multipart(name, data, field="file"):
    boundary = "b0undary"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{name}\"\r\n"
            f"Content-Type: application/pdf\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
    return f"multipart/form-data; boundary={boundary}", body


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class SureStatementsTests(unittest.TestCase):
    def setUp(self):
        self.inbox = Path(tempfile.mkdtemp())
        G["INBOX"] = self.inbox
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), app["Handler"])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.addCleanup(self.server.shutdown)

    def post(self, content_type, body):
        request = urllib.request.Request(self.url + "/upload", data=body, headers={"Content-Type": content_type})
        try:
            urllib.request.build_opener(NoRedirect).open(request)
        except urllib.error.HTTPError as error:
            return error.code, error.headers.get("Location")

    def test_a_pdf_lands_in_the_inbox_whole(self):
        status, location = self.post(*multipart("statement.pdf", b"%PDF-1.7 rest"))
        self.assertEqual((status, location), (303, "/?ok"))
        files = list(self.inbox.iterdir())
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0].name.endswith(".pdf") and not files[0].name.startswith("."))
        self.assertEqual(files[0].read_bytes(), b"%PDF-1.7 rest")

    def test_anything_else_is_refused(self):
        self.assertEqual(self.post(*multipart("photo.jpg", b"\xff\xd8\xff")), (303, "/?bad"))
        self.assertEqual(self.post("text/plain", b"%PDF-1.7"), (303, "/?bad"))
        self.assertEqual(list(self.inbox.iterdir()), [])

    def test_the_manifest_puts_it_in_the_share_menu(self):
        manifest = json.loads(urllib.request.urlopen(self.url + "/manifest.webmanifest").read())
        target = manifest["share_target"]
        self.assertEqual((target["action"], target["method"], target["enctype"]), ("/upload", "POST", "multipart/form-data"))
        self.assertIn("application/pdf", target["params"]["files"][0]["accept"])
        for icon in manifest["icons"]:
            data = urllib.request.urlopen(self.url + icon["src"]).read()
            self.assertTrue(data.startswith(b"\x89PNG"))
        self.assertIn(b'name="file"', urllib.request.urlopen(self.url + "/").read())


if __name__ == "__main__":
    unittest.main()
