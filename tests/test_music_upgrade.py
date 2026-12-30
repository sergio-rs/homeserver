"""A track of the music is swapped for a lossless copy when Soulseek delivers one: which files are
asked for, what a pass does with each download, and what happens to the copy that was there."""
import contextlib
import io
import json
import runpy
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
upgrade = runpy.run_path(str(ROOT / 'scripts/music-upgrade.py'))
DAY = 86400
NOW = 1_800_000_000


def response(user, *files, free=True, queue=0, speed=1000):
    return {'username': user, 'hasFreeUploadSlot': free, 'queueLength': queue, 'uploadSpeed': speed,
            'files': [{'filename': name, 'size': size, 'length': length, 'isLocked': False}
                      for name, size, length in files]}


def track(id, title, format='MP3', artist='Rowan', length=300):
    return {'id': id, 'artist': artist, 'title': title, 'length': length, 'format': format, 'bitrate': 320000}


def source(user='ash', name='Music\\Rowan\\01 - Night Train.flac', size=30_000_000):
    return {'username': user, 'filename': name, 'size': size}


def wish(**changes):
    return {'id': 7, 'artist': 'Rowan', 'title': 'Night Train', 'length': 300, 'format': 'MP3',
            'searched': NOW, 'sources': [source()], **changes}


class Server:
    """The script's Server with nothing outside the test: what it holds, and what was asked of it."""

    def __init__(self, wishes, rows, found=None, on_disk=True, files=True, results=()):
        self.kept, self.rows, self.found, self.on_disk, self.files = wishes, rows, found or {}, on_disk, files
        self.results, self.asked, self.said = list(results), [], []
        self.songs = {False: {'id': 'old', 'starred': '2027-01-01'}, True: {'id': 'new'}}
        self.lists = {'set': ['a', 'old', 'b']}

    def wishes(self):
        return self.kept

    def save(self, wishes):
        self.kept = wishes

    def tracks(self):
        return list(self.rows)

    def transfers(self):
        return self.found

    def search(self, wish):
        self.asked.append(('search', wish['title']))
        return list(self.results)

    def queue(self, source):
        self.asked.append(('queue', source['username']))
        return True

    def cancel(self, sources):
        self.asked.append(('cancel', [s['username'] for s in sources]))

    def discard(self, sources):
        self.asked.append(('discard', [s['username'] for s in sources]))

    def downloaded(self, source):
        return '/downloads/Night Train/01 - Night Train.flac' if self.on_disk else None

    def tidy(self, path):
        self.asked.append(('tidy', path))

    def beet(self, *args):
        self.asked.append(('beet', args[0]))
        if args[0] == 'import' and self.files:
            self.rows.append(dict(self.files) if isinstance(self.files, dict) else track(8, 'Night Train', 'FLAC', length=301))
        if args[0] == 'modify':
            self.rows[-1].update(field.split('=', 1) for field in args[2:4])
        if args[0] == 'remove':
            self.rows = [row for row in self.rows if f"id:{row['id']}" != args[-1]]
        return type('Result', (), {'stdout': 'Skipping.', 'stderr': ''})()

    def song(self, wish, lossless):
        return self.songs[lossless]

    def playlists(self, song):
        return dict(self.lists)

    def rescan(self):
        self.asked.append(('rescan',))

    def navidrome(self, method, **params):
        self.asked.append((method, params))

    def say(self, message):
        self.said.append(message)


