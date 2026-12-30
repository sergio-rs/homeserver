#!/usr/bin/env python3
"""Swap a track of your music for a lossless copy whenever Soulseek delivers one (docs/runbook.md,
"Music requests").

    scripts/music-upgrade.py want "Artist" "Title"   look for a lossless copy of that track of your
                                                     music, queue it and remember it
    scripts/music-upgrade.py status                  what is wanted and where each download stands
    scripts/music-upgrade.py forget "Title"          stop wanting it, and cancel its downloads
    scripts/music-upgrade.py sync                    what the timer runs every 10 minutes

Soulbeet gives up on a source that keeps it waiting in its queue for 15 minutes, so a lossless
copy that only one busy person shares never arrives through it. This asks slskd for the file
itself: slskd waits in that queue for as long as it takes.

want takes a track Soulbeet filed in a lossy format, searches Soulseek for FLAC files of the same
length whose name carries the title, and queues up to three, each from another person. sync looks
at those downloads:

- one finished: beets files it, with Soulbeet's own settings, in your music; the lossy copy is
  deleted; Navidrome rescans; the playlists and the star that had the old copy get the new one;
  the other downloads are cancelled, the copies of it that had already arrived are deleted, and
  the phone hears about it (the media group).
- one failed, or slskd forgot it (a restart): it is queued again.
- one its owner will never send (they banned this server, or no longer share the file): it is not
  asked for again, and with no other copy left Soulseek is searched again as below.
- nothing found yet: Soulseek is searched again once a day.

A download beets can't file stays in the downloads folder, the lossy copy stays, and the phone's
To do group says so, once. One it files as another track than the file's name said is deleted from
your music and that person's file is not asked for again: the other copies still are, and the To
do group hears of it only at the third such copy, when the track is given up on.

With MUSIC_LOSSLESS_ALL=yes in .env nobody runs want: sync wants every lossy track Soulbeet filed,
those it files later too, and forget is remembered. Soulseek is searched for a few tracks each
pass, so a large library takes some days to go through.

Each pass leaves what it found in APPDATA_DIR/music-sync/better.json, which the share page
(services/music-share) serves. What somebody asks there, to forget a track or to search for one
again, waits in the inbox beside it as a .better file, and sync does those first.

The list is APPDATA_DIR/music-upgrade/wanted.json. Without the music-requests module nothing is
wanted and sync does nothing. Run by the timer that scripts/bootstrap-host.sh installs, which with
MUSIC_TIDY=yes also puts the music in order after each pass (scripts/music-tidy.py).
"""
import argparse
import hashlib
import http.client
import json
import os
import re
import runpy
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ntfy = runpy.run_path(str(ROOT / 'scripts/ntfy.py'))
DAY = 86400
# beets' names for the formats that lose nothing.
LOSSLESS = {'FLAC', 'ALAC', 'AIFF', 'WAVE', 'APE', 'WavPack'}
# Soulbeet reads neither AIFF nor an untagged WAV, so only FLAC is asked for.
WANTED_TYPE = '.flac'
# Two encodes of one recording differ by a second or two; another mix differs by more.
LENGTH_SLACK = 3
SOURCES = 3
# Soulseek searches one pass of sync makes: a whole library is asked for a few tracks at a time.
SEARCHES = 3
# Copies that turn out to be another track before a wish is given up on.
REFUSALS = 3
DONE = 'Completed, Succeeded'
# How many of the last tracks swapped in the share page can show.
SWAPPED = 20
# Why a person's client will never send the file. Its other refusals pass, such as a full queue.
NEVER = re.compile(r'banned|file not shared', re.I)
BEETS_CONFIG = '/tmp/music-upgrade-beets.yaml'
# Soulbeet hands beets its own settings with BEETS_CONFIG_OVERLAY laid over them, in a file it
# deletes after each import. The same merge, written where the next command reads it, with the
# JSON given after it laid over that (scripts/music-tidy.py's folders).
MERGE = f'''
import json, os, sys, yaml
def merge(a, b):
    out = dict(a)
    for k, v in b.items():
        out[k] = merge(a[k], v) if isinstance(v, dict) and isinstance(a.get(k), dict) else v
    return out
config = yaml.safe_load(open("/app/beets_config.yaml"))
overlay = os.environ.get("BEETS_CONFIG_OVERLAY")
if overlay and os.path.exists(overlay):
    config = merge(config, yaml.safe_load(open(overlay)) or {{}})
config = merge(config, json.loads(sys.argv[1]) if len(sys.argv) > 1 else {{}})
fd = os.open("{BEETS_CONFIG}", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, yaml.safe_dump(config).encode())
'''


