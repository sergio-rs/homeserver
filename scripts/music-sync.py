#!/usr/bin/env python3
"""Keep a playlist of your music in step with a playlist link: what you add to the list on
YouTube Music, Spotify or Deezer is downloaded and lands in the playlist (docs/runbook.md,
"Music requests").

    scripts/music-sync.py add LINK                  follow the link, into the playlist of its name
    scripts/music-sync.py add LINK --name "Name"    into the playlist of another name
    scripts/music-sync.py add LINK --have-all       what the link holds now counts as yours already
    scripts/music-sync.py list                      the links followed, and what is still downloading
    scripts/music-sync.py remove "Name"             stop following; the playlist and its music stay
    scripts/music-sync.py sync                      what the timer runs every 15 minutes

The link must be one Soulbeet can read without your account: a public or unlisted list.

add reads the link through Soulbeet. A playlist of that name in Navidrome becomes the one that is
followed: the link's tracks it already holds (same length within 3 seconds, a word of the title
and of the artist in common) count as yours, and add prints the others, which the next sync
fetches. With no such playlist, the first sync makes it with everything the link holds.

sync reads each link again and hands Soulbeet the tracks it hasn't seen before, read as
scripts/music-import.py reads them. Soulbeet puts those your music has in the playlist and
downloads the others. Tracks are only ever added: one you take off the link stays in your music
and in the playlist, and one you delete from your music isn't fetched again.

Soulbeet gives up on a track when every person on Soulseek who has it kept it waiting in their
queue, and asks YouTube Music only for what Soulseek doesn't have at all. sync asks YouTube Music
for such a track itself, once, and puts it in the playlist when it lands;
scripts/music-upgrade.py then swaps it for a lossless copy if one ever gets through.

The phone hears once per batch (the media group): how many arrived lossless and lossy, and which
didn't arrive within two hours. Those are not asked for again by themselves.

A link shared from a phone (services/music-share) waits in APPDATA_DIR/music-sync/inbox: sync
follows it first, as add does, and the phone hears how that went. What the page's API was asked
about a list waits there too, as a .followed file: to stop following it, as remove does, or to ask
Soulbeet once more for a track that didn't arrive.

The links are APPDATA_DIR/music-sync/links.json; pass.json beside it says when sync last ended, and
which shared links it refused, for the share page. With none followed and none shared sync
only notes that it ran. Run by the timer that scripts/bootstrap-host.sh installs, and at once when a
link is shared.
"""
import argparse
import fcntl
import hashlib
import json
import runpy
import subprocess
import sys
import time
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
music = runpy.run_path(str(ROOT / 'scripts/music-import.py'))
ntfy, upgrade = music['ntfy'], music['upgrade']
words, named = upgrade['words'], upgrade['named']
# Soulbeet tries up to four people, 15 minutes each, then YouTube Music.
GIVE_UP = 2 * 3600
# Soulbeet's name for its YouTube Music source.
LOSSY_BACKEND = 'ytdlp'
# What Soulbeet calls a YouTube Music album link.
NAMELESS = 'YouTube Music Playlist'
LOSSLESS = {'flac', 'wav', 'aiff', 'aif', 'ape', 'wv'}
SHOWN = 10
# What the share page can show of the past: each link's last tracks that never arrived, and refused links.
MISSED, REFUSED = 20, 10


class Refused(OSError):
    """A link that isn't followed, with the reason as the share page's code for it."""

    def __init__(self, why, message):
        super().__init__(message)
        self.why = why


def key(track):
    """What tells one track of a link from another, as the link gives it."""
    return f"{track['artist']}|{track['title']}|{track.get('duration_s')}"


def missed_id(link, track):
    """What the share page calls a track of the link that never arrived."""
    return hashlib.sha256(f"{link['url']}|{key(track)}".encode()).hexdigest()[:12]


def held(track, songs):
    """Navidrome's song that is the track, or None: the same length, and either every word of the
    title, or a word of the title and one of the artist ("Beaten Il" is your "Beaten II")."""
    title, artist = set(named(track['title'])), set(words(track['artist']))
    for song in songs:
        theirs = set(words(song.get('title', '')))
        if (track.get('duration_s') and abs(song.get('duration', 0) - track['duration_s']) <= upgrade['LENGTH_SLACK']
                and title and (title <= theirs or (title & theirs and artist & set(words(song.get('artist', '')))))):
            return song
    return None


