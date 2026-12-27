"""Setup's Soulbeet step: its admin's password, and Navidrome's library for each person's folder.

Soulbeet files a request under /music/<user> and Navidrome lists it only once it has a library at
that folder, which Soulbeet makes when its admin asks. On a clean install nobody had asked: three
songs were downloaded and filed, and Navidrome showed none.
"""
import contextlib
import io
import json
import runpy
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
soulbeet = runpy.run_path(str(ROOT / "scripts/media-init.py"))["soulbeet"]
ENV = {"NAVIDROME_USER": "ana", "NAVIDROME_PASSWORD": "music"}


class Soulbeet:
    """Soulbeet's sign-in and library sync, as setup calls them."""

    def __init__(self, admin_password="admin"):
        self.passwords = {"admin": admin_password, "ana": "music"}
        self.calls = []

    def urlopen(self, request, timeout=None):
        path, body = request.full_url.split(":9765")[1], json.loads(request.data)
        self.calls.append(path)
        answer = {}
        if path == "/api/auth/login":
            if self.passwords.get(body["username"]) != body["password"]:
                raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, io.BytesIO(b""))
            self.user = body["username"]
            answer = {"password_change_required": body["password"] == "admin"}
        elif path == "/api/users/password":
            self.passwords["admin"] = body["password"]
        elif path == "/api/admin/navidrome/sync-libraries":
            assert self.user == "admin"
            answer = {"entries": [{"username": "ana", "navidrome_library_id": 2}]}
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.headers.get.return_value = f"auth_token={self.user}; Path=/"
        response.read.return_value = json.dumps(answer).encode()
        return response


def setup(app, env):
    saved, said = {}, io.StringIO()
    with mock.patch.dict(soulbeet.__globals__, {"container_ip": lambda name: "172.18.0.9", "wait_healthy": lambda url: None,
                                                "set_env": saved.__setitem__}), \
            mock.patch("urllib.request.urlopen", app.urlopen), contextlib.redirect_stdout(said):
        soulbeet(env)
    return saved, said.getvalue()


class MusicRequestsInitTests(unittest.TestCase):
    def test_a_new_server_gets_the_admin_password_and_the_persons_library(self):
        app = Soulbeet()
        saved, said = setup(app, ENV)
        self.assertEqual(app.passwords["admin"], saved["SOULBEET_ADMIN_PASSWORD"])
        self.assertEqual(app.calls[-1], "/api/admin/navidrome/sync-libraries")
        self.assertIn("Navidrome has a library for ana.", said)

    def test_a_second_run_still_makes_the_library_of_someone_who_signed_in_since(self):
        app = Soulbeet(admin_password="its-own")
        saved, said = setup(app, {**ENV, "SOULBEET_ADMIN_PASSWORD": "its-own"})
        self.assertEqual(saved, {})
        self.assertIn("Navidrome has a library for ana.", said)

    def test_without_the_music_account_it_says_what_is_missing_and_goes_on(self):
        app = Soulbeet()
        _, said = setup(app, {})
        self.assertNotIn("/api/admin/navidrome/sync-libraries", app.calls)
        self.assertIn("Navidrome's libraries were not made", said)


if __name__ == "__main__":
    unittest.main()
