"""Torrentio goes through the WARP proxy when there is one, and directly when the proxy fails."""
import io
import json
import runpy
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

adapter = runpy.run_path(str(Path(__file__).resolve().parents[1] / "services/torznab-torrentio/app.py"))
open_url = adapter["open_url"]


def answer(data):
    return io.BytesIO(json.dumps(data).encode())


class Opener:
    def __init__(self, result):
        self.result, self.opened = result, []

    def open(self, req, timeout):
        self.opened.append(req.full_url)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class ProxyTests(unittest.TestCase):
    def setUp(self):
        self.request = adapter["urllib"].request.Request("https://torrentio.strem.fun/stream/movie/tt1.json")
        self.proxies = []

    def opener(self, result):
        opener = Opener(result)
        def build(handler):
            self.proxies.append(handler.proxies)
            return opener
        return opener, patch.object(adapter["urllib"].request, "build_opener", build)

    def test_without_a_proxy_it_goes_directly(self):
        with patch.object(adapter["urllib"].request, "urlopen", return_value=answer({"ok": 1})) as direct:
            self.assertEqual(json.load(open_url(self.request, 30)), {"ok": 1})
        direct.assert_called_once()
        self.assertEqual(self.proxies, [])

    def test_through_the_proxy_when_set(self):
        opener, built = self.opener(answer({"via": "warp"}))
        with built, patch.object(adapter["urllib"].request, "urlopen") as direct:
            self.assertEqual(json.load(open_url(self.request, 30, "http://warp:1080")), {"via": "warp"})
        self.assertEqual(self.proxies, [{"http": "http://warp:1080", "https": "http://warp:1080"}])
        self.assertEqual(opener.opened, [self.request.full_url])
        direct.assert_not_called()

    def test_directly_when_the_proxy_is_down(self):
        down = urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))
        for failure in (down, TimeoutError("timed out")):
            _, built = self.opener(failure)
            with built, patch.object(adapter["urllib"].request, "urlopen", return_value=answer({"via": "direct"})) as direct, \
                    patch("builtins.print"):
                self.assertEqual(json.load(open_url(self.request, 30, "http://warp:1080")), {"via": "direct"})
            direct.assert_called_once()

    def test_the_sites_own_error_isnt_asked_again(self):
        error = urllib.error.HTTPError(self.request.full_url, 503, "Unavailable", {}, io.BytesIO())
        _, built = self.opener(error)
        with built, patch.object(adapter["urllib"].request, "urlopen") as direct, self.assertRaises(urllib.error.HTTPError):
            open_url(self.request, 30, "http://warp:1080")
        direct.assert_not_called()

    def test_only_torrentio_uses_the_proxy(self):
        seen = []
        def fake_open(req, timeout, proxy=""):
            seen.append((req.full_url.split("/")[2], proxy))
            return answer({"streams": [], "meta": {}})
        with patch.dict(adapter["CONFIG"], {"torrentio_proxy": "http://warp:1080"}), \
                patch.dict(adapter["fetch_json"].__globals__, {"open_url": fake_open}):
            adapter["torrentio_streams"]("movie", "tt2")
            adapter["fetch_json"](f"{adapter['CONFIG']['cinemeta']}/meta/movie/tt2.json")
        self.assertEqual(seen, [("torrentio.strem.fun", "http://warp:1080"), (adapter["CONFIG"]["cinemeta"].split("/")[2], "")])


if __name__ == "__main__":
    unittest.main()