class QueryTests(unittest.TestCase):
    def test_the_artist_and_the_title_without_one_letter_words(self):
        self.assertEqual(upgrade['query']({'artist': 'Rowan & Elm', 'title': 'A Night Train'}), 'rowan elm night train')

    def test_original_mix_is_neither_searched_nor_asked_of_the_file_name(self):
        self.assertEqual(upgrade['query']({'artist': 'Rowan', 'title': 'Night Train (Original Mix)'}), 'rowan night train')
        found = upgrade['candidates']([response('good', ('a\\Rowan - Night Train.flac', 1, 300))], 'Night Train (Original Mix)', 300)
        self.assertEqual([s['username'] for s in found], ['good'])

    def test_a_bare_title_is_never_searched(self):
        self.assertIsNone(upgrade['query']({'artist': 'R.O.W.', 'title': 'Test'}))

    def test_the_artist_in_front_of_the_title_is_not_part_of_it(self):
        self.assertEqual(upgrade['query']({'artist': 'Rowan', 'title': 'ROWAN (NIGHT TRAIN)'}), 'rowan night train')
        self.assertEqual(upgrade['query']({'artist': 'Elm, Rowan', 'title': 'Rowan — Night Train'}), 'elm rowan night train')
        self.assertEqual(upgrade['query']({'artist': 'Rowan', 'title': 'Night Train (Rowan Remix)'}),
                         'rowan night train rowan remix')
        found = upgrade['candidates']([response('good', ('a\\Rowan - Night Train.flac', 1, 300))], 'Rowan-Night Train', 300,
                                      artist='Rowan')
        self.assertEqual([s['username'] for s in found], ['good'])

    def test_a_title_that_is_only_the_artist_is_never_searched(self):
        self.assertIsNone(upgrade['query']({'artist': 'Rowan', 'title': 'Rowan-Rowan'}))


class CandidateTests(unittest.TestCase):
    def pick(self, *responses, title='Night Train', length=300):
        return [s['username'] for s in upgrade['candidates'](list(responses), title, length)]

    def test_only_flac_files_of_the_same_length_that_carry_the_title(self):
        self.assertEqual(self.pick(
            response('mp3', ('a\\Rowan - Night Train.mp3', 1, 300)),
            response('longer', ('a\\Rowan - Night Train (Extended).flac', 1, 420)),
            response('other', ('a\\Rowan - Night Bus.flac', 1, 300)),
            response('good', ('a\\rowan_-_night_train.FLAC', 1, 302))), ['good'])

    def test_a_remix_of_the_same_length_is_not_taken_for_a_title_that_names_none(self):
        remix = response('remix', ('a\\Rowan - Night Train (Elm Remix).flac', 1, 300))
        self.assertEqual(self.pick(remix), [])
        self.assertEqual(self.pick(remix, title='Night Train (Elm Remix)'), ['remix'])

    def test_a_remix_is_not_taken_for_the_original_by_its_length(self):
        self.assertEqual(self.pick(response('remix', ('a\\Rowan - Night Train (Elm Remix).flac', 1, 355))), [])

    def test_the_quickest_to_deliver_come_first_and_one_file_per_person(self):
        file = ('a\\Rowan - Night Train.flac', 1, 300)
        self.assertEqual(self.pick(
            response('busy', file, free=False, queue=8000), response('slow', file, speed=10),
            response('fast', file, file, speed=900), response('short', file, free=False, queue=3),
            response('fifth', file, free=False, queue=9000)), ['fast', 'slow', 'short'])

    def test_a_file_without_a_length_or_locked_is_left(self):
        locked = response('locked', ('a\\Rowan - Night Train.flac', 1, 300))
        locked['files'][0]['isLocked'] = True
        self.assertEqual(self.pick(locked, response('blind', ('a\\Rowan - Night Train.flac', 1, None))), [])