def words(text):
    return re.findall(r'[a-z0-9]+', text.lower())


def named(title, artist=''):
    """The title's words that name the track: "(Original Mix)" says nothing, and many files leave
    it out; nor does the artist's name in front of it, as in "ROWAN (NIGHT TRAIN)" or
    "Rowan - Night Train", which a properly tagged copy doesn't carry."""
    found, own = words(re.sub(r'[(\[]\s*original(\s+mix)?\s*[)\]]', ' ', title, flags=re.I)), set(words(artist))
    while found and found[0] in own:
        found = found[1:]
    return found


def query(wish):
    """What to search Soulseek for: the artist's and the title's words. None when no word of the
    artist is left (Soulseek skips one-letter words, so "M.I.T.A.: Test" would search "test" and
    match other people's tracks of that length), or none of the title ("Rowan-Rowan" would match
    every track of Rowan's of that length)."""
    artist = [word for word in words(wish['artist']) if len(word) > 1]
    title = named(wish['title'], wish['artist'])
    return ' '.join(artist + [word for word in title if len(word) > 1]) if artist and title else None


def candidates(responses, title, length, limit=SOURCES, artist=''):
    """Up to `limit` {"username", "filename", "size"} from slskd's search responses: FLAC files of
    that length (seconds) whose name carries every word of the title, one per person, the
    quickest to deliver first (a free slot, then the shortest queue, then the speed). A remix is
    never taken for a title that names none."""
    wanted, found = set(named(title, artist)), []
    for response in responses:
        for file in response.get('files') or []:
            name = file['filename'].replace('\\', '/').rsplit('/', 1)[-1]
            if (name.lower().endswith(WANTED_TYPE) and not file.get('isLocked') and file.get('length')
                    and abs(file['length'] - length) <= LENGTH_SLACK and wanted <= set(words(name))
                    and ('remix' in wanted or 'remix' not in words(name))):
                rank = (not response.get('hasFreeUploadSlot'), response.get('queueLength') or 0,
                        -(response.get('uploadSpeed') or 0))
                found.append((rank, {'username': response['username'], 'filename': file['filename'],
                                     'size': file['size']}))
                break
    return [source for _, source in sorted(found, key=lambda pair: pair[0])][:limit]


def states(transfers):
    """{(username, filename): state} of slskd's downloads; of two records of one file, the one
    that still runs or finished well. A refusal carries its reason."""
    found = {}
    for user in transfers:
        for folder in user.get('directories') or []:
            for file in folder.get('files') or []:
                key = (user['username'], file['filename'])
                if found.get(key) != DONE and (key not in found or not file['state'].startswith('Completed')
                                               or file['state'] == DONE):
                    reason = file.get('exception') if file['state'] == 'Completed, Rejected' else None
                    found[key] = f"{file['state']}: {reason}" if reason else file['state']
    return found


def progress(transfers):
    """{(username, filename): percent} of what is arriving now."""
    return {(user['username'], file['filename']): int(file.get('percentComplete') or 0)
            for user in transfers for folder in user.get('directories') or [] for file in folder.get('files') or []
            if file['state'].startswith('InProgress')}


def public_id(wish):
    """What the share page calls a wish. beets gives a deleted track's number to the next one, so the
    names go in too: an order for one track never reaches another."""
    return hashlib.sha256(f"{wish['id']}|{wish['artist']}|{wish['title']}".encode()).hexdigest()[:12]


