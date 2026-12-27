"""The songs Soulbeet filed with no album get their release: only the same track by the same artist
counts, the release it first came out on is taken, the list tells what would change and what not,
and the real run writes that list after both databases and the tags are backed up."""
import contextlib
import io
import re
import runpy
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
albums = runpy.run_path(str(ROOT / 'scripts/music-albums.py'))


def plugin():
    """The beets plugin, read with stand-ins for beets and mediafile, which only Soulbeet's image has."""
    names = {'beets': ['config'], 'beets.autotag': ['TrackInfo'], 'beets.autotag.distance': ['track_distance'],
             'beets.library': ['Item'], 'beets.plugins': ['BeetsPlugin', 'find_plugins'], 'beets.ui': ['Subcommand'],
             'beets.util': ['syspath'], 'mediafile': ['Image', 'ImageType', 'MediaFile']}
    stand_ins = {}
    for module, attributes in names.items():
        stand_ins[module] = types.ModuleType(module)
        for attribute in attributes:
            setattr(stand_ins[module], attribute, type(attribute, (), {}))
    with mock.patch.dict(sys.modules, stand_ins):
        return runpy.run_path(str(ROOT / 'services/soulbeet/singlealbum.py'))


singlealbum = plugin()


def track(title, artist='Rowan', length=400.0):
    return {'title': title, 'artist': artist, 'length': length}


class SameTrackTests(unittest.TestCase):
    def same(self, song, title, artist='Rowan', length=400.0):
        return singlealbum['same_track'](song, title, artist, length)

    def test_the_same_title_and_artist_count_whatever_the_case_and_an_original_mix(self):
        self.assertTrue(self.same(track('NIGHT TRAIN'), 'Night Train (Original Mix)'))
        self.assertTrue(self.same(track('Night Train'), 'Night Train', 'Rowan, Birch', 402))

    def test_the_artist_named_before_the_title_is_not_part_of_it(self):
        self.assertTrue(self.same(track('ROWAN (NIGHT TRAIN)'), 'Night Train'))
        self.assertTrue(self.same(track('Rowan — Night Train', 'Ash, Rowan'), 'Night Train'))

    def test_another_song_of_the_artist_does_not(self):
        self.assertFalse(self.same(track('Night Train'), 'Dark Train'))
        self.assertFalse(self.same(track('ROWAN (NIGHT TRAIN)'), 'Back To Rowan'))

    def test_an_edit_or_a_remix_is_not_the_track_it_was_made_of(self):
        self.assertFalse(self.same(track('Night Train (Birch Edit)'), 'Night Train'))
        self.assertFalse(self.same(track('Night Train'), 'Night Train (Birch Remix)'))

    def test_an_artist_of_one_letter_words_is_known_by_the_whole_name(self):
        self.assertTrue(self.same(track('Floor Invaders', 'O.B.I.'), 'Floor Invaders', 'O.B.I.'))
        self.assertTrue(self.same(track('Funk', 'Rowan & M.I.T.A.'), 'Funk', 'M.I.T.A.'))
        self.assertFalse(self.same(track('Funk', 'M.I.T.A.'), 'Funk', 'M.I.A.'))

    def test_another_artist_with_that_title_does_not(self):
        self.assertFalse(self.same(track('Night Train'), 'Night Train', 'Artificial Intelligence'))
        self.assertFalse(self.same(track('Get Down', 'Gusta x K.ONE'), 'Get Down', 'X-Coast'))
        self.assertFalse(self.same(track('Revolution', 'Unknown Artist'), 'Revolution', '[unknown]'))

    def test_another_length_does_not_and_no_length_found_leaves_it_to_the_rest(self):
        self.assertFalse(self.same(track('Night Train'), 'Night Train', length=370))
        self.assertTrue(self.same(track('Night Train'), 'Night Train', length=None))


class FirstReleaseTests(unittest.TestCase):
    def release(self, title, date, status='Official', kinds=(), artist='Rowan'):
        return {'title': title, 'date': date, 'status': status, 'artist_credit': [{'name': artist}],
                'release_group': {'secondary_types': list(kinds)}}

    def test_musicbrainz_takes_the_artists_earliest_release_that_gathers_no_others(self):
        releases = [self.release('Best Of', '2009', kinds=['Compilation']),
                    self.release('Sampler', '2010', artist='Various Artists'),
                    self.release('Bootleg', '2010', status='Bootleg'),
                    self.release('Rails EP', '2012'), self.release('Night Train', '2011')]
        self.assertEqual(singlealbum['earliest'](releases, 'Rowan')['title'], 'Night Train')

    def test_a_release_a_search_names_no_artist_for_is_the_recordings_artists(self):
        unnamed = {**self.release('Night Train', '2011'), 'artist_credit': []}
        releases = [self.release('Sampler', '2010', artist='Various Artists'), unnamed]
        self.assertEqual(singlealbum['earliest'](releases, 'Rowan', 'Rowan')['title'], 'Night Train')

    def test_beatport_puts_compilations_last_then_the_earliest_first(self):
        import datetime
        order = sorted([('Compilation', datetime.date(2010, 1, 1)), ('EP', datetime.date(2020, 1, 1)),
                        ('Single', datetime.date(2019, 1, 1)), ('EP', None)], key=lambda r: singlealbum['first'](*r))
        self.assertEqual([kind for kind, _ in order], ['Single', 'EP', 'EP', 'Compilation'])