class PlanTests(unittest.TestCase):
    key = ('ash', source()['filename'])

    def test_a_finished_download_is_filed(self):
        self.assertEqual(upgrade['plan'](wish(), {self.key: 'Completed, Succeeded'}, NOW), ('file', source()))

    def test_a_download_that_waits_in_a_queue_is_left_alone(self):
        self.assertEqual(upgrade['plan'](wish(), {self.key: 'Queued, Remotely'}, NOW), ('wait', [], False))

    def test_a_failed_download_and_one_slskd_forgot_are_queued_again(self):
        for found in ({self.key: 'Completed, Errored'}, {self.key: 'Completed, Cancelled'}, {}):
            self.assertEqual(upgrade['plan'](wish(), found, NOW), ('wait', [source()], False))

    def test_with_nobody_sharing_it_soulseek_is_searched_again_after_a_day(self):
        self.assertEqual(upgrade['plan'](wish(sources=[]), {}, NOW + DAY - 60), ('wait', [], False))
        self.assertEqual(upgrade['plan'](wish(sources=[]), {}, NOW + DAY), ('wait', [], True))

    def test_of_two_records_of_one_file_the_finished_one_counts(self):
        transfers = [{'username': 'ash', 'directories': [{'files': [
            {'filename': 'f', 'state': 'Completed, Cancelled'}, {'filename': 'f', 'state': 'Completed, Succeeded'},
            {'filename': 'f', 'state': 'Completed, Errored'}, {'filename': 'g', 'state': 'Completed, Errored'},
            {'filename': 'g', 'state': 'Queued, Remotely'}]}]}]
        self.assertEqual(upgrade['states'](transfers), {('ash', 'f'): 'Completed, Succeeded', ('ash', 'g'): 'Queued, Remotely'})

    def test_a_refusal_carries_its_reason(self):
        transfers = [{'username': 'ash', 'directories': [{'files': [
            {'filename': 'f', 'state': 'Completed, Rejected', 'exception': 'Transfer rejected: Banned'}]}]}]
        self.assertEqual(upgrade['states'](transfers), {('ash', 'f'): 'Completed, Rejected: Transfer rejected: Banned'})