def row(wish, percents):
    """One wish as the share page shows it: no person's name and no path."""
    shown = {'id': public_id(wish), 'artist': wish['artist'], 'title': wish['title'], 'format': wish['format']}
    arriving = [percents[key] for key in ((s['username'], s['filename']) for s in wish['sources']) if key in percents]
    if wish.get('stuck'):  # file_it's words when what arrived was another track
        shown['state'] = 'wrong' if wish['stuck'].startswith('it was ') else 'unfiled'
    elif arriving:
        shown.update(state='downloading', percent=max(arriving))
    elif wish['sources']:
        shown['state'] = 'queued'
    else:
        shown['state'] = 'none' if wish.get('searched') else 'unsearched'
    if wish.get('searched'):
        shown['searched'] = int(wish['searched'])
    if wish.get('asked'):
        shown['pending'] = 'search'
    shown['can'] = ['forget', 'search'] if shown['state'] in ('none', 'wrong', 'unfiled') else ['forget']
    return shown


def plan(wish, found, now):
    """What sync does with one wish: ("file", source), or ("wait", sources to queue again, whether
    to search Soulseek again)."""
    again = []
    for source in wish['sources']:
        state = found.get((source['username'], source['filename']))
        if state == DONE:
            return 'file', source
        if state is None or state.startswith('Completed'):
            again.append(source)
    return 'wait', again, not wish['sources'] and (bool(wish.get('asked')) or now - wish.get('searched', 0) >= DAY)


def wish_for(track, now=0):
    return {'id': track['id'], 'artist': track['artist'], 'title': track['title'], 'length': round(track['length']),
            'format': track['format'], 'searched': now, 'sources': []}


def unwanted(rows, wishes):
    """A wish for each lossy track nothing wants yet and Soulseek can be searched for."""
    known = {wish['id'] for wish in wishes}
    return [wish_for(row) for row in rows if row['id'] not in known and row['format'] not in LOSSLESS
            and row['length'] and query(row)]


def matches(rows, artist, title):
    """The library's rows whose artist and title carry those words, as a person types them."""
    return [row for row in rows if set(words(artist)) <= set(words(row['artist']))
            and set(words(title)) <= set(words(row['title']))]


def same_track(rows, wish):
    title = set(named(wish['title'], wish['artist']))
    return [row for row in rows if title and title <= set(words(row['title']))
            and abs(row['length'] - wish['length']) <= LENGTH_SLACK]


def changed(path, mtime):
    """Whether the file is gone, or was changed at another time than mtime (ns)."""
    try:
        return os.stat(path).st_mtime_ns != mtime
    except OSError:
        return True


def swap(ids, old, new):
    """A playlist's song ids with the new copy where the old one was."""
    return [new if song == old else song for song in ids]