class FillTests(unittest.TestCase):
    tags = {'album': 'Rails', 'albumartist': 'Rowan', 'year': 2012, 'month': 3, 'day': 5, 'label': 'Ash'}

    def test_album_and_album_artist_always_and_the_rest_where_the_song_has_none(self):
        self.assertEqual(singlealbum['fill']({'album': '', 'label': 'Own'}, self.tags),
                         {'album': 'Rails', 'albumartist': 'Rowan', 'year': 2012, 'month': 3, 'day': 5})

    def test_a_song_with_no_year_takes_the_releases_date_whole(self):
        self.assertEqual(singlealbum['fill']({'month': 7, 'day': 9}, {'album': 'Rails', 'year': 2012}),
                         {'album': 'Rails', 'year': 2012, 'month': 0, 'day': 0})

    def test_a_song_with_a_year_keeps_its_whole_date(self):
        self.assertEqual(singlealbum['fill']({'year': 2019, 'month': 0}, self.tags),
                         {'album': 'Rails', 'albumartist': 'Rowan', 'label': 'Ash'})


def song(album='', album_id=None, artist='Rowan', title='Track', path='Rowan/Track.mp3', mb_trackid='1'):
    return {'album': album, 'album_id': album_id, 'artist': artist, 'title': title, 'path': path,
            'mb_trackid': mb_trackid}


def found(id, distance, source='Beatport'):
    return {'id': id, 'artist': 'Rowan', 'title': f'Track {id}', 'source': source, 'distance': distance,
            'matched': {'artist': 'Rowan', 'title': f'Track {id}'}, 'tags': {'album': f'EP {id}', 'albumartist': 'Rowan'},
            'cover': {'beatport_track': str(id)}}


class Server:
    def __init__(self, songs, lines, plan=None):
        self.songs_, self.lines, self.plan_, self.done = songs, lines, plan, []
        self.plan = Path('albums-plan.json')

    def songs(self):
        return self.songs_

    def backup(self, stamp, songs):
        self.done.append(('backup', sorted(songs)))
        return []

    def singlealbum(self, plan=None):
        self.done.append(('singlealbum', plan and [line['id'] for line in plan]))
        yield from self.lines

    def read_plan(self):
        return self.plan_

    def save(self, name, data):
        self.done.append(('save', name.split('-')[0], [line['id'] for line in data]))
        return name

    def rescan(self):
        self.done.append(('rescan',))


def run(argv, server):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        albums['main'](argv, server)
    return out.getvalue()


class LookupTests(unittest.TestCase):
    songs = {1: song(), 2: song(), 3: song(), 4: song('Rails', 7)}
    lines = [found(1, 0.0), found(2, 0.21, 'MusicBrainz'), {'id': 3, 'artist': 'Ash', 'title': 'Gone'}]

    def test_it_counts_the_songs_with_no_album_and_where_each_release_came_from(self):
        out = run([], Server(self.songs, self.lines))
        self.assertIn('4 songs, 3 of them with no album.', out)
        self.assertIn('A release found for 2: 1 from Beatport, 1 from MusicBrainz.', out)
        self.assertIn('Left alone: 1 that have an album, 1 with no release found.', out)
        self.assertIn('[3] Ash - Gone', out.split('No release found with confidence for 1')[1])

    def test_it_only_looks_up_and_keeps_what_it_found_for_the_real_run(self):
        server = Server(self.songs, self.lines)
        run([], server)
        self.assertEqual(server.done, [('singlealbum', None), ('save', 'albums', [1, 2, 3])])

    def test_the_least_sure_come_first_and_stop_at_twenty(self):
        out = run([], Server({i: song(title=f'Track {i}') for i in range(30)}, [found(i, i / 100) for i in range(30)]))
        listed = re.findall(r'^\s+(\d\.\d\d)\s+\[(\d+)\]', out, re.M)
        self.assertEqual(len(listed), 20)
        self.assertEqual((listed[0], listed[-1]), (('0.29', '29'), ('0.10', '10')))