class SyncTests(unittest.TestCase):
    done = {('ash', source()['filename']): 'Completed, Succeeded'}

    def test_a_finished_download_replaces_the_lossy_copy_everywhere(self):
        server = Server([wish(sources=[source(), source('birch')])], [track(7, 'Night Train')], self.done)
        upgrade['sync'](server, NOW)
        self.assertEqual([(row['id'], row['format']) for row in server.rows], [(8, 'FLAC')])
        self.assertEqual(server.asked, [
            ('beet', 'import'), ('tidy', '/downloads/Night Train/01 - Night Train.flac'), ('beet', 'remove'), ('rescan',),
            ('createPlaylist', {'playlistId': 'set', 'songId': ['a', 'new', 'b']}), ('star', {'id': 'new'}),
            ('cancel', ['birch']), ('discard', ['ash', 'birch'])])
        self.assertEqual(server.kept, [])
        self.assertEqual([(m['title'], m['message'], m['group']) for m in server.said],
                         [('Night Train is now lossless', '- Rowan: Night Train, MP3 → FLAC', 'media')])

    def test_navidrome_keeping_the_song_as_it_was_leaves_playlists_alone(self):
        server = Server([wish()], [track(7, 'Night Train')], self.done)
        server.songs[True] = {'id': 'old'}
        upgrade['sync'](server, NOW)
        self.assertEqual([step[0] for step in server.asked], ['beet', 'tidy', 'beet', 'rescan', 'cancel', 'discard'])

    def test_a_download_beets_cannot_file_keeps_the_lossy_copy_and_says_so_once(self):
        server = Server([wish()], [track(7, 'Night Train')], self.done, files=False)
        upgrade['sync'](server, NOW)
        upgrade['sync'](server, NOW + 600)
        self.assertEqual([row['id'] for row in server.rows], [7])
        self.assertEqual(server.asked, [('beet', 'import'), ('cancel', []), ('discard', [])])
        self.assertEqual(server.kept[0]['stuck'], 'Skipping.')
        self.assertEqual([(m['group'], m['title']) for m in server.said],
                         [('todo', "Night Train: the lossless copy arrived, and beets couldn't file it")])
        self.assertIn('Night Train/01 - Night Train.flac', server.said[0]['message'])

    def test_a_copy_tagged_without_the_clutter_of_the_old_title_is_the_same_track(self):
        old = wish(title='ROWAN (NIGHT TRAIN) (Original Mix)')
        server = Server([old], [track(7, old['title'])], self.done)
        upgrade['sync'](server, NOW)
        self.assertEqual([(row['id'], row['format']) for row in server.rows], [(8, 'FLAC')])
        self.assertEqual(server.kept, [])

    def test_another_track_than_the_file_name_said_is_deleted_and_the_lossy_copy_stays(self):
        server = Server([wish()], [track(7, 'Night Train')], self.done,
                        files=track(8, 'Night Train (Birch Remix)', 'FLAC', length=298))
        server.rows[0]['title'] = 'Night Train (Elm Remix)'
        server.kept[0]['title'] = 'Night Train (Elm Remix)'
        server.kept[0]['sources'] = [source(), source('birch')]
        upgrade['sync'](server, NOW)
        self.assertEqual([row['id'] for row in server.rows], [7])
        self.assertEqual((server.said, server.kept[0].get('stuck')), ([], None))
        self.assertEqual([s['username'] for s in server.kept[0]['sources']], ['birch'])
        self.assertEqual(server.asked[-1], ('discard', ['ash']))

    def test_a_refused_copy_is_not_asked_for_again_and_the_third_gives_the_track_up(self):
        server = Server([wish(title='Night Train (Elm Remix)')], [track(7, 'Night Train (Elm Remix)')], self.done,
                        files=track(8, 'Night Train (Birch Remix)', 'FLAC', length=298), results=[source(), source('cedar')])
        upgrade['sync'](server, NOW)
        upgrade['sync'](server, NOW + DAY)
        self.assertEqual([s['username'] for s in server.kept[0]['sources']], ['cedar'])
        server.kept[0].update(refused=server.kept[0]['refused'] * 2, sources=[source()])
        upgrade['sync'](server, NOW + DAY)
        self.assertEqual([row['id'] for row in server.rows], [7])
        self.assertEqual(server.kept[0]['stuck'], 'it was Rowan: Night Train (Birch Remix), and was deleted')
        self.assertEqual(len(server.said), 1)
        self.assertNotIn('waits in the downloads folder', server.said[0]['message'])

    def test_a_copy_without_tags_takes_the_name_of_the_track_it_was_asked_for(self):
        server = Server([wish()], [track(7, 'Night Train')], self.done, files=track(8, '', 'FLAC', artist=''))
        upgrade['sync'](server, NOW)
        self.assertEqual([(row['id'], row['artist'], row['title']) for row in server.rows], [(8, 'Rowan', 'Night Train')])

    def test_a_finished_download_missing_from_the_folder_is_asked_for_again(self):
        server = Server([wish()], [track(7, 'Night Train')], self.done, on_disk=False)
        upgrade['sync'](server, NOW)
        self.assertEqual(server.asked, [('cancel', ['ash'])])
        self.assertEqual(len(server.kept), 1)
        server.found = {}
        upgrade['sync'](server, NOW + 600)
        self.assertEqual(server.asked[-1], ('queue', 'ash'))

    def test_a_failed_download_is_queued_again(self):
        server = Server([wish()], [track(7, 'Night Train')], {('ash', source()['filename']): 'Completed, Errored'})
        upgrade['sync'](server, NOW)
        self.assertEqual(server.asked, [('queue', 'ash')])
        self.assertEqual(server.kept, [wish()])

    def test_a_copy_its_owner_will_never_send_is_not_asked_for_again(self):
        banned = {('ash', source()['filename']): 'Completed, Rejected: Transfer rejected: Banned'}
        server = Server([wish(sources=[source(), source('cedar')])], [track(7, 'Night Train')],
                        {**banned, ('cedar', source('cedar')['filename']): 'Queued, Remotely'}, results=[source(), source('elm')])
        upgrade['sync'](server, NOW)
        self.assertEqual(server.asked, [('cancel', ['ash'])])
        self.assertEqual([s['username'] for s in server.kept[0]['sources']], ['cedar'])
        server.kept[0]['sources'], server.found = [], {}
        upgrade['sync'](server, NOW + DAY)
        self.assertEqual([s['username'] for s in server.kept[0]['sources']], ['elm'])

    def test_a_refusal_that_passes_is_queued_again(self):
        server = Server([wish()], [track(7, 'Night Train')],
                        {('ash', source()['filename']): 'Completed, Rejected: Transfer rejected: Too many files'})
        upgrade['sync'](server, NOW)
        self.assertEqual(server.asked, [('queue', 'ash')])

    def test_a_daily_search_queues_what_it_finds(self):
        server = Server([wish(sources=[], searched=NOW - DAY)], [track(7, 'Night Train')], results=[source('cedar')])
        upgrade['sync'](server, NOW)
        self.assertEqual(server.asked, [('search', 'Night Train'), ('queue', 'cedar')])
        self.assertEqual(server.kept, [wish(sources=[source('cedar')], searched=NOW)])

    def test_a_track_deleted_meanwhile_is_no_longer_wanted(self):
        server = Server([wish()], [track(9, 'Something Else')], {})
        upgrade['sync'](server, NOW)
        self.assertEqual((server.asked, server.kept), ([('cancel', ['ash'])], []))

    def test_without_a_library_to_read_nothing_is_touched(self):
        server = Server([wish()], [], {})
        upgrade['sync'](server, NOW)
        self.assertEqual((server.asked, server.kept), ([], [wish()]))