def report(link, now):
    """The batch's notification once each of its tracks arrived or was given up on, else None."""
    waiting = link.get('waiting') or []
    if not waiting or any('format' not in track and now - track['since'] < GIVE_UP for track in waiting):
        return None
    arrived = [track for track in waiting if 'format' in track]
    missing = [track for track in waiting if 'format' not in track]
    lossless = sum(track['format'] in LOSSLESS for track in arrived)
    lines = [f'- {count} {kind}' for count, kind in ((lossless, 'lossless'), (len(arrived) - lossless, 'lossy')) if count]
    lines += [f"- Didn't arrive: {track['artist']}: {track['title']}" for track in missing[:SHOWN]]
    if len(missing) > SHOWN:
        lines.append(f"- and {len(missing) - SHOWN} more that didn't arrive")
    return ntfy['message'](f"{link['name']}: {len(waiting)} new track{'' if len(waiting) == 1 else 's'}",
                           '\n'.join(lines), priority=3 if missing else 2, group='media', tags=['musical_note'])


class Store:
    def __init__(self, env):
        self.path = Path(env.get('APPDATA_DIR', '/srv/appdata')) / 'music-sync/links.json'

    def load(self):
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return []

    def save(self, links):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.write(self.path, links)

    def write(self, path, data):
        """Whole or not at all: the share page reads these at any time."""
        part = path.with_name(path.name + '.part')
        part.write_text(json.dumps(data, indent=1))
        part.replace(path)

    def passed(self, fine, refused=()):
        """Note that a pass ended, and the links it refused."""
        path = self.path.with_name('pass.json')
        try:
            before = json.loads(path.read_text())['refused']
        except (OSError, ValueError, KeyError):
            before = []
        self.write(path, {'at': int(time.time()), 'ok': fine, 'refused': (list(refused)[::-1] + before)[:REFUSED]})


def playlist_named(navidrome, name):
    for playlist in navidrome('getPlaylists').get('playlists', {}).get('playlist') or []:
        if playlist['name'].lower() == name.lower() and not playlist.get('readonly'):
            return playlist['id']
    return None


def songs_of(navidrome, playlist):
    return navidrome('getPlaylist', id=playlist)['playlist'].get('entry') or []


def titled(preview):
    """The link's name: Soulbeet's, or for an album link, which it gives no name of its own, the
    album its tracks share."""
    albums = {track.get('album') for track in preview['tracks']}
    return albums.pop() if preview['title'] == NAMELESS and len(albums) == 1 and all(albums) else preview['title']


def add(links, soulbeet, navidrome, url, name=None, have_all=False):
    """The link to follow, appended to links, with what it prints."""
    if any(link['url'] == url for link in links):
        raise Refused('followed', 'That link is followed already (scripts/music-sync.py list).')
    preview = soulbeet.call('/api/playlists/import/preview', {'url': url})
    name = name or titled(preview)
    if any(link['name'].lower() == name.lower() for link in links):
        raise Refused('name', f'Another link is followed into "{name}" already. Give this one a --name.')
    playlist = playlist_named(navidrome, name)
    songs = songs_of(navidrome, playlist) if playlist else []
    yours = [track for track in preview['tracks'] if have_all or held(music['credited'](track), songs)]
    link = {'url': url, 'name': name, 'playlist': playlist, 'seen': [key(track) for track in yours], 'waiting': []}
    links.append(link)
    # A track your music has outside the playlist is still handed to Soulbeet, which puts it in.
    coming = [track for track in preview['tracks']
              if key(track) not in link['seen'] and track.get('match_status') != 'in_library']
    said = [f"\"{name}\" follows the link: {len(preview['tracks'])} tracks, "
            f"{len(preview['tracks']) - len(coming)} of them yours already."]
    said += [f"  to fetch: {track['artist']}: {track['title']}" for track in coming]
    if coming:
        said.append('The next sync fetches those.' + ('' if not playlist else ' --have-all says you have them.'))
    return said


def lossy(soulbeet, track, wait=time.sleep):
    """Asks Soulbeet for the track from YouTube Music. True when a copy of its length is queued."""
    asked = {'id': '', 'title': track['title'], 'artist': track['artist'], 'album_id': None, 'album_title': None,
             'release_date': None, 'duration': None}
    search = soulbeet.call('/api/download/search/start', {'data': {
        'album': None, 'tracks': [asked], 'backend': LOSSY_BACKEND, 'direct': None}})
    for _ in range(20):
        found = soulbeet.call('/api/download/search/poll', {'input': {'search_id': search}})
        if found.get('state') == 'Completed':
            break
        wait(3)
    for group in sorted(found.get('groups') or [], key=lambda group: -group.get('score', 0)):
        items = [item for item in group.get('items') or [] if not item.get('below_floor')
                 and (not track.get('duration_s') or not item.get('duration')
                      or abs(item['duration'] - track['duration_s']) <= upgrade['LENGTH_SLACK'])]
        if items:
            soulbeet.call('/api/downloads/queue', {'req': {'items': items[:1], 'search_id': search}})
            return True
    return False