class GroupTests(unittest.TestCase):
    def test_songs_from_before_soulbeet_are_told_apart_with_what_is_wrong_and_what_a_match_fixes(self):
        songs = {1: song(title='Rowan - Track 1', path='Rowan/Non-Album/a.mp3', mb_trackid=''),
                 2: song(artist='Unknown Artist', title='Gone (PREMIERE)', path='x/b.mp3', mb_trackid=''),
                 3: song(title='Track 3', path='Rowan/c.flac')}
        lines = [{**found(1, 0.3), 'title': 'Rowan - Track 1'}, {'id': 2, 'artist': 'Unknown Artist', 'title': 'Gone (PREMIERE)'}, found(3, 0.0)]
        with mock.patch('pathlib.Path.read_text', return_value='aa\t./Rowan/Non-Album/a.mp3\nbb\t./x/b.mp3\n'):
            out = run(['--migrated', 'imported.tsv'], Server(songs, lines))
        before, after = out.split('Came in before Soulbeet: 2 songs.')[1].split('Filed by Soulbeet: 1 songs.')
        for said in ('2 with no album', '2 with no Beatport or MusicBrainz id', '1 with the artist inside the title',
                     '1 with no artist', "1 with words that are not the title's",
                     'The lookup gives 1 of the 2 with no album their release.',
                     '[1] Rowan - Rowan - Track 1  ->  Rowan - Track 1', 'left as they are:\n    [2] Unknown Artist'):
            self.assertIn(said, before)
        self.assertIn('The lookup gives 1 of the 1 with no album their release.', after)
        self.assertNotIn('another title', after)


class TitleTests(unittest.TestCase):
    def test_the_artist_inside_the_title_is_its_whole_name_first_or_before_a_separator(self):
        inside = albums['inside']
        self.assertTrue(inside('Phil Berg — Iso', 'HATE, Phil Berg'))
        self.assertTrue(inside('DAVID MOLEON (SIN PERDON)', 'David Moleon'))
        self.assertFalse(inside('The Day Is My Enemy', 'The Prodigy'))
        self.assertFalse(inside('DJ Tool', 'DJ Rush'))
        self.assertFalse(inside('Sonata - Allegro', 'Rowan'))

    def test_words_that_are_not_the_titles_leave_real_titles_alone(self):
        junk = albums['JUNK']
        for title in ('93 HARDCORE (MASTER FINAL V9)', 'Hold (HUJUS Edit) *FREE DOWNLOAD*', 'Technologic 143',
                      'T-PREMIERE: Eonia', 'Exit (Bandcamp)', 'Night Train [RAILS001]'):
            self.assertTrue(junk.search(title), title)
        for title in ('Room 101', 'Acid 303', 'Track V2 Remix', 'Song [Remastered]', 'Master of Puppets',
                      'The Final Countdown', 'Untitled 02'):
            self.assertFalse(junk.search(title), title)


class Setting:
    """beets' settings, every one of them on."""

    def __getitem__(self, key):
        return self

    def get(self, kind=None):
        return True


class WriteTests(unittest.TestCase):
    """The plugin writes the album tags alone, with beets' ID3 version, and stores them after."""

    class Item(dict):
        path, mtime, stored = '/music/a.mp3', 0, False

        def update(self, tags):
            dict.update(self, tags)

        def current_mtime(self):
            return 7

        def store(self):
            self.stored = True

    def test_the_tags_and_a_cover_go_to_the_file_then_to_the_library(self):
        opened = []

        class File:
            images = []

            def __init__(self, path, id3v23=False):
                opened.append((path, id3v23))

            def save(self):
                opened.append('saved')
        plugin = singlealbum['SingleAlbumPlugin']()
        item = self.Item(album='', year=2019)
        with mock.patch.dict(plugin.write.__globals__, {'MediaFile': File, 'config': Setting(), 'syspath': str,
                                                         'Image': lambda **kw: kw, 'ImageType': mock.Mock()}), \
                mock.patch.object(plugin, 'cover', return_value=b'jpeg'):
            added = plugin.write(item, {'album': 'Rails', 'albumartist': 'Rowan', 'year': 2012}, {'beatport_track': 1})
        self.assertEqual(opened, [('/music/a.mp3', True), 'saved'])
        self.assertTrue(added)
        self.assertEqual((item['album'], item['albumartist'], item['year'], item.mtime, item.stored),
                         ('Rails', 'Rowan', 2019, 7, True))