class EverythingTests(unittest.TestCase):
    """MUSIC_LOSSLESS_ALL=yes: sync wants every lossy track by itself."""

    def server(self, wishes, rows, **more):
        server = Server(wishes, rows, **more)
        server.everything = True
        return server

    def test_every_lossy_track_is_wanted_and_a_few_are_searched_each_pass(self):
        rows = [track(n, f'Song {n}') for n in range(1, 6)] + [track(6, 'Lossless', 'FLAC'),
                                                              track(7, 'Test', artist='R.O.W.'), track(8, 'Empty', length=0)]
        server = self.server([], rows, results=[source('cedar')])
        upgrade['sync'](server, NOW)
        self.assertEqual(sorted(w['id'] for w in server.kept), [1, 2, 3, 4, 5])
        self.assertEqual([step for step in server.asked if step[0] == 'search'],
                         [('search', 'Song 1'), ('search', 'Song 2'), ('search', 'Song 3')])
        upgrade['sync'](server, NOW + 600)
        self.assertEqual([step for step in server.asked if step[0] == 'search'][3:],
                         [('search', 'Song 4'), ('search', 'Song 5')])
        self.assertTrue(all(w['sources'] == [source('cedar')] for w in server.kept))

    def test_without_the_setting_nothing_is_wanted_by_itself(self):
        server = Server([], [track(1, 'Song 1')])
        upgrade['sync'](server, NOW)
        self.assertEqual((server.asked, server.kept), ([], []))

    def test_a_forgotten_track_is_not_wanted_again_until_someone_wants_it(self):
        server = self.server([wish()], [track(7, 'Night Train')], results=[source('cedar')])
        with contextlib.redirect_stdout(io.StringIO()):
            upgrade['forget'](server, 'night train')
            self.assertEqual(server.asked, [('cancel', ['ash']), ('discard', ['ash'])])
            upgrade['sync'](server, NOW + 2 * DAY)
            self.assertEqual(server.asked, [('cancel', ['ash']), ('discard', ['ash'])])
            self.assertEqual([(w['id'], w['forgotten'], w['sources']) for w in server.kept], [(7, True, [])])
            upgrade['want'](server, 'Rowan', 'Night Train')
        self.assertEqual([(w['id'], w.get('forgotten'), w['sources']) for w in server.kept], [(7, None, [source('cedar')])])


