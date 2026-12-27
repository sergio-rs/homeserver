"""Availability policy: cached torrents need no seeders; uncached ones must not be queued."""
import runpy
import unittest
from pathlib import Path
from unittest.mock import patch


adapter = runpy.run_path(str(Path(__file__).resolve().parents[1] / "services/torznab-torrentio/app.py"))


class CachePolicyTests(unittest.TestCase):
    def test_cached_zero_seeder_release_survives_uncached_duplicate(self):
        streams = [
            {"name": "[RD Download]", "infoHash": "a" * 40, "title": "Show S01E01 1080p\n👤 50"},
            {"name": "[RD+]", "infoHash": "a" * 40, "title": "Show S01E01 1080p\n👤 0"},
            {"name": "[RD Download]", "infoHash": "b" * 40, "title": "Show S01E01 2160p\n👤 99"},
        ]
        with patch.dict(adapter["CONFIG"], rd_key="test", cached_only=True):
            items = adapter["streams_to_items"](streams)
        self.assertEqual([i["infohash"] for i in items], ["a" * 40])
        self.assertEqual(items[0]["seeders"], adapter["CACHED_SEEDER_BOOST"])

    def test_torbox_cache_counts_and_is_remembered_per_torrent(self):
        streams = [
            {"name": "[RD+]", "infoHash": "a" * 40, "title": "Show S01E01 1080p\n👤 0"},
            {"name": "[TB+]", "infoHash": "a" * 40, "title": "Show S01E01 1080p\n👤 0"},
            {"name": "[TB+]", "infoHash": "b" * 40, "title": "Show S01E01 2160p\n👤 0"},
            {"name": "[TB download]", "infoHash": "c" * 40, "title": "Show S01E01 720p\n👤 9"},
        ]
        with patch.dict(adapter["CONFIG"], rd_key="", tb_key="test", cached_only=True):
            items = adapter["streams_to_items"](streams)
        self.assertEqual([i["providers"] for i in items], [{"realdebrid", "torbox"}, {"torbox"}])

    def test_no_account_keeps_public_search_results(self):
        with patch.dict(adapter["CONFIG"], rd_key="", cached_only=True):
            items = adapter["streams_to_items"]([
                {"name": "Torrentio", "infoHash": "b" * 40, "title": "Show S01E01 1080p"}])
        self.assertEqual(len(items), 1)

    def test_cache_filter_can_be_disabled(self):
        with patch.dict(adapter["CONFIG"], rd_key="test", cached_only=False):
            items = adapter["streams_to_items"]([
                {"name": "[RD Download]", "infoHash": "b" * 40, "title": "Show S01E01 1080p"}])
        self.assertEqual(len(items), 1)


class ResponseCacheTests(unittest.TestCase):
    def test_storing_a_response_drops_expired_ones(self):
        cache, ttl = adapter["_cache"], adapter["CACHE_SECONDS"]
        with patch.dict(cache, clear=True):
            adapter["cache_store"]("old search", 1000, {})
            adapter["cache_store"]("recent search", 1000 + ttl - 1, {})
            adapter["cache_store"]("new search", 1000 + ttl, {})
            self.assertEqual(sorted(cache), ["new search", "recent search"])


if __name__ == "__main__":
    unittest.main()
