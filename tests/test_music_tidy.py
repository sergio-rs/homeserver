"""The music Soulbeet filed is put in order: which tracks make one release, the album artist it
gets, how a track's artists are named, that a pass writes the tags before it moves files, and that
Navidrome reads again the covers of the files that moved."""
import os
import runpy
import sqlite3
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
tidy = runpy.run_path(str(ROOT / 'scripts/music-tidy.py'))
upgrade = runpy.run_path(str(ROOT / 'scripts/music-upgrade.py'))
LIST = tidy['LIST']
NOW = 1_800_000_000
OLD = NOW - 86400
N = iter(range(1, 10_000))


def row(artist, album='', albumartist='', artists='', albumartists='', year=0, month=0, day=0, label='',
        tracktotal=0, added=OLD, title='Track', **more):
    return {'id': next(N), 'title': title, 'artist': artist, 'artists': artists, 'albumartist': albumartist,
            'albumartists': albumartists, 'album': album, 'year': year, 'month': month, 'day': day,
            'label': label, 'tracktotal': tracktotal, 'comp': 0, 'mb_albumid': '', 'mb_albumartistid': '',
            'added': added, **more}


def planned(rows):
    """{id: {field: value}} a pass would write."""
    out = {}
    for ids, fields in tidy['changes'](rows, NOW):
        for id in ids:
            out[id] = fields
    return out


class Releases(unittest.TestCase):
    def test_tracks_of_one_title_that_share_an_artist_make_one_release(self):
        # Nightrun came as three album artists, so three folders and three albums.
        a = row('Disguised', 'Nightrun', year=2026, month=5, day=8, label='Mutual Rytm')
        b = row('Disguised & FANK', 'Nightrun', year=2026, month=5, day=8, label='Mutual Rytm')
        c = row('Disguised', 'Nightrun', albumartist='FANK & Disguised', year=2026, month=5, day=8, tracktotal=8)
        out = planned([a, b, c])
        self.assertEqual({out[r['id']]['albumartist'] for r in (a, b, c)}, {'Disguised'})
        self.assertEqual(out[a['id']]['tracktotal'], 8)
        self.assertEqual(out[c['id']]['label'], 'Mutual Rytm')

    def test_the_same_title_by_other_artists_is_another_release(self):
        a = row('Rowan', 'Evolution', year=2020)
        b = row('Kontain', 'Evolution', year=2024)
        self.assertEqual(planned([a, b]), {})

    def test_the_fullest_date_wins_and_is_given_to_every_track(self):
        a = row('Hertz Collision, Sciahri', 'Axis Mundi', albumartist='Hertz Collision, Sciahri', year=2024, month=12, day=6)
        b = row('Hertz Collision, Sciahri', 'Axis Mundi', albumartist='Hertz Collision, Sciahri', year=2024, month=12, day=6)
        c = row('Sciahri & Hertz Collision', 'Axis Mundi', year=2024)
        out = planned([a, b, c])
        self.assertEqual((out[c['id']]['month'], out[c['id']]['day']), (12, 6))
        self.assertEqual(out[c['id']]['albumartist'], 'Hertz Collision & Sciahri')

    def test_the_album_artist_all_tracks_name_stays_although_not_every_track_is_theirs(self):
        # HERS and JXXXO's EP: some tracks are one of them only.
        tracks = [row('JXXXO', 'Bitacoras EP', albumartist='HERS, JXXXO'),
                  row('HERS', 'Bitacoras EP', albumartist='HERS, JXXXO')]
        out = planned(tracks)
        self.assertEqual({out[r['id']]['albumartist'] for r in tracks}, {'HERS & JXXXO'})
        self.assertEqual(out[tracks[0]['id']]['albumartists'], f'HERS{LIST}JXXXO')

    def test_a_release_whose_tracks_disagree_takes_the_artist_they_all_have(self):
        # Sticky M.A.'s album came with a different album artist on every few tracks.
        everyone = 'Sticky M.A., Evar, 60k Cvndy, Royce Rolo, Wax.dee'
        tracks = [row('Sticky M.A., Wax.dee', 'Stickson', albumartist=everyone),
                  row('Sticky M.A. & Evar', 'Stickson', albumartist='Sticky M.A. & Evar'),
                  row('Sticky M.A.', 'Stickson')]
        self.assertEqual({fields['albumartist'] for fields in planned(tracks).values()}, {'Sticky M.A.'})

    def test_tracks_with_nobody_in_common_are_various_artists_and_a_compilation(self):
        everyone = 'Ferdinger, Echion, LEON SCHANZENBACH, Alex Ranzino, Isaiah'
        tracks = [row('Isaiah', 'Inherit Selection 03', albumartist=everyone),
                  row('LEON SCHANZENBACH, Echion', 'Inherit Selection 03')]
        out = planned(tracks)
        self.assertEqual({(f['albumartist'], f['comp']) for f in out.values()}, {('Various Artists', 1)})

    def test_one_track_of_a_labels_sampler_is_filed_as_various_artists(self):
        one = row('AEMN, BCCO', 'BCCOVA12', albumartist='Conntex, BCCO, Lunarplatz, Tino Machauer, AEMN')
        fields = planned([one])[one['id']]
        self.assertEqual((fields['albumartist'], fields['comp'], fields['mb_albumartistid']),
                         ('Various Artists', 1, tidy['VARIOUS_ID']))

    def test_a_release_still_arriving_waits_for_the_next_pass(self):
        a = row('Disguised', 'Nightrun', albumartist='Disguised')
        b = row('Disguised & FANK', 'Nightrun', albumartist='Disguised & FANK', added=NOW - 60)
        self.assertEqual(planned([a, b]), {})