class DownloadsTests(unittest.TestCase):
    def test_the_copies_of_a_source_are_found_and_deleted_and_other_files_stay(self):
        with tempfile.TemporaryDirectory() as folder:
            server = upgrade['Server']({'SOULBEET_DOWNLOADS_DIR': folder})
            files = {'Rails/01 - Night Train.flac': 7, 'Rails/01 - Night Train_639332390439979033.flac': 7,
                     'Rails/01 - Night Train (live).flac': 9, 'Other/01 - Night Train.mp3': 7, 'Bus/02 - Night Bus.flac': 7}
            for name, size in files.items():
                (Path(folder) / name).parent.mkdir(exist_ok=True)
                (Path(folder) / name).write_bytes(b'.' * size)
            wanted = source(name='Music\\Rails\\01 - Night Train.flac', size=7)
            self.assertEqual(server.downloaded(wanted), '/downloads/Rails/01 - Night Train.flac')
            server.discard([wanted])
            left = sorted(str(path.relative_to(folder)) for path in Path(folder).rglob('*') if path.is_file())
            self.assertEqual(left, ['Bus/02 - Night Bus.flac', 'Other/01 - Night Train.mp3', 'Rails/01 - Night Train (live).flac'])
            self.assertIsNone(server.downloaded(wanted))
            server.discard([source(name='Bus\\02 - Night Bus.flac', size=7)])
            self.assertFalse((Path(folder) / 'Bus').exists())


class LibraryTests(unittest.TestCase):
    def test_a_track_is_found_by_the_words_a_person_types(self):
        rows = [track(1, 'Night Train (Elm Remix)', artist='Rowan, Alder'), track(2, 'Night Bus')]
        self.assertEqual([r['id'] for r in upgrade['matches'](rows, 'rowan', 'night train elm')], [1])
        self.assertEqual(upgrade['matches'](rows, 'Hazel', 'Night Train'), [])