class Server:
    """Everything outside this file: slskd, beets in the soulbeet container, Navidrome, the list."""

    def __init__(self, env):
        self.env = env
        self.user = env.get('NAVIDROME_USER', '')
        self.everything = env.get('MUSIC_LOSSLESS_ALL', '').strip().lower() == 'yes'
        appdata = Path(env.get('APPDATA_DIR', '/srv/appdata'))
        self.list = appdata / 'music-upgrade/wanted.json'
        # The share page's folder: there with the music-requests module.
        self.shared = appdata / 'music-sync'
        self.library = appdata / 'soulbeet/beets-libraries/music' / self.user / '.beets_library.db'
        self.downloads = Path(env.get('SOULBEET_DOWNLOADS_DIR') or '/srv/media/library/soulbeet-downloads')
        self.navidrome_db = appdata / 'navidrome/navidrome.db'
        # Where the folders Navidrome reads (stacks/music) are on this host, the innermost first.
        self.mounts = (('/music/Library/', env.get('MUSIC_DIR', '')),
                       ('/music/', env.get('MUSIC_SOULBEET_DIR') or '/srv/media/library/soulbeet'))

    def wishes(self):
        try:
            return json.loads(self.list.read_text())
        except (OSError, ValueError):
            return []

    def save(self, wishes):
        self.list.parent.mkdir(parents=True, exist_ok=True)
        self.list.write_text(json.dumps(wishes, indent=1))

    def better(self):
        """What the last pass left for the share page."""
        try:
            return json.loads((self.shared / 'better.json').read_text())
        except (OSError, ValueError):
            return {'at': None, 'ok': True, 'songs': [], 'swapped': []}

    def show(self, better):
        """Leave it for the share page, whole or not at all."""
        if self.shared.is_dir():
            part = self.shared / 'better.json.part'
            part.write_text(json.dumps(better))
            part.replace(self.shared / 'better.json')

    def tracks(self):
        """Soulbeet's library, read from the beets database on disk: no container starts."""
        if not self.library.exists():
            return []
        db = sqlite3.connect(f'file:{urllib.parse.quote(str(self.library))}?mode=ro', uri=True)
        try:
            rows = db.execute('select id, artist, title, length, format, bitrate from items').fetchall()
        finally:
            db.close()
        return [{'id': r[0], 'artist': r[1] or '', 'title': r[2] or '', 'length': r[3] or 0, 'format': r[4] or '',
                 'bitrate': r[5] or 0} for r in rows]

    def slskd(self, path, body=None, method=None):
        request = urllib.request.Request(
            f"http://{ntfy['container_ip']('slskd')}:5030/api/v0{path}",
            data=json.dumps(body).encode() if body is not None else None, method=method,
            headers={'X-API-Key': self.env['SLSKD_API_KEY'], 'Content-Type': 'application/json'})
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read()
        return json.loads(raw) if raw else None

    def transfers(self):
        return states(self.slskd('/transfers/downloads'))

    def search(self, wish):
        text = query(wish)
        if not text:
            return []
        search = self.slskd('/searches', {'searchText': text})
        try:
            for _ in range(30):
                time.sleep(2)
                if self.slskd(f"/searches/{search['id']}").get('isComplete'):
                    break
            return candidates(self.slskd(f"/searches/{search['id']}/responses"), wish['title'], wish['length'],
                              artist=wish['artist'])
        finally:
            self.slskd(f"/searches/{search['id']}", method='DELETE')

    def queue(self, source):
        """Ask for the file again (False when its owner is away: the next pass tries again)."""
        try:
            self.slskd(f"/transfers/downloads/{urllib.parse.quote(source['username'], safe='')}",
                       [{'filename': source['filename'], 'size': source['size']}])
            return True
        except OSError:
            return False

    def cancel(self, sources):
        """Cancel those downloads and take them off slskd's list."""
        for user in self.slskd('/transfers/downloads'):
            for folder in user.get('directories') or []:
                for file in folder.get('files') or []:
                    if any(s['username'] == user['username'] and s['filename'] == file['filename'] for s in sources):
                        path = f"/transfers/downloads/{urllib.parse.quote(user['username'], safe='')}/{file['id']}"
                        try:
                            self.slskd(path, method='DELETE')
                            self.slskd(path + '?remove=true', method='DELETE')
                        except OSError:
                            pass

    def copies(self, source):
        """The files slskd left of the source: under its name, or its name with the number slskd
        adds when it downloads a file a second time."""
        name = Path(source['filename'].replace('\\', '/').rsplit('/', 1)[-1])
        return sorted(path for path in self.downloads.rglob(f'*{name.suffix}')
                      if path.stem.startswith(name.stem) and path.is_file() and path.stat().st_size == source['size'])

    def downloaded(self, source):
        """Where slskd left the file, as the soulbeet container sees it."""
        found = self.copies(source)
        return '/downloads/' + str(found[0].relative_to(self.downloads)) if found else None

    def discard(self, sources):
        """Delete what slskd downloaded of those sources: the copies nothing files any more."""
        for source in sources:
            for path in self.copies(source):
                path.unlink()
                self.tidy('/downloads/' + str(path.relative_to(self.downloads)))

    def tidy(self, path):
        """beets moved the file out: drop the folder slskd made for it, if nothing else is in it."""
        try:
            (self.downloads / path.removeprefix('/downloads/')).parent.rmdir()
        except OSError:
            pass

    def beet(self, *args, overlay=None):
        subprocess.run(['docker', 'exec', 'soulbeet', 'python3', '-c', MERGE, json.dumps(overlay or {})],
                       check=True, capture_output=True)
        return subprocess.run(['docker', 'exec', 'soulbeet', 'beet', '-c', BEETS_CONFIG, '-l',
                               f'/data/beets-libraries/music/{self.user}/.beets_library.db',
                               '-d', f'/music/{self.user}', *args], capture_output=True, text=True)

    def subsonic(self, method, **params):
        """Navidrome's answer to a Subsonic call, as it sent it."""
        query = {'u': self.user, 'p': self.env.get('NAVIDROME_PASSWORD', ''), 'v': '1.16.1', 'c': 'homeserver',
                 **params}
        request = urllib.request.Request(f"http://{ntfy['container_ip']('navidrome')}:4533/rest/{method}",
                                         data=urllib.parse.urlencode(query, doseq=True).encode())
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.read()

    def navidrome(self, method, **params):
        answer = json.loads(self.subsonic(method, f='json', **params))['subsonic-response']
        if answer.get('status') != 'ok':
            raise OSError(f"Navidrome refused {method}: {answer.get('error')}")
        return answer

    def song(self, wish, lossless):
        """Navidrome's song for the wish, its lossy copy or its lossless one."""
        found = self.navidrome('search3', query=wish['title'], songCount=50, albumCount=0, artistCount=0)
        for song in found.get('searchResult3', {}).get('song') or []:
            if ((song.get('suffix') == WANTED_TYPE[1:]) == lossless
                    and set(words(wish['title'])) <= set(words(song.get('title', '')))
                    and abs(song.get('duration', 0) - wish['length']) <= LENGTH_SLACK):
                return song
        return None

    def playlists(self, song):
        """{playlist id: its song ids} of the playlists that hold the song and can be changed."""
        held = {}
        for playlist in self.navidrome('getPlaylists').get('playlists', {}).get('playlist') or []:
            if not playlist.get('readonly'):
                entries = self.navidrome('getPlaylist', id=playlist['id'])['playlist'].get('entry') or []
                ids = [entry['id'] for entry in entries]
                if song in ids:
                    held[playlist['id']] = ids
        return held

    def rescan(self):
        self.navidrome('startScan')
        for _ in range(100):
            time.sleep(3)
            if not self.navidrome('getScanStatus')['scanStatus'].get('scanning'):
                return

    def covers(self):
        """Have Navidrome read again each cover it took from a file that moved or changed since:
        it answers the next player that asks for one with its placeholder, which the player keeps.
        Returns how many it asked for; a failure only says so. An album whose cover Navidrome takes
        from a file that is gone is left out: asking again reads the same gone file."""
        try:
            db = sqlite3.connect(f'file:{urllib.parse.quote(str(self.navidrome_db))}?mode=ro', uri=True)
            try:
                rows = db.execute(
                    "select i.item_kind, i.item_id, i.source_path, i.ref_mtime, l.path || '/' || a.embed_art_path"
                    " from item_artwork i left join album a on i.item_kind = 'al' and a.id = i.item_id"
                    " left join library l on l.id = a.library_id where i.source_path != ''"
                    " and (i.item_kind = 'mf' and i.item_id in (select id from media_file where not missing)"
                    " or i.item_kind = 'al' and not a.missing and a.embed_art_path != '')").fetchall()
            finally:
                db.close()
        except sqlite3.Error as error:
            print(f"Navidrome's covers were not looked at: {error}", file=sys.stderr)
            return 0
        stale = [f'{kind}-{id}' for kind, id, path, mtime, album_art in rows
                 if changed(self.on_host(path), mtime) and (album_art is None or self.on_host(album_art).exists())]
        for cover in stale:
            try:
                self.subsonic('getCoverArt', id=cover)
            except (OSError, IndexError, ValueError, http.client.HTTPException, subprocess.CalledProcessError) as error:
                print(f"Navidrome didn't give the cover {cover}: {error!r}", file=sys.stderr)
        return len(stale)

    def on_host(self, path):
        """Where a file Navidrome reads at that path is on this host."""
        for inside, outside in self.mounts:
            if path.startswith(inside) and outside:
                return Path(outside) / path.removeprefix(inside)
        return Path(path)

    def say(self, message):
        try:
            ntfy['send'](message, self.env)
        except (OSError, subprocess.CalledProcessError) as error:
            print(f'The phone was not told: {error}', file=sys.stderr)


