"""AIOStreams must supply cached, public torrents and audio-specific language evidence."""
import copy
import json
import os
import runpy
import threading
import unittest
import urllib.request
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from unittest.mock import patch

with mock.patch.dict(os.environ, {"MEDIA_LANGUAGE": "es"}):  # the Spanish tags
    adapter = runpy.run_path(str(Path(__file__).resolve().parents[1] / "services/torznab-torrentio/app.py"))


def stream():
    return {"streamData": {
        "type": "debrid", "service": {"id": "realdebrid", "cached": True},
        "torrent": {"infoHash": "a" * 40, "seeders": 0},
        "filename": "Show.S01E08.1080p.mkv", "size": 1234,
        "parsedFile": {"languages": ["English"], "subtitles": ["Spanish"]}}}


class AIOStreamsTests(unittest.TestCase):
    def test_subtitles_do_not_imply_spanish_audio(self):
        items = adapter["aiostreams_items"]([stream()])
        self.assertNotIn("SPANISH", items[0]["title"])
        self.assertEqual(items[0]["seeders"], 1000)
        spanish = stream()
        spanish["streamData"]["parsedFile"]["languages"] = ["Spanish", "Latino"]
        self.assertTrue(adapter["aiostreams_items"]([spanish])[0]["title"].endswith("[SPANISH] [LATINO]"))

    def test_probed_audio_tracks_win_over_other_listings_of_the_same_torrent(self):
        multi = stream()
        multi["streamData"]["parsedFile"]["languages"] = ["Multi"]
        probed = stream()
        probed["streamData"]["parsedFile"].update(languages=["English", "Spanish"], mediaInfoQuality="probe")
        items = adapter["aiostreams_items"]([multi, probed])
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["title"].endswith("[SPANISH]"))
        # Torrentio's flags list subtitle languages too; the probed English-only track decides.
        flags = stream()
        flags["streamData"]["parsedFile"]["languages"] = ["English", "Spanish", "French"]
        english = stream()
        english["streamData"]["parsedFile"]["audioTracks"] = [{"lang": "English"}]
        self.assertNotIn("SPANISH", adapter["aiostreams_items"]([flags, english])[0]["title"])

    def test_read_spanish_subtitle_tracks_are_tagged(self):
        # A name or an unread file says nothing about which subtitles are inside.
        self.assertNotIn("[SubsES]", adapter["aiostreams_items"]([stream()])[0]["title"])
        probed = stream()
        probed["streamData"]["parsedFile"].update(mediaInfoQuality="probe", subtitleTracks=[
            {"lang": "English"}, {"lang": "Spanish", "title": "[NETFLIX] Completos"}])
        self.assertTrue(adapter["aiostreams_items"]([probed])[0]["title"].endswith(" [SubsES]"))
        english = stream()
        english["streamData"]["parsedFile"].update(mediaInfoQuality="probe", subtitleTracks=[{"lang": "English"}])
        self.assertNotIn("[SubsES]", adapter["aiostreams_items"]([english])[0]["title"])
        # Another listing of the same torrent that read the file adds what it found.
        self.assertIn("[SubsES]", adapter["aiostreams_items"]([english, probed])[0]["title"])

    def test_unknown_uncached_private_or_unused_debrids_are_excluded(self):
        for field, value in [("cached", False), ("cached", None), ("id", "alldebrid")]:
            s = stream()
            s["streamData"]["service"][field] = value
            self.assertEqual(adapter["aiostreams_items"]([s]), [])
        s = stream()
        s["streamData"]["torrent"]["private"] = True
        self.assertEqual(adapter["aiostreams_items"]([s, {"name": "[RD+]"}]), [])

    def test_torbox_counts_as_cached_and_merges_with_real_debrid(self):
        torbox = stream()
        torbox["streamData"]["service"]["id"] = "torbox"
        items = adapter["aiostreams_items"]([stream(), torbox])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["providers"], {"realdebrid", "torbox"})

    def test_file_of_a_series_pack_is_reported_as_the_pack(self):
        def video(path, size=2 * 1024 ** 3):
            return {"name": path, "size": size, "mimetype": "video/x-matroska"}
        cached = {
            "a" * 40: {"size": 300 * 1024 ** 3, "files": [
                video("Show S01-S03 [RiCK]/S02/Show.S02E01.mkv"), video("Show S01-S03 [RiCK]/S02/Show.S02E02.mkv")]},
            "b" * 40: {"size": 2 * 1024 ** 3, "files": [
                video("Show.S02E01.mkv"), video("Show.S02E01.sample.mkv", 1024 ** 2)]},
            "c" * 40: {"size": 4 * 1024 ** 3, "files": [video("Show.S02E01.mkv"), video("Show.S02E02.mkv")]},
        }

        class TorBox(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"data": cached}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), TorBox)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        streams = []
        for h in "abcd":
            s = stream()
            s["streamData"]["torrent"]["infoHash"] = h * 40
            streams.append(s)
        with patch.dict(adapter["CONFIG"], tb_key="test",
                        torbox_api=f"http://127.0.0.1:{server.server_port}"):
            items = adapter["reveal_packs"](adapter["aiostreams_items"](streams))
        by_hash = {i["infohash"]: i for i in items}
        self.assertEqual(by_hash["a" * 40]["title"], "Show S01-S03 [RiCK]")
        self.assertEqual(by_hash["a" * 40]["size"], 300 * 1024 ** 3)
        self.assertEqual(by_hash["b" * 40]["title"], "Show.S01E08.1080p.mkv")  # one video + sample
        self.assertNotIn("c" * 40, by_hash)  # several videos, no pack name to report
        self.assertIn("d" * 40, by_hash)  # not on TorBox: unchanged

    def test_pack_without_size_gets_it_from_torbox(self):
        items = [{"title": "Show S02", "infohash": "e" * 40, "size": 0, "seeders": 1000,
                  "providers": {"torbox"}, "single": False}]
        contents = {"e" * 40: ("Show S02", 12 * 1024 ** 3, 8)}
        with patch.dict(adapter["CONFIG"], tb_key="test"), \
                patch.dict(adapter["reveal_packs"].__globals__, torbox_contents=lambda hashes: contents):
            self.assertEqual(adapter["reveal_packs"](items)[0]["size"], 12 * 1024 ** 3)

    def test_explicit_latino_filename_overrides_generic_spanish_label(self):
        s = stream()
        s["streamData"]["filename"] = "Show.S01E09.1080p.dual-lat.mp4"
        s["streamData"]["parsedFile"]["languages"] = ["Spanish", "English"]
        title = adapter["aiostreams_items"]([s])[0]["title"]
        self.assertIn("[LATINO]", title)
        self.assertNotIn("[SPANISH]", title)

    def test_dublado_is_not_tagged_spanish(self):
        s = stream()
        s["streamData"]["filename"] = "South Park S02 720p Dublado - Filmes Beta.mkv"
        s["streamData"]["parsedFile"]["languages"] = ["Spanish", "Portuguese"]
        self.assertNotIn("[SPANISH]", adapter["aiostreams_items"]([s])[0]["title"])

    def test_groups_known_for_untagged_dubs(self):
        tags = adapter["language_tags"]("[A&C] Fullmetal Alchemist Brotherhood [BDRip 1080p] [Multi-Audio]", True, False)
        self.assertEqual(tags, " [LATINO]")
        olympus = "Naruto.Shippuden.S01.1080p.AMZN.WEB-DL.DDP2.0.H.264.DUAL-OLYMPUS"
        self.assertNotIn("[SPANISH]", adapter["language_tags"](olympus, True, False))

    def test_torrentio_spain_flag_does_not_make_a_lat_pack_castilian(self):
        tags = adapter["language_tags"]("South.Park.1997.S01-S09.1080p.WEB-DL.LAT.ENG", True, False)
        self.assertEqual(tags, " [LATINO]")
        self.assertEqual(adapter["language_tags"]("Show.S01.1080p.Castellano", True, False), " [SPANISH]")

    def test_words_containing_lat_are_not_latino(self):
        for name in ("Show.S01E01.The.Latest.1080p.mkv", "Platoon.1986.1080p.mkv", "Show.S01E01.Plata.1080p.mkv"):
            self.assertIsNone(adapter["LATINO_AUDIO"].search(name), name)

    def test_pack_identity_and_size_are_preserved(self):
        s = stream()
        s["streamData"].update(folderName="Show.S01.1080p", folderSize=9999)
        s["streamData"]["parsedFile"]["seasonPack"] = True
        items = adapter["aiostreams_items"]([s])
        self.assertEqual(items[0]["title"], "Show.S01.1080p")
        self.assertEqual(items[0]["size"], 9999)
        del s["streamData"]["folderName"]
        self.assertEqual(adapter["aiostreams_items"]([s]), [])

    def test_uncached_duplicate_does_not_hide_cached_release(self):
        s = stream()
        uncached = copy.deepcopy(s)
        uncached["streamData"]["service"]["cached"] = False
        self.assertEqual(len(adapter["aiostreams_items"]([uncached, s, s])), 1)

    def test_rss_and_absolute_queries_do_not_call_upstream(self):
        search = adapter["aiostreams_search"]
        with patch.dict(adapter["CONFIG"], aiostreams_manifest="https://example.test/manifest.json"):
            with patch.dict(search.__globals__, fetch_json=lambda *a: self.fail("Unexpected upstream call")):
                self.assertEqual(search({"t": "search"})[0], [])
                self.assertEqual(search({"t": "tvsearch", "imdbid": "123", "ep": "148"})[0], [])

    def test_arr_connection_probe_with_zero_offset_and_categories(self):
        server = adapter["ThreadingHTTPServer"](("127.0.0.1", 0), adapter["Handler"])
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.dict(adapter["CONFIG"], aiostreams_manifest="https://example.test/manifest.json"):
                for category in [2000, 5000]:
                    url = (f"http://127.0.0.1:{server.server_port}/aiostreams/api"
                           f"?t=search&cat={category}&offset=0&limit=100")
                    with urllib.request.urlopen(url) as response:
                        root = ET.fromstring(response.read())
                    self.assertEqual(len(root.findall("./channel/item")), 1)
                    self.assertEqual(root.findtext("./channel/item/category"), str(category))
                    self.assertNotIn("S01", root.findtext("./channel/item/title"))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