class Credits(unittest.TestCase):
    def test_beatports_list_of_artists_becomes_one_name_each(self):
        one = row('Akkon, MarAxe, Fenimore')
        self.assertEqual(planned([one])[one['id']], {'artist': 'Akkon, MarAxe & Fenimore',
                                                     'artists': f'Akkon{LIST}MarAxe{LIST}Fenimore'})

    def test_a_track_whose_artists_are_listed_already_is_left_alone(self):
        one = row('Sticky M.A. & Steve Lean', artists=f'Sticky M.A.{LIST}Steve Lean')
        self.assertEqual(planned([one]), {})

    def test_a_tidy_library_has_nothing_to_change(self):
        tracks = [row('Disguised', 'Nightrun', albumartist='Disguised', year=2026, month=5, day=8, tracktotal=8),
                  row('Disguised & FANK', 'Nightrun', albumartist='Disguised', year=2026, month=5, day=8,
                      tracktotal=8, artists=f'Disguised{LIST}FANK')]
        self.assertEqual(planned(tracks), {})

    def test_tracks_that_take_the_same_values_are_written_together(self):
        tracks = [row('Kontain', 'Formless EP', albumartist='Kontain', label='Clergy'),
                  row('Kontain', 'Formless EP'), row('Kontain', 'Formless EP')]
        batches = tidy['changes'](tracks, NOW)
        self.assertEqual([ids for ids, _ in batches], [[tracks[1]['id'], tracks[2]['id']]])


