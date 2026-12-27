"""Absolute anime searches must resolve a unique series and real episode."""
import os
import runpy
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import patch

with mock.patch.dict(os.environ, {"MEDIA_LANGUAGE": "es"}):  # the Spanish tags
    app = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'services/torznab-torrentio/app.py'))
series = {'id': 4, 'title': 'One Piece', 'seriesType': 'anime',
          'imdbId': 'tt0388629', 'tvdbId': 81797}
episode = {'absoluteEpisodeNumber': 1180, 'seasonNumber': 23, 'episodeNumber': 25}


class AnimeTests(unittest.TestCase):
    def setUp(self):
        self.config = patch.dict(app['CONFIG'], sonarr_key='test', aiostreams_manifest='https://example.test/manifest.json')
        self.config.start()
        self.addCleanup(self.config.stop)
        self.globals = app['anime_stream_id'].__globals__
        self.library = [series]
        self.patch = patch.dict(self.globals, sonarr_json=lambda path: self.library if path == 'series' else [episode])
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_absolute_title_and_id_queries(self):
        for params in [{'q': 'One Piece 1180'}, {'tvdbid': '81797', 'q': '1180'},
                       {'imdbid': '0388629', 'ep': '1180'}]:
            self.assertEqual(app['anime_stream_id'](params), 'tt0388629:23:25')

    def test_unknown_ambiguous_and_non_anime_are_rejected(self):
        for params in [{'q': 'One Piece 9999'}, {'q': 'Other Show 1180'},
                       {'tvdbid': '1', 'q': '1180'}, {'q': '1180'}]:
            self.assertIsNone(app['anime_stream_id'](params))
        self.library.append(dict(series, id=5, imdbId='tt9999999'))
        self.assertIsNone(app['anime_stream_id']({'q': 'One Piece 1180'}))
        self.library[:] = [dict(series, seriesType='standard')]
        self.assertIsNone(app['anime_stream_id']({'q': 'One Piece 1180'}))

    def test_yearless_alias_can_resolve_but_cannot_choose_a_remake(self):
        self.library[:] = [dict(series, title='Hunter x Hunter (2011)', alternateTitles=[])]
        self.assertEqual(app['anime_stream_id']({'q': 'Hunter x Hunter 1180'}), 'tt0388629:23:25')
        self.library.append(dict(series, title='Hunter x Hunter (1999)', id=5))
        self.assertIsNone(app['anime_stream_id']({'q': 'Hunter x Hunter 1180'}))

    def test_both_providers_receive_seasonal_id(self):
        params = {'t': 'search', 'cat': '5070', 'q': 'One Piece 1180'}
        with patch.dict(self.globals, torrentio_streams=lambda kind, sid: self.assertEqual((kind, sid), ('series', 'tt0388629:23:25')) or []):
            self.assertEqual(app['search'](params), ([], 5070))
        urls = []
        with patch.dict(self.globals, fetch_json=lambda url, *args: urls.append(url) or {'streams': []}):
            self.assertEqual(app['aiostreams_search'](params), ([], 5070))
        self.assertTrue(urls[0].endswith('/stream/series/tt0388629:23:25.json'))

    def test_unknown_absolute_does_not_fall_back_to_episode_one(self):
        params = {'t': 'tvsearch', 'cat': '5070', 'imdbid': '0388629', 'q': '9999'}
        with patch.dict(self.globals, torrentio_streams=lambda *args: self.fail('Unexpected request'),
                        fetch_json=lambda *args: self.fail('Unexpected request')):
            self.assertEqual(app['search'](params)[0], [])
            self.assertEqual(app['aiostreams_search'](params)[0], [])

    def test_anime_subtitle_flags_do_not_become_audio_tags(self):
        stream = {'name': '[RD+]', 'infoHash': 'a' * 40,
                  'title': 'One Piece - 1180 [1080p][MultiSubs]\n' + app['FLAG_ES']}
        with patch.dict(self.globals, torrentio_streams=lambda *args: [stream]):
            items, _ = app['search']({'t': 'search', 'cat': '5070', 'q': 'One Piece 1180'})
        self.assertNotIn('[SPANISH]', items[0]['title'])
        self.assertIn('MultiSubs', items[0]['title'])

    def test_cached_pack_file_is_named_as_the_requested_episode(self):
        self.library[:] = [dict(series, title='Bleach', year=2004, alternateTitles=[
            {'title': 'Bleach Thousand-Year Blood War', 'sceneSeasonNumber': 17}])]
        target = (self.library[0], {'absoluteEpisodeNumber': 25, 'seasonNumber': 2, 'episodeNumber': 5})
        title = app['pack_episode_title']
        self.assertEqual(title(target, '[Judas] Bleach 001-055 [BD 1080p][Dual-Audio]', '[Judas] Bleach - 025.mkv'),
                         'Bleach - 025 [[Judas] Bleach  [BD 1080p][Dual-Audio]]')
        self.assertEqual(title(target, '[ENTE] Bleach (2004) S01-S08 (E001-E167) [576p]',
                               'S02/[ENTE] Bleach (2004) S02E05 [576p].mkv'),
                         'Bleach - 025 [[ENTE] Bleach (2004)  () [576p]]')
        self.assertIn('[Multi Subs]', title(target, '[Anime Time] Bleach - Season 2 [1080p][Multi Subs]',
                                            'Bleach - 025 - Title.mkv'))
        self.assertNotIn('Season', title(target, 'Bleach - Season 2 [1080p]', 'Bleach - 025.mkv'))
        # Another episode, a season-relative number, a recut and a sequel keep the pack name.
        for filename in ['Bleach - 026.mkv', 'Bleach.S17E05.1080p.mkv', 'Bleach Episode 05.mkv',
                         'BLEACH Kai - Episode 25.mkv', 'Bleach Thousand-Year Blood War - 25.mkv']:
            self.assertIsNone(title(target, 'Pack', filename))

    def test_pack_titles_reach_both_providers_with_the_file_size(self):
        self.library[:] = [dict(series, title='Bleach')]
        params = {'t': 'search', 'cat': '5070', 'q': 'Bleach 1180'}
        stream = {'name': '[RD+]', 'infoHash': 'a' * 40,
                  'title': 'Bleach (Season 1 & 2) [1080p]\nS23/Bleach - 1180.mkv\n\U0001F464 3 \U0001F4BE 400 MB'}
        with patch.dict(self.globals, torrentio_streams=lambda *args: [stream]):
            self.assertEqual(app['search'](params)[0][0]['title'], 'Bleach - 1180 [Bleach ( & 2) [1080p]]')
        data = {'type': 'debrid', 'service': {'id': 'realdebrid', 'cached': True},
                'torrent': {'infoHash': 'b' * 40}, 'folderName': 'Bleach S01-S16 (BD 1080p)',
                'filename': 'Bleach - 1180.mkv', 'size': 5, 'folderSize': 9000,
                'parsedFile': {'seasonPack': True}}
        with patch.dict(self.globals, fetch_json=lambda *args: {'streams': [{'streamData': data}]}):
            item = app['aiostreams_search'](params)[0][0]
        self.assertEqual((item['title'], item['size']), ('Bleach - 1180 [Bleach  (BD 1080p)]', 5))

    def test_nameless_pack_file_is_named_by_its_episode_title(self):
        monster = dict(series, title='Monster', alternateTitles=[])
        target = (monster, {'absoluteEpisodeNumber': 6, 'seasonNumber': 1, 'episodeNumber': 6,
                            'title': 'Disappearance Report'})
        title = app['pack_episode_title']
        filename = 'S01E06 - Disappearance Report - [1080p] - x265 (3.0 Mbps) [spa, jpn, eng] - AC3.2.0.mkv'
        # Sonarr reads "Monster - 006 [S01E06 ..." as a show called "Monster - 006 [".
        for pack in (None, 'S01E02 - Downfall - [1080p] - x265 (3.1 Mbps) [spa, jpn, eng] - AAC.2.0'):
            self.assertEqual(title(target, pack, filename), 'Monster - 006 [Disappearance Report - [1080p] - '
                                                            'x265 (3.0 Mbps) [spa, jpn, eng] - AC3.2.0]')
        # Another episode's title, another episode number or no title at all: not this episode.
        for other in ['S01E06 - Downfall - [1080p].mkv', 'S01E07 - Disappearance Report.mkv', 'S01E06.mkv']:
            self.assertIsNone(title(target, None, other))
        self.assertIsNone(title((monster, dict(target[1], title='')), None, filename))

    def test_nameless_pack_file_reaches_sonarr_with_its_languages(self):
        self.library[:] = [dict(series, title='Monster', alternateTitles=[])]
        episodes = [{'absoluteEpisodeNumber': 6, 'seasonNumber': 1, 'episodeNumber': 6, 'title': 'Disappearance Report'}]
        data = {'type': 'debrid', 'service': {'id': 'torbox', 'cached': True},
                'torrent': {'infoHash': 'c' * 40, 'seeders': 3},
                'filename': 'S01E06 - Disappearance Report - [1080p] - x265 (3.0 Mbps) [spa, jpn, eng] - AC3.2.0.mkv',
                'size': 535295273,
                'parsedFile': {'seasonPack': False, 'languages': ['Spanish', 'Japanese', 'English'],
                               'mediaInfoQuality': 'probe'}}
        with patch.dict(self.globals, sonarr_json=lambda path: self.library if path == 'series' else episodes,
                        fetch_json=lambda *args: {'streams': [{'streamData': data}]}):
            items, category = app['aiostreams_search']({'t': 'search', 'cat': '5070', 'q': 'Monster 6'})
        self.assertEqual(category, 5070)
        self.assertTrue(items[0]['title'].startswith('Monster - 006 ['))
        self.assertIn('[SPANISH]', items[0]['title'])
        self.assertEqual(items[0]['size'], 535295273)

    def test_anime_category_is_advertised(self):
        self.assertIn('id="5070"', app['CAPS'])


if __name__ == '__main__':
    unittest.main()