def rescue(link, soulbeet, navidrome):
    """The tracks Soulbeet gave up on are asked of YouTube Music, each once, and one that landed
    in your music that way is put in the playlist."""
    pending = [track for track in link['waiting'] if 'format' not in track]
    for track in pending:
        if track.get('lossy'):
            song = held(track, music['songs'](navidrome, track))
            if song and link.get('playlist'):
                navidrome('updatePlaylist', playlistId=link['playlist'], songIdToAdd=song['id'])
    if not any('lossy' not in track for track in pending):
        return
    gave_up = {(job.get('batch_id'), job.get('artist'), job.get('title'))
               for job in soulbeet.call('/api/playlists/import/jobs') or [] if job.get('state') == 'failed'}
    for track in pending:
        if 'lossy' not in track and (track.get('batch'), track['artist'], track['title']) in gave_up:
            track['lossy'] = lossy(soulbeet, track)


def ask(link, tracks, soulbeet, navidrome, now):
    """Hands Soulbeet those tracks, for the link's playlist, and waits for them."""
    sent = music['named_right'](tracks, navidrome)
    target = ({'kind': 'existing', 'playlist_id': link['playlist']} if link.get('playlist')
              else {'kind': 'create', 'name': link['name']})
    done = soulbeet.call('/api/playlists/import/commit', {'req': {
        'target': target, 'tracks': [music['wanted'](track) for track in sent]}})
    link['playlist'] = (done or {}).get('playlist_id') or link.get('playlist') or playlist_named(navidrome, link['name'])
    link['waiting'] = (link.get('waiting') or []) + [
        {'artist': track['artist'], 'title': track['title'], 'duration_s': track.get('duration_s'), 'since': now,
         'batch': (done or {}).get('batch_id')}
        for track in sent]


def follow(link, soulbeet, navidrome, now):
    """One link's pass: new tracks handed to Soulbeet, and the batch's notification when it is whole."""
    preview = soulbeet.call('/api/playlists/import/preview', {'url': link['url']})
    new = [track for track in preview['tracks'] if key(track) not in link['seen']]
    if new:
        ask(link, new, soulbeet, navidrome, now)
        link['seen'] += [key(track) for track in new]
    if link.get('waiting') and link.get('playlist'):
        rescue(link, soulbeet, navidrome)
        songs = songs_of(navidrome, link['playlist'])
        for track in link['waiting']:
            song = held(track, songs)
            if song:
                track['format'] = song.get('suffix', '')
    said = report(link, now)
    if said:
        missed = [{'artist': track['artist'], 'title': track['title'], 'duration_s': track.get('duration_s'), 'at': int(now)}
                  for track in link['waiting'] if 'format' not in track]
        # A link can hold a track twice: it is missing once.
        known = {}
        for track in missed + link.get('missed', []):
            known.setdefault(key(track), track)
        link['missed'] = list(known.values())[:MISSED]
        link['waiting'] = []
    return said


def sync(links, soulbeet, navidrome, say, now=None):
    """Every link's pass. False when one couldn't be read; the others still had theirs."""
    fine, now = True, now or time.time()
    for link in links:
        try:
            said = follow(link, soulbeet, navidrome, now)
        except (OSError, KeyError) as error:
            print(f"{link['name']}: {error}", file=sys.stderr)
            fine = False
            continue
        if said:
            say(said)
    return fine


def shared(links, inbox, soulbeet, navidrome, say, keep=lambda links: None):
    """Each link the share page left in the inbox, followed. The phone hears how it went, and a
    link that was read or refused leaves the inbox; with Soulbeet away it waits for the next pass.
    keep saves the links before one leaves the inbox. Returns the refused ones, for the share page."""
    refused = []
    for file in sorted(inbox.glob('*.url')):
        url = file.read_text().strip()
        try:
            said = add(links, soulbeet, navidrome, url)
            coming = sum(line.startswith('  to fetch: ') for line in said)
            title, priority = f"{links[-1]['name']}: followed", 2
            body = said[0] + (f'\n{coming} to download now.' if coming else '')
        except urllib.error.URLError as error:
            print(f'{url}: {error}', file=sys.stderr)
            continue
        except (OSError, KeyError) as error:
            title, body, priority = 'The shared playlist was not followed', f'{error}\n{url}', 3
            refused.append({'url': url, 'at': int(time.time()), 'why': getattr(error, 'why', 'unreadable')})
        keep(links)
        file.unlink()
        say(ntfy['message'](title, body, priority=priority, group='media', tags=['musical_note']))
    return refused