class OwnTitle(unittest.TestCase):
    """A video a channel uploaded comes as "Artist — Title", with the channel among the artists."""

    def test_the_artist_in_front_of_the_title_leaves_it_and_the_channel_leaves_the_credits(self):
        one = row('HATE & Phil Berg', title='Phil Berg — Iso')
        self.assertEqual(planned([one])[one['id']], {'title': 'Iso', 'artist': 'Phil Berg', 'artists': 'Phil Berg'})

    def test_the_same_artists_written_another_way_only_shorten_the_title(self):
        one = row('Dr. G & Edvvin', title='Dr. G x Edvvin – Give It To Me')
        self.assertEqual(planned([one])[one['id']], {'title': 'Give It To Me'})

    def test_a_plain_hyphen_counts_too(self):
        one = row('Regent', title='Regent - Interpolation')
        self.assertEqual(planned([one])[one['id']], {'title': 'Interpolation'})

    def test_a_name_in_front_that_is_none_of_the_tracks_artists_is_left(self):
        # "GOVNAH – Graveyard" by the channel TNT, or a title with a dash of its own.
        tracks = [row('TNT', title='GOVNAH – Graveyard'), row('Rowan', title='Night Train - Part Two'),
                  row('Rowan', title='Rowan-Rowan')]
        self.assertEqual(planned(tracks), {})

    def test_a_remix_named_after_the_dash_keeps_its_whole_title(self):
        one = row('Kontain', title='Formless - Kontain Remix')
        self.assertEqual(planned([one]), {})

    def test_a_fixed_track_joins_its_release_under_its_own_artist(self):
        # Two tracks of one EP, one of them a channel's upload: one release, one album artist.
        a = row('Phil Berg', 'Iso EP', albumartist='Phil Berg', title='Dārin')
        b = row('HATE & Phil Berg', 'Iso EP', title='Phil Berg — Iso')
        out = planned([a, b])
        self.assertEqual((out[b['id']]['title'], out[b['id']]['artist'], out[b['id']]['albumartist']),
                         ('Iso', 'Phil Berg', 'Phil Berg'))

    def test_a_tidied_title_is_left_on_the_next_pass(self):
        one = row('Phil Berg', title='Iso', artists='Phil Berg')
        self.assertEqual(planned([one]), {})


class Library:
    """What a pass asks of beets and Navidrome, in order."""

    def __init__(self, rows, busy=False):
        self.rows_, self.busy_, self.asked = rows, busy, []

    def rows(self):
        return self.rows_

    def busy(self):
        return self.busy_

    def write(self, ids, fields):
        self.asked.append(('write', ids))
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    def rescan(self):
        self.asked.append(('rescan',))

    def move(self):
        self.asked.append(('move',))
        return SimpleNamespace(returncode=0, stdout='Moving 3 items (0 already in place).', stderr='')

    def covers(self):
        self.asked.append(('covers',))
        return 0


class Pass(unittest.TestCase):
    def test_navidrome_reads_the_new_tags_before_any_file_moves(self):
        # So it knows each moved file as the song it was: plays, stars and playlists stay.
        library = Library([row('Akkon, MarAxe')])
        tidy['tidy'](library, NOW, out=lambda *_: None)
        self.assertEqual([step[0] for step in library.asked], ['write', 'rescan', 'move', 'rescan', 'covers'])

    def test_a_pass_with_nothing_to_tidy_still_has_the_covers_read_again(self):
        library = Library([row('Kontain', artists='Kontain')])
        library.move = lambda: library.asked.append(('move',)) or SimpleNamespace(
            returncode=0, stdout='Moving 0 items.', stderr='')
        tidy['tidy'](library, NOW, out=lambda *_: None)
        self.assertEqual(library.asked, [('move',), ('covers',)])

    def test_nothing_changes_while_soulbeet_files_music(self):
        library = Library([row('Akkon, MarAxe')], busy=True)
        tidy['tidy'](library, NOW, out=lambda *_: None)
        self.assertEqual(library.asked, [])

    def test_plan_changes_nothing(self):
        library = Library([row('Akkon, MarAxe')])
        said = []
        self.assertEqual(tidy['tidy'](library, NOW, dry=True, out=said.append), 1)
        self.assertEqual((library.asked, len(said)), ([], 1))