class ImportTests(unittest.TestCase):
    """At import, a single with no album gets its release; one that came with its album and no cover
    gets that release's cover, and nothing else."""

    class Item(WriteTests.Item):
        __getattr__ = dict.get

    def imported(self, album, release, pictures=(), beatport_art=None):
        """What the import writes to the file of a single of that album, found on that release."""
        written = []

        class File:
            def __init__(self, path, id3v23=False):
                self.__dict__['images'] = list(pictures)

            def __setattr__(self, key, value):
                written.append((key, value))

            def save(self):
                written.append('saved')
        plugin = singlealbum['SingleAlbumPlugin']()
        item = self.Item(album=album, albumartist='Rowan' if album else '', year=2019, artist='Rowan',
                         title='Night Train', **({'data_source': 'Beatport'} if beatport_art is not None else {}))
        beatport4 = types.SimpleNamespace(name='beatport4', config={'art': types.SimpleNamespace(get=lambda: beatport_art)})
        found = {'tags': {'album': release, 'albumartist': 'Rowan, Ash', 'year': 2012, 'label': 'Ash'},
                 'cover': {'beatport_track': 1}}
        task = types.SimpleNamespace(is_album=False, imported_items=lambda: [item])
        with mock.patch.dict(plugin.imported.__globals__, {'MediaFile': File, 'config': Setting(), 'syspath': str,
                                                            'Image': lambda **kw: kw['data'], 'ImageType': mock.Mock(),
                                                            'find_plugins': lambda: [beatport4]}), \
                mock.patch.object(plugin, 'find', return_value=found), \
                mock.patch.object(plugin, 'cover', return_value=b'jpeg'):
            plugin.imported(None, task)
        return written, dict(item)

    def test_a_single_with_its_album_and_no_cover_gets_the_releases_cover_alone(self):
        written, item = self.imported('NIGHT TRAIN (EP)', 'Night Train EP')
        self.assertEqual(written, [('images', [b'jpeg']), 'saved'])
        self.assertEqual(item, {'album': 'NIGHT TRAIN (EP)', 'albumartist': 'Rowan', 'year': 2019, 'artist': 'Rowan',
                                'title': 'Night Train'})

    def test_a_single_of_another_album_than_the_release_found_is_left_as_it_came(self):
        written, item = self.imported('Rails', 'Night Train EP')
        self.assertEqual(written, [])
        self.assertEqual(item['album'], 'Rails')

    def test_a_single_with_its_album_and_a_cover_is_left_as_it_came(self):
        self.assertEqual(self.imported('Night Train EP', 'Night Train EP', pictures=[b'own'])[0], [])

    def test_a_beatport_match_is_left_to_beatport4_when_it_embeds_covers(self):
        self.assertEqual(self.imported('Night Train EP', 'Night Train EP', beatport_art=True)[0], [])
        written, _ = self.imported('Night Train EP', 'Night Train EP', beatport_art=False)
        self.assertEqual(written, [('images', [b'jpeg']), 'saved'])

    def test_a_single_with_no_album_still_gets_the_releases_tags_and_cover(self):
        written, item = self.imported('', 'Night Train EP')
        self.assertEqual(written, [('album', 'Night Train EP'), ('albumartist', 'Rowan, Ash'), ('label', 'Ash'),
                                   ('images', [b'jpeg']), 'saved'])
        self.assertEqual((item['album'], item['year']), ('Night Train EP', 2019))


class ApplyTests(unittest.TestCase):
    def test_the_real_run_backs_up_then_writes_the_list_without_the_songs_left_alone(self):
        server = Server({1: song(), 2: song(), 3: song()}, [{'id': 1, 'cover': True}, {'id': 3, 'cover': False}],
                        plan=[found(1, 0.0), found(2, 0.1), found(3, 0.2)])
        out = run(['--apply', '--leave', '2'], server)
        self.assertEqual(server.done, [('backup', [1, 3]), ('singlealbum', [1, 3]), ('save', 'albums', [1, 3]),
                                       ('rescan',)])
        self.assertIn('Wrote the release of 2 songs, with a cover added to 1.', out)


class OverlayTests(unittest.TestCase):
    def test_soulbeet_loads_the_plugin_from_where_the_module_mounts_it(self):
        compose = (ROOT / 'stacks/music-requests/compose.yaml').read_text()
        mount = re.search(r'\.\./\.\./services/soulbeet:(\S+):ro', compose).group(1)
        overlay = (ROOT / 'services/soulbeet/beets.yaml').read_text()
        self.assertIn(f'BEETS_CONFIG_OVERLAY: {mount}/beets.yaml', compose)
        self.assertIn(mount, re.search(r'^pluginpath: \[(.*)\]$', overlay, re.M).group(1).split(', '))
        plugins = re.search(r'^plugins: (.*)$', overlay, re.M).group(1).split()
        self.assertTrue({'musicbrainz', 'singlealbum'} <= set(plugins))


if __name__ == '__main__':
    unittest.main()