def file_it(server, wish, source):
    """File a finished download and retire the lossy copy. True when the wish is done."""
    path = server.downloaded(source)
    if path is None:  # slskd says finished and the file is gone: ask for it again next pass
        server.cancel([source])
        return False
    try:
        old = server.song(wish, lossless=False)
        held = server.playlists(old['id']) if old else {}
    except OSError:
        old, held = None, {}
    before = {row['id'] for row in server.tracks()}
    result = server.beet('import', '-s', '-q', path)
    filed = [row for row in server.tracks() if row['id'] not in before]
    for row in filed:
        if not row['title']:  # a file without tags that beets knows nothing of: it was picked by its name
            server.beet('modify', '-y', f"artist={wish['artist']}", f"title={wish['title']}", f"id:{row['id']}")
            row['title'] = wish['title']
    new = [row for row in same_track(filed, wish) if row['format'] in LOSSLESS]
    if not new:
        # What beets filed is another track, whatever the file's name said: it doesn't stay in the music.
        for row in filed:
            server.beet('remove', '-d', '-f', f"id:{row['id']}")
        if filed and len(wish.get('refused', [])) + 1 < REFUSALS:
            # That person's file is never asked for again; the others still are, and with none
            # left Soulseek is searched again a day after the last search.
            wish['refused'] = wish.get('refused', []) + [{'username': source['username'], 'filename': source['filename']}]
            wish['sources'] = [s for s in wish['sources'] if s != source]
            server.discard([source])
            return False
        said = (result.stderr or result.stdout).strip().splitlines()
        wish['stuck'] = (f"it was {filed[0]['artist']}: {filed[0]['title']}, and was deleted" if filed
                         else said[-1][:200] if said else 'it filed nothing')
        where = '' if filed else f"- It waits in the downloads folder: {path.removeprefix('/downloads/')}\n"
        server.say(ntfy['message'](
            f"{wish['title']}: the lossless copy arrived, and beets couldn't file it",
            f"{where}- beets said: {wish['stuck']}\n"
            f"- The copy you had stays. scripts/music-upgrade.py forget \"{wish['title']}\" stops asking",
            priority=3, group='todo'))
        spare = [s for s in wish['sources'] if s != source]  # nothing looks at a stuck wish until somebody asks
        server.cancel(spare)
        server.discard(spare)
        wish['sources'] = [source]
        return False
    server.tidy(path)
    if any(row['id'] == wish['id'] for row in server.tracks()):  # beets removes a duplicate it recognizes
        server.beet('remove', '-d', '-f', f"id:{wish['id']}")
    try:
        server.rescan()
        copy = server.song(wish, lossless=True)
        if old and copy and copy['id'] != old['id']:  # Navidrome keeps the id when both carry the same recording id
            for playlist, ids in held.items():
                server.navidrome('createPlaylist', playlistId=playlist, songId=swap(ids, old['id'], copy['id']))
            if old.get('starred'):
                server.navidrome('star', id=copy['id'])
    except OSError as error:
        print(f"{wish['title']}: filed, but Navidrome didn't answer ({error})", file=sys.stderr)
    server.cancel([s for s in wish['sources'] if s != source])
    server.discard(wish['sources'])
    wish['became'] = new[0]['format']
    server.say(ntfy['message'](f"{wish['title']} is now lossless",
                               f"- {wish['artist']}: {wish['title']}, {wish['format']} → {new[0]['format']}",
                               priority=2, group='media', tags=['musical_note']))
    return True