class Covers(unittest.TestCase):
    """Navidrome serves a cover from the file it read it from. A file moved or rewritten since gets
    its placeholder once, which a player keeps: a pass asks for each such cover first."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.env = {'APPDATA_DIR': str(self.folder / 'appdata'), 'MUSIC_SOULBEET_DIR': str(self.folder / 'soulbeet'),
                    'MUSIC_DIR': str(self.folder / 'music')}
        (self.folder / 'appdata/navidrome').mkdir(parents=True)

    def file(self, path, mtime):
        """A file of the music at its path inside Navidrome, last changed at mtime (ns)."""
        on_host = self.folder / ('music' + path.removeprefix('/music/Library') if path.startswith('/music/Library/')
                                 else 'soulbeet' + path.removeprefix('/music'))
        on_host.parent.mkdir(parents=True, exist_ok=True)
        on_host.write_bytes(b'flac')
        os.utime(on_host, ns=(mtime, mtime))

    def navidrome(self, artwork, missing=()):
        """Navidrome's database: its songs and albums, and where it read each one's cover."""
        db = sqlite3.connect(self.folder / 'appdata/navidrome/navidrome.db')
        db.executescript('create table media_file (id text, missing bool default false);'
                         'create table library (id integer, path text);'
                         "insert into library values (1, '/music/user');"
                         'create table album (id text, missing bool default false, library_id integer, embed_art_path text);'
                         'create table item_artwork (item_kind text, item_id text, source text, source_path text,'
                         ' ref_mtime integer);')
        for kind, id, path, mtime, *album_art in artwork:
            if kind == 'mf':
                db.execute('insert into media_file values (?, ?)', (id, id in missing))
            else:  # the song Navidrome takes the album's cover from, in the library /music/user
                db.execute('insert into album values (?, ?, 1, ?)', (id, id in missing, (album_art or [''])[0]))
            db.execute('insert into item_artwork values (?, ?, ?, ?, ?)', (kind, id, 'embedded' if path else '', path, mtime))
        db.commit()
        db.close()

    def asked(self, fails=False):
        server, asked = upgrade['Server'](self.env), []

        def subsonic(method, **params):
            asked.append((method, params))
            if fails:
                raise urllib.error.URLError('connection refused')
            return b'jpeg'
        server.subsonic = subsonic
        server.covers()
        return asked

    def test_only_the_covers_of_files_moved_or_rewritten_since_navidrome_read_them_are_asked_for(self):
        self.file('/music/user/Rowan/Rails/01 Night Bus.flac', 2_000)  # its tags rewritten
        self.file('/music/user/Rowan/Rails/02 Rails.flac', 1_000)
        self.file('/music/Library/Ash/Elm.mp3', 1_000)
        self.navidrome([('mf', 'moved', '/music/user/Rowan/Non-Album/Night Train.flac', 1_000),
                        ('al', 'moved', '/music/user/Rowan/Non-Album/Night Train.flac', 1_000, 'Rowan/Rails/02 Rails.flac'),
                        ('al', 'its song gone', '/music/user/Rowan/Old/Night Train.flac', 1_000, 'Rowan/Old/Night Train.flac'),
                        ('mf', 'rewritten', '/music/user/Rowan/Rails/01 Night Bus.flac', 1_000),
                        ('mf', 'same', '/music/user/Rowan/Rails/02 Rails.flac', 1_000),
                        ('mf', 'own', '/music/Library/Ash/Elm.mp3', 1_000),
                        ('al', 'none', '', 0)])
        self.assertEqual(sorted(self.asked(), key=str), [('getCoverArt', {'id': 'al-moved'}), ('getCoverArt', {'id': 'mf-moved'}),
                                                ('getCoverArt', {'id': 'mf-rewritten'})])

    def test_songs_and_albums_gone_from_the_music_are_left_alone(self):
        self.navidrome([('mf', 'gone', '/music/user/Rowan/Non-Album/Night Train.flac', 1_000),
                        ('al', 'gone', '/music/user/Rowan/Non-Album/Night Train.flac', 1_000, 'Rowan/Rails/02 Rails.flac')],
                       missing={'gone'})
        self.assertEqual(self.asked(), [])

    def test_navidrome_not_answering_leaves_the_pass_to_go_on(self):
        self.navidrome([('mf', 'a', '/music/user/Rowan/a.flac', 1), ('mf', 'b', '/music/user/Rowan/b.flac', 1)])
        self.assertEqual(len(self.asked(fails=True)), 2)
        (self.folder / 'appdata/navidrome/navidrome.db').unlink()
        self.assertEqual(self.asked(), [])


if __name__ == '__main__':
    unittest.main()
