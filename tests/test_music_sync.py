"""A playlist of your music follows a playlist link: which of the link's tracks count as yours,
what Soulbeet is asked for on each pass, and what the phone hears once a batch is whole."""
import contextlib
import io
import json
import runpy
import tempfile
import unittest
import unittest.mock
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sync = runpy.run_path(str(ROOT / 'scripts/music-sync.py'))
URL = 'https://music.example/list'


def track(artist, title, duration=300, status='missing'):
    return {'artist': artist, 'title': title, 'album': 'Rails', 'duration_s': duration, 'match_status': status}


def song(artist, title, duration=300, suffix='flac'):
    return {'artist': artist, 'title': title, 'duration': duration, 'suffix': suffix}


class Soulbeet:
    """gave_up: the titles its import jobs failed on. lossy: what YouTube Music has, title -> seconds."""
    def __init__(self, tracks, made='night', gave_up=(), lossy=None):
        self.tracks, self.made, self.asked, self.queued = tracks, made, [], []
        self.gave_up, self.lossy, self.searched, self.title = gave_up, lossy or {}, [], 'Night'

    def call(self, path, body=None):
        if path.endswith('preview'):
            return {'title': self.title, 'tracks': self.tracks}
        if path.endswith('import/jobs'):
            return [{'batch_id': 'b1', 'artist': t['artist'], 'title': t['title'],
                     'state': 'failed' if t['title'] in self.gave_up else 'done'} for t in self.tracks]
        if path.endswith('search/start'):
            self.searched.append((body['data']['backend'], body['data']['tracks'][0]['title']))
            return body['data']['tracks'][0]['title']
        if path.endswith('search/poll'):
            title = body['input']['search_id']
            return {'state': 'Completed', 'groups': [{'score': 0.8, 'items': [
                {'id': title + '.opus', 'duration': self.lossy[title], 'below_floor': False}]}] if title in self.lossy else []}
        if path.endswith('downloads/queue'):
            self.queued += [item['id'] for item in body['req']['items']]
            return []
        self.asked.append(body['req'])
        return {'playlist_id': self.made, 'batch_id': 'b1'}


class Navidrome:
    def __init__(self, playlists=None, library=()):
        self.playlists, self.library = playlists or {}, list(library)

    def __call__(self, method, **params):
        if method == 'getPlaylists':
            return {'playlists': {'playlist': [{'id': name.lower(), 'name': name} for name in self.playlists]}}
        if method == 'updatePlaylist':
            self.playlists[next(n for n in self.playlists if n.lower() == params['playlistId'])] += [
                found for found in self.library if found['id'] == params['songIdToAdd']]
            return {}
        if method == 'search3':
            return {'searchResult3': {'song': self.library}}
        if method == 'getPlaylist':
            return {'playlist': {'entry': self.playlists[next(n for n in self.playlists if n.lower() == params['id'])]}}
        return {'searchResult3': {}}


class HeldTests(unittest.TestCase):
    def held(self, wanted, *songs):
        return sync['held'](wanted, list(songs)) is not None

    def test_the_same_title_and_length_is_yours(self):
        self.assertTrue(self.held(track('Rowan', 'Night Train'), song('ROWAN', 'Night Train (Original Mix)', 302)))

    def test_a_title_spelled_another_way_is_yours_when_the_artist_agrees(self):
        self.assertTrue(self.held(track('Rowan', 'Beaten Il'), song('Rowan', 'Beaten II')))
        self.assertFalse(self.held(track('Rowan', 'Beaten Il'), song('Ash', 'Beaten II')))

    def test_another_length_or_another_title_is_not(self):
        self.assertFalse(self.held(track('Rowan', 'Night Train'), song('Rowan', 'Night Train', 310)))
        self.assertFalse(self.held(track('Rowan', 'Night Train'), song('Rowan', 'Morning')))