def sync(server, now=None):
    """One pass. Returns the tracks it swapped, for the share page."""
    wishes, everything = server.wishes(), getattr(server, 'everything', False)
    if not wishes and not everything:
        return []
    rows = server.tracks()
    if not rows:  # no library to read (the module is off, or Soulbeet is moving it): touch nothing
        return []
    if everything:
        wishes = wishes + unwanted(rows, wishes)
    now, found, kept, swapped, searches = now or time.time(), server.transfers(), [], [], SEARCHES
    # One somebody asked for goes first, then the one searched longest ago, so each gets its turn.
    for wish in sorted(wishes, key=lambda wish: (not wish.get('asked'), wish.get('searched', 0))):
        if not any(row['id'] == wish['id'] for row in rows):  # deleted, or replaced by Soulbeet itself
            server.cancel(wish['sources'])
            continue
        if wish.get('stuck') or wish.get('forgotten'):
            if wish.get('forgotten') and wish['sources']:  # an order of the share page's: its downloads are still asked for
                server.cancel(wish['sources'])
                server.discard(wish['sources'])
                wish['sources'] = []
            kept.append(wish)
            continue
        never = [s for s in wish['sources'] if NEVER.search(found.get((s['username'], s['filename']), ''))]
        if never:
            wish['never'] = wish.get('never', []) + [{'username': s['username'], 'filename': s['filename']} for s in never]
            wish['sources'] = [s for s in wish['sources'] if s not in never]
            server.cancel(never)
        step = plan(wish, found, now)
        if step[0] == 'file':
            if not file_it(server, wish, step[1]):
                kept.append(wish)
            else:
                swapped.append({'artist': wish['artist'], 'title': wish['title'], 'from': wish['format'],
                                'to': wish['became'], 'at': int(now)})
            continue
        for source in step[1]:
            server.queue(source)
        if step[2] and searches:
            searches -= 1
            wish['searched'] = now
            wish.pop('asked', None)
            refused = [(s['username'], s['filename']) for s in wish.get('refused', []) + wish.get('never', [])]
            wish['sources'] = [s for s in server.search(wish) if (s['username'], s['filename']) not in refused]
            for source in wish['sources']:
                server.queue(source)
        kept.append(wish)
    server.save(kept)
    return swapped