class SharePageTests(unittest.TestCase):
    """What the share page is told after a pass, and the orders it leaves in the inbox."""

    def setUp(self):
        self.shared = Path(tempfile.mkdtemp())
        (self.shared / 'inbox').mkdir()

    def server(self, wishes, rows=(), **more):
        server = Server(wishes, rows or [track(wish['id'], wish['title']) for wish in wishes], **more)
        server.shared = self.shared
        server.slskd = lambda path: [{'username': 'ash', 'directories': [{'files': [
            {'filename': source()['filename'], 'state': 'InProgress', 'percentComplete': 41.7}]}]}]
        for name in ('better', 'show'):
            setattr(server, name, getattr(upgrade['Server'], name).__get__(server))
        return server

    def order(self, wish, act):
        (self.shared / 'inbox/1.better').write_text(json.dumps({'id': upgrade['public_id'](wish), 'do': act}))

    def test_each_song_has_a_state_and_no_person_or_path(self):
        wishes = [wish(id=1), wish(id=2, sources=[source('birch')]), wish(id=3, sources=[]), wish(id=4, sources=[], searched=0),
                  wish(id=5, stuck='it was Ash: Morning, and was deleted'), wish(id=6, stuck='it filed nothing'),
                  wish(id=7, forgotten=True)]
        server = self.server(wishes)
        upgrade['show'](server, [], NOW)
        songs = server.better()['songs']
        self.assertEqual([song['state'] for song in songs], ['downloading', 'queued', 'none', 'unsearched', 'wrong', 'unfiled'])
        self.assertEqual((songs[0]['percent'], songs[0]['can'], songs[2]['can']), (41, ['forget'], ['forget', 'search']))
        said = (self.shared / 'better.json').read_text()
        for private in ('ash', 'birch', 'Music', 'Ash'):
            self.assertNotIn(private, said)

    def test_a_swapped_track_is_told_newest_first(self):
        server = self.server([wish()], [track(7, 'Night Train')], found={('ash', source()['filename']): 'Completed, Succeeded'},
                             files=track(8, 'Night Train', 'FLAC'))
        server.show({'at': 1, 'ok': True, 'songs': [], 'swapped': [{'title': 'Morning'}] * 20})
        upgrade['show'](server, upgrade['sync'](server, NOW), NOW)
        swapped = server.better()['swapped']
        self.assertEqual(swapped[0], {'artist': 'Rowan', 'title': 'Night Train', 'from': 'MP3', 'to': 'FLAC', 'at': NOW})
        self.assertEqual(len(swapped), 20)

    def test_a_forgotten_track_leaves_the_page_and_its_downloads_are_cancelled(self):
        server = self.server([wish()])
        upgrade['show'](server, [], NOW)
        self.order(server.kept[0], 'forget')
        upgrade['orders'](server)
        self.assertEqual((server.better()['songs'], list((self.shared / 'inbox').iterdir())), ([], []))
        self.assertEqual(server.asked, [], 'slskd may be away')
        upgrade['sync'](server, NOW)
        self.assertEqual(server.asked, [('cancel', ['ash']), ('discard', ['ash'])])
        self.assertEqual((server.kept[0]['forgotten'], server.kept[0]['sources']), (True, []))

    def test_a_search_asked_for_goes_first_and_shows_as_pending_until_done(self):
        others = [wish(id=n, title=f'Night Train {n}', sources=[], searched=NOW - 2 * DAY - n) for n in range(10, 14)]
        server = self.server([*others, wish(sources=[], searched=NOW)])
        upgrade['show'](server, [], NOW)
        self.order(server.kept[-1], 'search')
        upgrade['orders'](server)
        self.assertEqual(server.better()['songs'][-1]['pending'], 'search')
        upgrade['show'](server, upgrade['sync'](server, NOW), NOW)
        self.assertEqual(server.asked[0], ('search', 'Night Train'))
        self.assertFalse(any('pending' in song for song in server.better()['songs']))

    def test_more_searches_than_a_pass_makes_stay_pending_until_their_turn(self):
        never = [wish(id=n, title=f'Night Train {n}', sources=[], searched=0) for n in range(10, 15)]
        asked = [wish(id=n, title=f'Morning {n}', sources=[], searched=NOW) for n in range(20, 25)]
        server = self.server([*never, *asked])
        upgrade['show'](server, [], NOW)
        for n, one in enumerate(asked):
            (self.shared / f'inbox/{n}.better').write_text(json.dumps({'id': upgrade['public_id'](one), 'do': 'search'}))
        upgrade['orders'](server)
        upgrade['show'](server, upgrade['sync'](server, NOW), NOW)
        self.assertEqual([title for _, title in server.asked], ['Morning 20', 'Morning 21', 'Morning 22'])
        waiting = [song for song in server.better()['songs'] if song.get('pending')]
        self.assertEqual([(song['title'], song['state']) for song in waiting], [('Morning 23', 'none'), ('Morning 24', 'none')])
        upgrade['sync'](server, NOW)
        self.assertEqual([title for _, title in server.asked[3:]], ['Morning 23', 'Morning 24', 'Night Train 10'])

    def test_after_a_wrong_copy_another_one_is_looked_for(self):
        server = self.server([wish(stuck='it was Ash: Morning, and was deleted')], results=[source(), source('birch')])
        self.order(server.kept[0], 'search')
        upgrade['orders'](server)
        upgrade['sync'](server, NOW)
        self.assertNotIn('stuck', server.kept[0])
        self.assertEqual([s['username'] for s in server.kept[0]['sources']], ['birch'])

    def test_an_order_for_a_track_that_is_gone_or_unreadable_is_dropped(self):
        server = self.server([wish()])
        self.order(wish(title='Morning'), 'forget')
        (self.shared / 'inbox/2.better').write_text('[')
        upgrade['orders'](server)
        self.assertEqual((server.kept, list((self.shared / 'inbox').iterdir())), ([wish()], []))


if __name__ == '__main__':
    unittest.main()