class AddTests(unittest.TestCase):
    def test_a_playlist_of_that_name_is_followed_and_what_it_holds_is_yours(self):
        links, soulbeet = [], Soulbeet([track('Rowan', 'Night Train'), track('Ash', 'Morning')])
        said = sync['add'](links, soulbeet, Navidrome({'night': [song('Rowan', 'Night Train')]}), URL)
        self.assertEqual((links[0]['playlist'], links[0]['seen']), ('night', ['Rowan|Night Train|300']))
        self.assertIn('2 tracks, 1 of them yours already', said[0])
        self.assertIn('  to fetch: Ash: Morning', said)

    def test_have_all_takes_everything_the_link_holds_as_yours(self):
        links = []
        sync['add'](links, Soulbeet([track('Rowan', 'Night Train'), track('Ash', 'Morning')]), Navidrome({'Night': []}),
                    URL, have_all=True)
        self.assertEqual(len(links[0]['seen']), 2)

    def test_without_such_a_playlist_nothing_is_yours_and_another_name_can_be_given(self):
        links = []
        sync['add'](links, Soulbeet([track('Rowan', 'Night Train')]), Navidrome(), URL, name='Late')
        self.assertEqual((links[0]['name'], links[0]['playlist'], links[0]['seen']), ('Late', None, []))

    def test_a_track_your_music_has_outside_the_playlist_is_yours_but_still_goes_in_it(self):
        links = []
        said = sync['add'](links, Soulbeet([track('Rowan', 'Night Train', status='in_library'), track('Ash', 'Morning')]),
                           Navidrome(), URL)
        self.assertIn('2 tracks, 1 of them yours already', said[0])
        self.assertEqual([line for line in said if line.startswith('  to fetch')], ['  to fetch: Ash: Morning'])
        self.assertEqual(links[0]['seen'], [])

    def test_an_album_link_takes_the_album_s_name(self):
        soulbeet = Soulbeet([track('Rowan', 'Night Train'), track('Ash', 'Morning')])
        soulbeet.title = 'YouTube Music Playlist'
        links = []
        sync['add'](links, soulbeet, Navidrome(), URL)
        self.assertEqual(links[0]['name'], 'Rails')
        soulbeet.tracks[1]['album'] = 'Other'
        sync['add'](links, soulbeet, Navidrome(), URL + '2')
        self.assertEqual(links[1]['name'], 'YouTube Music Playlist')

    def test_a_link_or_a_name_followed_already_is_refused(self):
        links = [{'url': URL, 'name': 'Night', 'playlist': 'p1', 'seen': [], 'waiting': []}]
        with self.assertRaises(OSError):
            sync['add'](links, Soulbeet([]), Navidrome(), URL)
        with self.assertRaises(OSError):
            sync['add'](links, Soulbeet([]), Navidrome(), URL + '2')


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.link = {'url': URL, 'name': 'Night', 'playlist': 'night', 'seen': ['Rowan|Night Train|300'], 'waiting': []}
        self.said = []

    def run_it(self, soulbeet, navidrome, now):
        return sync['sync']([self.link], soulbeet, navidrome, self.said.append, now)

    def test_only_the_tracks_not_seen_before_are_asked_for_into_the_playlist(self):
        soulbeet = Soulbeet([track('Rowan', 'Night Train'), track('Ash', 'Morning')])
        self.assertTrue(self.run_it(soulbeet, Navidrome({'night': []}), 1000))
        self.assertEqual(soulbeet.asked, [{'target': {'kind': 'existing', 'playlist_id': 'night'}, 'tracks': [
            {'artist': 'Ash', 'title': 'Morning', 'album': 'Rails', 'duration_s': 300}]}])
        self.assertEqual(self.link['seen'], ['Rowan|Night Train|300', 'Ash|Morning|300'])
        self.assertEqual(self.said, [])
        self.run_it(soulbeet, Navidrome({'night': []}), 1900)
        self.assertEqual(len(soulbeet.asked), 1)

    def test_a_link_without_a_playlist_makes_it_and_remembers_which(self):
        self.link.update(playlist=None, seen=[])
        soulbeet = Soulbeet([track('Rowan', 'Night Train')], made='new')
        self.run_it(soulbeet, Navidrome({'new': []}), 1000)
        self.assertEqual(soulbeet.asked[0]['target'], {'kind': 'create', 'name': 'Night'})
        self.assertEqual(self.link['playlist'], 'new')

    def test_the_phone_hears_once_when_the_whole_batch_arrived(self):
        soulbeet = Soulbeet([track('Rowan', 'Night Train'), track('Ash', 'Morning'), track('Birch', 'Dusk')])
        self.run_it(soulbeet, Navidrome({'night': [song('Ash', 'Morning')]}), 1000)
        self.assertEqual(self.said, [])
        self.run_it(soulbeet, Navidrome({'night': [song('Ash', 'Morning'), song('Birch', 'Dusk', suffix='opus')]}), 1900)
        self.assertEqual([(m['title'], m['message'], m['priority'], m['group']) for m in self.said],
                         [('Night: 2 new tracks', '- 1 lossless\n- 1 lossy', 2, 'media')])
        self.run_it(soulbeet, Navidrome({'night': []}), 2800)
        self.assertEqual(len(self.said), 1)

    def test_a_track_that_never_arrives_is_named_after_two_hours(self):
        soulbeet = Soulbeet([track('Rowan', 'Night Train'), track('Ash', 'Morning')])
        self.run_it(soulbeet, Navidrome({'night': []}), 1000)
        self.run_it(soulbeet, Navidrome({'night': []}), 1000 + 7199)
        self.assertEqual(self.said, [])
        self.run_it(soulbeet, Navidrome({'night': []}), 1000 + 7200)
        self.assertEqual((self.said[0]['title'], self.said[0]['message'], self.said[0]['priority']),
                         ('Night: 1 new track', "- Didn't arrive: Ash: Morning", 3))

    def test_a_track_soulbeet_gave_up_on_comes_from_youtube_music_once_and_joins_the_playlist(self):
        soulbeet = Soulbeet([track('Rowan', 'Night Train'), track('Ash', 'Morning')], gave_up=['Morning'], lossy={'Morning': 301})
        navidrome = Navidrome({'night': []})
        self.run_it(soulbeet, navidrome, 1000)
        self.run_it(soulbeet, navidrome, 1900)
        self.assertEqual((soulbeet.searched, soulbeet.queued), ([('ytdlp', 'Morning')], ['Morning.opus']))
        self.assertEqual(self.said, [])
        navidrome.library.append({**song('Ash', 'Morning', 301, 'opus'), 'id': 's9'})
        self.run_it(soulbeet, navidrome, 2800)
        self.assertEqual([found['id'] for found in navidrome.playlists['night']], ['s9'])
        self.assertEqual([(m['title'], m['message']) for m in self.said], [('Night: 1 new track', '- 1 lossy')])

    def test_another_length_on_youtube_music_is_not_taken_and_it_is_asked_only_once(self):
        soulbeet = Soulbeet([track('Rowan', 'Night Train'), track('Ash', 'Morning')], gave_up=['Morning'], lossy={'Morning': 420})
        navidrome = Navidrome({'night': []})
        for now in (1000, 1900, 2800):
            self.run_it(soulbeet, navidrome, now)
        self.assertEqual((len(soulbeet.searched), soulbeet.queued), (1, []))
        self.run_it(soulbeet, navidrome, 1000 + 7200)
        self.assertEqual(self.said[0]['message'], "- Didn't arrive: Ash: Morning")

    def test_a_link_that_cannot_be_read_leaves_the_others_their_pass(self):
        class Broken(Soulbeet):
            def call(self, path, body=None):
                if (body or {}).get('url') == 'bad':
                    raise OSError('Soulbeet refused it')
                return super().call(path, body)
        soulbeet = Broken([track('Rowan', 'Night Train'), track('Ash', 'Morning')])
        links = [{'url': 'bad', 'name': 'Gone', 'playlist': 'gone', 'seen': [], 'waiting': []}, self.link]
        self.assertFalse(sync['sync'](links, soulbeet, Navidrome({'night': []}), self.said.append, 1000))
        self.assertEqual(len(soulbeet.asked), 1)