def orders(inbox, act):
    """[(its file, what it says)] of the page's orders of that kind. One that can't be read is dropped."""
    found = []
    for file in sorted(inbox.glob('*.followed')):
        try:
            order = json.loads(file.read_text())
            if order['do'] == act:
                found.append((file, order))
            elif order['do'] not in ('unfollow', 'search'):
                raise ValueError(order['do'])
        except (ValueError, KeyError, TypeError):
            file.unlink()
    return found


def unfollow(links, inbox, keep):
    """The lists the page was asked to stop following, taken out of links. Needs nobody else awake."""
    for file, order in orders(inbox, 'unfollow'):
        links[:] = [link for link in links if link['url'] != order.get('url')]
        keep(links)
        file.unlink()


def search(links, inbox, soulbeet, navidrome, keep, now=None):
    """The tracks the page was asked to look for once more, handed to Soulbeet. With it away they wait."""
    now = now or time.time()
    for file, order in orders(inbox, 'search'):
        for link in links:
            if link['url'] != order.get('url') or not link.get('playlist'):
                continue
            for track in [track for track in link.get('missed') or [] if missed_id(link, track) == order.get('id')]:
                try:
                    ask(link, [track], soulbeet, navidrome, now)
                    link['missed'].remove(track)
                except urllib.error.URLError as error:
                    print(f"{track['title']}: {error}", file=sys.stderr)
                    return
                except (OSError, KeyError) as error:
                    print(f"{track['title']}: {error}", file=sys.stderr)
                    track['at'] = int(now)
        keep(links)
        file.unlink()


def listed(links):
    said = []
    for link in links:
        said.append(f"{link['name']}: {len(link['seen'])} tracks seen  {link['url']}")
        said += [f"  downloading: {track['artist']}: {track['title']}"
                 for track in link.get('waiting') or [] if 'format' not in track]
    return said or ['No link is followed.']


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    actions = parser.add_subparsers(dest='action', required=True)
    adding = actions.add_parser('add')
    adding.add_argument('link')
    adding.add_argument('--name', help="the playlist's name in your music (default: the link's)")
    adding.add_argument('--have-all', action='store_true', help='what the link holds now is yours already')
    actions.add_parser('list')
    actions.add_parser('remove').add_argument('name')
    actions.add_parser('sync')
    args = parser.parse_args(argv)
    env = ntfy['load_env']()
    store = Store(env)
    links = store.load()
    inbox = store.path.parent / 'inbox'
    if args.action == 'list' or (args.action == 'sync' and not links
                                 and not any(inbox.glob('*.url')) and not any(inbox.glob('*.followed'))):
        if args.action == 'list':
            print('\n'.join(listed(links)))
        elif store.path.parent.is_dir():
            store.passed(True)
        return 0
    store.path.parent.mkdir(parents=True, exist_ok=True)
    with open(store.path.with_suffix('.lock'), 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # a pass of the timer and an add by hand take turns
        links = store.load()
        try:
            if args.action == 'remove':
                kept = [link for link in links if link['name'].lower() != args.name.lower()]
                if len(kept) == len(links):
                    raise OSError(f'No link is followed into "{args.name}" (scripts/music-sync.py list).')
                store.save(kept)
                print(f'"{args.name}" is no longer followed. The playlist and its music stay.')
                return 0
            if args.action == 'sync':
                unfollow(links, inbox, store.save)
            server = upgrade['Server'](env)
            soulbeet = music['Soulbeet'](env)
            if args.action == 'add':
                print('\n'.join(add(links, soulbeet, server.navidrome, args.link, args.name, args.have_all)))
                fine = True
            else:
                refused = shared(links, inbox, soulbeet, server.navidrome, server.say, store.save)
                search(links, inbox, soulbeet, server.navidrome, store.save)
                fine = sync(links, soulbeet, server.navidrome, server.say)
            store.save(links)
            if args.action == 'sync':
                store.passed(fine, refused)
            return 0 if fine else 1
        except (OSError, urllib.error.URLError, subprocess.CalledProcessError) as error:
            # Soulbeet or Navidrome is restarting, or the module is off: the next pass finds them.
            print(error, file=sys.stderr)
            if args.action == 'sync':
                store.passed(False)
            return 1


if __name__ == '__main__':
    sys.exit(main())