def orders(server):
    """Do what the share page was asked, before the pass and without slskd: forget a track, whose
    downloads the pass then cancels, or put one first in line to be searched. The page hears at once."""
    files = sorted((server.shared / 'inbox').glob('*.better'))
    if not files:
        return
    wishes, better = server.wishes(), server.better()
    for file in files:
        try:
            order = json.loads(file.read_text())
            id, act = order['id'], order['do']
        except (OSError, ValueError, KeyError, TypeError):
            continue
        for wish in wishes:
            if public_id(wish) != id or wish.get('forgotten'):
                continue
            if act == 'forget':
                wish['forgotten'] = True
                wish.pop('stuck', None)
                wish.pop('asked', None)
                better['songs'] = [song for song in better['songs'] if song['id'] != id]
            elif act == 'search' and (wish.get('stuck') or not wish['sources']):
                if wish.pop('stuck', None):  # what arrived was no good: another copy is looked for
                    wish['refused'] = wish.get('refused', []) + [
                        {'username': s['username'], 'filename': s['filename']} for s in wish['sources']]
                    wish['sources'] = []
                wish['asked'] = True  # until it is searched, which with many asked for takes more than one pass
                for song in better['songs']:
                    if song['id'] == id:
                        song['pending'] = 'search'
    server.save(wishes)
    server.show(better)
    for file in files:
        file.unlink(missing_ok=True)


def show(server, swapped, now=None):
    """What the share page serves after a pass."""
    wishes = [wish for wish in server.wishes() if not wish.get('forgotten')]
    asked = any(wish['sources'] and not wish.get('stuck') for wish in wishes)
    percents = progress(server.slskd('/transfers/downloads')) if asked else {}
    server.show({'at': int(now or time.time()), 'ok': True, 'songs': [row(wish, percents) for wish in wishes],
                 'swapped': (swapped[::-1] + server.better()['swapped'])[:SWAPPED]})