class SharedTests(unittest.TestCase):
    def setUp(self):
        self.inbox = Path(tempfile.mkdtemp())
        self.told = []

    def shared(self, links, soulbeet, url=URL):
        (self.inbox / 'one.url').write_text(url + '\n')
        sync['shared'](links, self.inbox, soulbeet, Navidrome(), lambda message: self.told.append(message))
        return [file.name for file in self.inbox.iterdir()]

    def test_a_shared_link_is_followed_and_the_phone_hears(self):
        links = []
        left = self.shared(links, Soulbeet([track('Rowan', 'Night Train'), track('Ash', 'Morning')]))
        self.assertEqual(([link['url'] for link in links], left), ([URL], []))
        self.assertIn('Night: followed', str(self.told[0]))
        self.assertIn('2 to download now.', str(self.told[0]))

    def test_a_link_that_is_refused_leaves_the_inbox_and_the_phone_hears_why(self):
        links = [{'url': URL, 'name': 'Night', 'seen': [], 'waiting': []}]
        self.assertEqual(self.shared(links, Soulbeet([])), [])
        self.assertEqual(len(links), 1)
        self.assertIn('followed already', str(self.told[0]))

    def test_with_soulbeet_away_the_link_waits_for_the_next_pass(self):
        class Away(Soulbeet):
            def call(self, path, body):
                raise urllib.error.URLError('connection refused')
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.shared([], Away([])), ['one.url'])
        self.assertEqual(self.told, [])


