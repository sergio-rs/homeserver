"""A playlist is imported through Soulbeet with the videos people uploaded read right: which
tracks get their artist back from the title, which go under the name the music has them, and what
Soulbeet is asked for."""
import contextlib
import io
import runpy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
music = runpy.run_path(str(ROOT / 'scripts/music-import.py'))


def track(artist, title, album=None, index=0):
    found = {'index': index, 'artist': artist, 'title': title, 'duration_s': 300, 'match_status': 'missing'}
    return {**found, 'album': album} if album else found


def song(artist, title, duration=300):
    return {'artist': artist, 'title': title, 'duration': duration}


class Soulbeet:
    def __init__(self, tracks):
        self.tracks, self.asked = tracks, []

    def call(self, path, body):
        self.asked.append((path, body))
        if path.endswith('preview'):
            return {'title': 'Night', 'tracks': self.tracks}
        return {'playlist_name': body['req']['target']['name'], 'already_in_library': 1,
                'queued_for_download': 1, 'already_running': 0, 'refused': 0}


class CreditedTests(unittest.TestCase):
    def read(self, *args, **kwargs):
        found = music['credited'](track(*args, **kwargs))
        return found['artist'], found['title']

    def test_a_video_a_person_uploaded_gets_the_artist_its_title_holds(self):
        self.assertEqual(self.read('OvKeS', 'Reeko - Controlled Noise'), ('Reeko', 'Controlled Noise'))

    def test_a_catalogue_number_and_a_side_after_the_title_are_dropped(self):
        self.assertEqual(self.read('HATE', 'Reeko - Psychiatric Hospital [MD22]'), ('Reeko', 'Psychiatric Hospital'))
        self.assertEqual(self.read('sanelbestxxx', 'Or - Geminis (B1)'), ('Or', 'Geminis'))

    def test_a_remix_in_the_title_stays(self):
        self.assertEqual(self.read('Ash', 'Rowan - Night Train (Birch Remix) [NT01]'),
                         ('Rowan', 'Night Train (Birch Remix)'))

    def test_a_track_with_an_album_is_left_as_it_is(self):
        self.assertEqual(self.read('Rowan', 'Night - Train', album='Rails'), ('Rowan', 'Night - Train'))

    def test_a_title_without_an_artist_in_it_is_left_as_it_is(self):
        self.assertEqual(self.read('Rowan', 'Night Train'), ('Rowan', 'Night Train'))
        self.assertEqual(self.read('Rowan', ' - [NT01]'), ('Rowan', ' - [NT01]'))


class OwnedTests(unittest.TestCase):
    def read(self, wanted, *songs):
        found = music['owned'](wanted, list(songs))
        return found['artist'], found['title']

    def test_a_track_the_music_has_under_another_spelling_takes_that_name(self):
        self.assertEqual(self.read(track('Franz Jäger', 'Thorn'), song('Franz Jager', 'Thorn')), ('Franz Jager', 'Thorn'))
        self.assertEqual(self.read(track('Ash & Birch', 'Nebula'), song('Ash', 'Nebula (Original) feat. Birch', 302)),
                         ('Ash', 'Nebula (Original) feat. Birch'))

    def test_another_length_another_artist_or_a_remix_is_not_it(self):
        wanted = track('Rowan', 'Night Train')
        for other in (song('Rowan', 'Night Train', 305), song('Ash', 'Night Train'),
                      song('Rowan', 'Night Train (Birch Remix)'), song('Rowan', 'Night')):
            self.assertEqual(self.read(wanted, other), ('Rowan', 'Night Train'))

    def test_a_remix_the_title_names_is_it(self):
        self.assertEqual(self.read(track('Rowan & Ash', 'Night Train (Birch Remix)'),
                                   song('Ash, Rowan', 'Night Train (Birch remix)')),
                         ('Ash, Rowan', 'Night Train (Birch remix)'))


class ImportTests(unittest.TestCase):
    def run_it(self, *argv):
        soulbeet = Soulbeet([{**track('Rowan', 'Night Train', album='Rails'), 'match_status': 'in_library'},
                             track('OvKeS', 'Reeko - Controlled Noise', index=1)])
        out, searched = io.StringIO(), []

        def navidrome(method, **params):
            searched.append(params['query'])
            return {'searchResult3': {'song': [song('REEKO', 'Controlled Noise', 301)]}}
        with contextlib.redirect_stdout(out):
            code = music['main'](['https://music.example/list', *argv], soulbeet, navidrome)
        self.assertEqual(searched, ['controlled noise'])
        return code, soulbeet.asked, out.getvalue()

    def test_soulbeet_is_asked_for_the_tracks_in_order_with_the_artist_read_right(self):
        code, asked, out = self.run_it()
        self.assertEqual(code, 0)
        self.assertEqual(asked[1], ('/api/playlists/import/commit', {'req': {
            'target': {'kind': 'create', 'name': 'Night'},
            'tracks': [{'artist': 'Rowan', 'title': 'Night Train', 'album': 'Rails', 'duration_s': 300},
                       {'artist': 'REEKO', 'title': 'Controlled Noise', 'duration_s': 301}]}}))
        self.assertIn('OvKeS: Reeko - Controlled Noise  ->  REEKO: Controlled Noise', out)

    def test_another_name_is_used_when_given(self):
        self.assertEqual(self.run_it('--name', 'Late')[1][1][1]['req']['target']['name'], 'Late')

    def test_a_dry_run_shows_the_tracks_and_imports_nothing(self):
        code, asked, out = self.run_it('--dry-run')
        self.assertEqual((code, len(asked)), (0, 1))
        self.assertIn('REEKO: Controlled Noise', out)


if __name__ == '__main__':
    unittest.main()