def want(server, artist, title):
    rows = matches(server.tracks(), artist, title)
    lossy = [row for row in rows if row['format'] not in LOSSLESS]
    if not lossy:
        sys.exit(f'{artist}: {title} is already lossless.' if rows else
                 f"{artist}: {title} isn't in the music Soulbeet filed. Ask for it in Soulbeet first.")
    if len(lossy) > 1:
        sys.exit('More than one track matches; say more of the title:\n'
                 + '\n'.join(f"- {row['artist']}: {row['title']}" for row in lossy))
    track, wishes = lossy[0], server.wishes()
    if any(wish['id'] == track['id'] and not wish.get('forgotten') for wish in wishes):
        sys.exit(f"{track['artist']}: {track['title']} is already wanted (scripts/music-upgrade.py status).")
    wishes = [wish for wish in wishes if wish['id'] != track['id']]
    wish = wish_for(track, time.time())
    wish['sources'] = server.search(wish)
    for source in wish['sources']:
        server.queue(source)  # refused (its owner just left, or it is queued already): sync asks again
    server.save(wishes + [wish])
    if wish['sources']:
        print(f"{wish['artist']}: {wish['title']}: {len(wish['sources'])} lossless "
              f"cop{'y' if len(wish['sources']) == 1 else 'ies'} queued. It replaces the {wish['format']} when one arrives.")
    else:
        print(f"{wish['artist']}: {wish['title']}: nobody shares a lossless copy now. Soulseek is searched again every day.")


def status(server):
    wishes = [wish for wish in server.wishes() if not wish.get('forgotten')]
    found = server.transfers() if any(wish['sources'] for wish in wishes) else {}
    for wish in wishes:
        print(f"{wish['artist']}: {wish['title']} ({wish['format']})")
        if wish.get('stuck'):
            print(f"  arrived, and beets couldn't file it: {wish['stuck']}")
        for source in wish['sources']:
            print(f"  {found.get((source['username'], source['filename'])) or 'not queued'}: from {source['username']}")
        if not wish['sources']:
            print('  nobody shares a lossless copy yet' if wish.get('searched') else '  not searched yet')
    if not wishes:
        print('Nothing is wanted.')


def forget(server, title):
    wishes = server.wishes()
    gone = [wish for wish in wishes if set(words(title)) <= set(words(wish['title'])) and not wish.get('forgotten')]
    if not gone:
        sys.exit(f'Nothing wanted is called "{title}".')
    for wish in gone:
        server.cancel(wish['sources'])
        server.discard(wish['sources'])
        # Kept, marked, so MUSIC_LOSSLESS_ALL doesn't want it again; want brings it back.
        wish.update(forgotten=True, sources=[])
        wish.pop('stuck', None)
        wish.pop('asked', None)
        print(f"{wish['artist']}: {wish['title']}: no longer wanted.")
    server.save(wishes)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    actions = parser.add_subparsers(dest='action', required=True)
    wanted = actions.add_parser('want')
    wanted.add_argument('artist')
    wanted.add_argument('title')
    actions.add_parser('status')
    actions.add_parser('forget').add_argument('title')
    actions.add_parser('sync')
    args = parser.parse_args()
    server = Server(ntfy['load_env']())
    try:
        if args.action == 'want':
            want(server, args.artist, args.title)
        elif args.action == 'forget':
            forget(server, args.title)
        elif args.action == 'status':
            status(server)
        else:
            orders(server)
            show(server, sync(server))
            if server.env.get('MUSIC_TIDY', '').strip().lower() == 'yes':
                tidy = runpy.run_path(str(ROOT / 'scripts/music-tidy.py'))
                tidy['tidy'](tidy['Library'](server))
    except (urllib.error.URLError, subprocess.CalledProcessError) as error:
        # slskd or Soulbeet is restarting, or the module is off: the next pass finds them.
        if args.action == 'sync':
            server.show({**server.better(), 'at': int(time.time()), 'ok': False})
        sys.exit(f"slskd or Soulbeet doesn't answer: {error}")


if __name__ == '__main__':
    main()