class ListTests(unittest.TestCase):
    def test_each_link_shows_with_what_still_downloads(self):
        said = sync['listed']([{'url': URL, 'name': 'Night', 'seen': ['a', 'b'], 'waiting': [
            {'artist': 'Ash', 'title': 'Morning', 'since': 1}, {'artist': 'Birch', 'title': 'Dusk', 'since': 1, 'format': 'flac'}]}])
        self.assertEqual(said, [f'Night: 2 tracks seen  {URL}', '  downloading: Ash: Morning'])
        self.assertEqual(sync['listed']([]), ['No link is followed.'])


class SharePageTests(unittest.TestCase):
    """What the share page is told of the last pass."""

    def test_the_last_refused_links_and_when_the_pass_ended_are_kept(self):
        store = sync['Store']({'APPDATA_DIR': tempfile.mkdtemp()})
        store.save([])
        store.passed(True, [{'url': str(n)} for n in range(12)])
        store.passed(False)
        kept = json.loads(store.path.with_name('pass.json').read_text())
        self.assertEqual((kept['ok'], [link['url'] for link in kept['refused']]), (False, [str(n) for n in range(11, 1, -1)]))

    def test_a_pass_with_nothing_to_follow_is_noted_too(self):
        appdata = Path(tempfile.mkdtemp())
        (appdata / 'music-sync').mkdir()
        with unittest.mock.patch.dict(sync['ntfy'], load_env=lambda: {'APPDATA_DIR': str(appdata)}):
            self.assertEqual(sync['main'](['sync']), 0)
        self.assertTrue(json.loads((appdata / 'music-sync/pass.json').read_text())['ok'])

    def test_a_refused_link_says_why_as_a_code(self):
        inbox = Path(tempfile.mkdtemp())
        links = [{'url': URL, 'name': 'Night', 'playlist': 'p1', 'seen': [], 'waiting': []}]
        (inbox / '1.url').write_text(URL)
        (inbox / '2.url').write_text(URL + '2')
        refused = sync['shared'](links, inbox, Soulbeet([]), Navidrome(), lambda message: None)
        self.assertEqual([(link['url'], link['why']) for link in refused], [(URL, 'followed'), (URL + '2', 'name')])

    def test_a_followed_link_is_saved_before_it_leaves_the_inbox(self):
        inbox, kept = Path(tempfile.mkdtemp()), []
        (inbox / '1.url').write_text(URL)
        sync['shared']([], inbox, Soulbeet([]), Navidrome(), lambda message: None,
                       lambda links: kept.append((links[0]['url'], (inbox / '1.url').exists())))
        self.assertEqual(kept, [(URL, True)])

    def order(self, **order):
        inbox = Path(tempfile.mkdtemp())
        (inbox / '1.followed').write_text(json.dumps(order))
        return inbox

    def missing(self):
        lost = {'artist': 'Rowan', 'title': 'Night Train', 'duration_s': 300, 'at': 5}
        link = {'url': URL, 'name': 'Night', 'playlist': 'night', 'seen': ['Rowan|Night Train|300'], 'waiting': [],
                'missed': [{**lost, 'title': 'Morning'}, lost]}
        return link, self.order(url=URL, do='search', id=sync['missed_id'](link, lost))

    def test_a_lost_track_is_asked_for_once_more_and_arrives_or_is_missing_again(self):
        link, inbox = self.missing()
        soulbeet, navidrome, saved = Soulbeet([track('Rowan', 'Night Train')]), Navidrome({'Night': []}), []
        sync['search']([link], inbox, soulbeet, navidrome, lambda links: saved.append(any(inbox.iterdir())), 1000)
        self.assertEqual((saved, list(inbox.iterdir())), ([True], []), 'saved before the order goes')
        self.assertEqual([(ask['target'], [t['title'] for t in ask['tracks']]) for ask in soulbeet.asked],
                         [({'kind': 'existing', 'playlist_id': 'night'}, ['Night Train'])])
        self.assertEqual(([t['title'] for t in link['missed']], [t['title'] for t in link['waiting']]), (['Morning'], ['Night Train']))
        sync['follow'](link, soulbeet, navidrome, 1000 + sync['GIVE_UP'])
        self.assertEqual([(t['title'], t['at']) for t in link['missed']], [('Night Train', 1000 + sync['GIVE_UP']), ('Morning', 5)])
        self.assertEqual(sync['missed_id'](link, link['missed'][0]), sync['missed_id'](*[link, {'artist': 'Rowan', 'title': 'Night Train', 'duration_s': 300}]))

    def test_with_soulbeet_away_the_order_waits_and_one_it_refuses_goes(self):
        for error, left, at in ((urllib.error.URLError('away'), 1, 5), (OSError('refused'), 0, 1000)):
            link, inbox = self.missing()
            soulbeet = Soulbeet([])
            soulbeet.call = unittest.mock.Mock(side_effect=error)
            with contextlib.redirect_stderr(io.StringIO()):
                sync['search']([link], inbox, soulbeet, Navidrome({'Night': []}), lambda links: None, 1000)
            self.assertEqual((len(list(inbox.iterdir())), link['missed'][1]['at'], link['waiting']), (left, at, []))

    def test_a_track_the_link_holds_twice_is_missing_once(self):
        link = {'url': URL, 'name': 'Night', 'playlist': 'night', 'seen': [], 'waiting': [],
                'missed': [{'artist': 'Ash', 'title': 'Morning', 'duration_s': 300, 'at': 5},
                           {'artist': 'Rowan', 'title': 'Night Train', 'duration_s': 300, 'at': 4}]}
        soulbeet, navidrome = Soulbeet([track('Rowan', 'Night Train')] * 2), Navidrome({'Night': []})
        sync['follow'](link, soulbeet, navidrome, 1000)
        sync['follow'](link, soulbeet, navidrome, 1000 + sync['GIVE_UP'])
        self.assertEqual([(t['title'], t['at']) for t in link['missed']], [('Night Train', 1000 + sync['GIVE_UP']), ('Morning', 5)])

    def test_only_the_list_asked_about_is_no_longer_followed(self):
        links = [{'url': URL, 'name': 'Night'}, {'url': URL + '2', 'name': 'Day'}]
        inbox = self.order(url=URL, do='unfollow')
        (inbox / '2.followed').write_text('[')
        (inbox / '3.followed').write_text(json.dumps({'url': URL, 'do': 'play'}))
        sync['unfollow'](links, inbox, lambda links: None)
        self.assertEqual(([link['name'] for link in links], list(inbox.iterdir())), (['Day'], []))

    def test_a_list_is_unfollowed_with_soulbeet_away(self):
        appdata = Path(tempfile.mkdtemp())
        store = sync['Store']({'APPDATA_DIR': str(appdata)})
        store.save([{'url': URL, 'name': 'Night', 'playlist': 'night', 'seen': [], 'waiting': []}])
        (appdata / 'music-sync/inbox').mkdir()
        (appdata / 'music-sync/inbox/1.followed').write_text(json.dumps({'url': URL, 'do': 'unfollow'}))
        away = unittest.mock.Mock(side_effect=urllib.error.URLError('away'))
        with unittest.mock.patch.dict(sync['ntfy'], load_env=lambda: {'APPDATA_DIR': str(appdata)}), \
                unittest.mock.patch.dict(sync['music'], Soulbeet=away), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(sync['main'](['sync']), 1)
        self.assertEqual(store.load(), [])

    def test_a_track_that_never_arrived_stays_known(self):
        link = {'url': URL, 'name': 'Night', 'playlist': 'night', 'seen': [], 'waiting': []}
        soulbeet, navidrome = Soulbeet([track('Rowan', 'Night Train')]), Navidrome({'Night': []})
        sync['follow'](link, soulbeet, navidrome, 1000)
        sync['follow'](link, soulbeet, navidrome, 1000 + sync['GIVE_UP'])
        self.assertEqual(link['missed'], [{'artist': 'Rowan', 'title': 'Night Train', 'duration_s': 300, 'at': 1000 + sync['GIVE_UP']}])


if __name__ == '__main__':
    unittest.main()
